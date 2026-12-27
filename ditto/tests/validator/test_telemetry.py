"""Unit tests for :mod:`ditto.validator.telemetry`.

The public telemetry sink is **opt-in** (``WANDB_MODE=disabled`` by default) and
must degrade to a cheap no-op when disabled or when wandb is not installed. What
it reduces a ``ScoreReport`` to is **aggregate-only** — per-category means, never
the per-case answer key. These tests cover config parsing, the aggregate
reduction, and the no-op guarantee.
"""

from __future__ import annotations

import logging
import sys
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from ditto.api_models.validator import CaseScore, ScoreReport
from ditto.validator.telemetry import (
    ConfirmationFailureStat,
    ConfirmationLongMemDiagnosticsStat,
    SweepStats,
    TelemetryConfig,
    ValidatorTelemetry,
    build_telemetry,
    parse_telemetry_config_from_env,
    per_category_means,
    scored_agent_stat,
)
from ditto.validator.worker import confirmation_failure_class

_VALIDATOR = "5CZq6MdanxF3j8ACp8oVtiaphTeyrA7QFPU92ke2jEFzK1mp"


def _case(category: str, score: float) -> CaseScore:
    return CaseScore(
        case_id=f"{category}-{score}",
        category=category,
        kind="tool",
        score=score,
        tool_score=score,
        quality=0.0,
        correct=False,
        latency_ms=100,
        called=[],
        expected=[],
        notes=[],
    )


def _report(**over: object) -> ScoreReport:
    base: dict[str, object] = {
        "run_id": "run_1",
        "seed": 42,
        "composite": 0.8,
        "tool_mean": 0.85,
        "memory_mean": 0.72,
        "median_ms": 500,
        "n": 4,
        "generated_at": datetime(2026, 6, 8, 12, 0, 0, tzinfo=UTC),
        "per_case": [
            _case("web_search", 0.9),
            _case("web_search", 0.7),
            _case("recall", 0.6),
            _case("recall", 1.0),
        ],
    }
    base.update(over)
    return ScoreReport(**base)  # type: ignore[arg-type]


class TestParseConfig:
    def test_defaults_disabled(self, monkeypatch: pytest.MonkeyPatch) -> None:
        for var in (
            "WANDB_MODE",
            "WANDB_PROJECT",
            "WANDB_ENTITY",
            "WANDB_RUN_NAME",
            "WANDB_API_KEY_FILE",
        ):
            monkeypatch.delenv(var, raising=False)
        config = parse_telemetry_config_from_env()
        assert config.mode == "disabled"
        assert config.enabled is False
        assert config.project == "ditto-sn118"
        assert config.entity is None
        assert config.api_key_file is None

    def test_parses_api_key_file_from_env(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("WANDB_MODE", "online")
        monkeypatch.setenv("WANDB_API_KEY_FILE", "  /run/secrets/validator-wandb-key  ")
        config = parse_telemetry_config_from_env()
        assert config.mode == "online"
        assert config.enabled is True
        assert config.api_key_file == "/run/secrets/validator-wandb-key"

    def test_unknown_mode_falls_back_to_disabled(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("WANDB_MODE", "bogus")
        config = parse_telemetry_config_from_env()
        assert config.mode == "disabled"
        assert config.enabled is False


class TestAggregateReduction:
    def test_per_category_means(self) -> None:
        means = per_category_means(_report())
        assert means == pytest.approx({"web_search": 0.8, "recall": 0.8})

    def test_scored_agent_stat_carries_details_telemetry(self) -> None:
        # The scorer's opaque details blob surfaces as aggregate scalars.
        details = {
            "bench_version": 2,
            "injection_attempts": 3,
            "paraphrase": {"attempted": 40, "applied": 35, "fallback": 5},
            # Observed-execution telemetry.
            "observed_tool_cases": 12,
            "capped_tool_cases": 2,
            "isolation_cases": 4,
        }
        stat = scored_agent_stat("5Miner", _report(), details)
        assert stat.bench_version == 2
        assert stat.injection_attempts == 3
        assert stat.paraphrase_fallbacks == 5
        assert stat.observed_tool_cases == 12
        assert stat.capped_tool_cases == 2
        assert stat.isolation_cases == 4


class TestWeightStatusTelemetry:
    class _Table:
        def __init__(self, *, columns: list[str]) -> None:
            self.columns = columns
            self.rows: list[tuple[object, ...]] = []

        def add_data(self, *values: object) -> None:
            self.rows.append(values)

    def _telemetry(self) -> tuple[ValidatorTelemetry, list[dict[str, object]]]:
        logged: list[dict[str, object]] = []
        telemetry = ValidatorTelemetry(
            TelemetryConfig(mode="disabled", project="p", entity=None, run_name=None),
            validator_hotkey=_VALIDATOR,
            netuid=118,
        )
        telemetry._wandb = SimpleNamespace(  # type: ignore[attr-defined]
            Table=self._Table,
            log=lambda payload, **_kwargs: logged.append(payload),
        )
        telemetry._run = object()  # type: ignore[attr-defined]
        return telemetry, logged

    def test_safe_idle_submission_is_explicit_and_persists(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        telemetry, logged = self._telemetry()
        monkeypatch.setattr("ditto.validator.telemetry.time.time", lambda: 1000.0)

        telemetry.record_sweep(
            SweepStats(
                sweep_duration_s=1.0,
                queue_depth=0,
                failed_count=0,
                weights={_VALIDATOR: 1.0},
                weights_submitted=True,
                weights_due=True,
                burn_hotkey=_VALIDATOR,
                onchain_last_update_block=990,
                onchain_observed_block=1000,
                scoring_sweep=False,
            )
        )

        due = logged[-1]
        assert due["weights/status"] == "pylon_accepted_safe_idle"
        assert due["weights/pylon_accepted"] == 1
        assert due["weights/idle_burn"] == 1
        assert due["weights/miner_count"] == 0
        assert due["weights/burn_share"] == 1.0
        assert due["weights/onchain_last_update_block"] == 990
        assert due["weights/onchain_observed_block"] == 1000
        assert due["weights/onchain_age_blocks"] == 10
        assert "sweep/duration_s" not in due
        assert "scores" not in due
        assert "category_means" not in due
        weights_table = due["weights"]
        assert isinstance(weights_table, self._Table)
        assert weights_table.rows == [(_VALIDATOR, 1.0, "burn")]

        monkeypatch.setattr("ditto.validator.telemetry.time.time", lambda: 1120.0)
        telemetry.record_sweep(
            SweepStats(sweep_duration_s=1.0, queue_depth=0, failed_count=0)
        )

        ordinary = logged[-1]
        assert "weights/pylon_accepted" not in ordinary
        assert "weights/status" not in ordinary
        assert "weights" not in ordinary
        assert "leaderboard" not in ordinary
        assert ordinary["weights/last_pylon_acceptance_age_seconds"] == 120.0

    def test_due_failure_is_not_reported_as_idle(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        telemetry, logged = self._telemetry()
        monkeypatch.setattr("ditto.validator.telemetry.time.time", lambda: 1000.0)

        telemetry.record_sweep(
            SweepStats(
                sweep_duration_s=1.0,
                queue_depth=0,
                failed_count=1,
                weights={_VALIDATOR: 1.0},
                weights_submitted=False,
                weights_due=True,
                burn_hotkey=_VALIDATOR,
            )
        )

        assert logged[-1]["weights/status"] == "pylon_rejected"
        assert logged[-1]["weights/pylon_accepted"] == 0
        assert logged[-1]["weights/idle_burn"] == 0
        assert "weights/last_pylon_acceptance_age_seconds" not in logged[-1]


class TestNoOpWhenDisabled:
    def _disabled(self) -> ValidatorTelemetry:
        return build_telemetry(
            TelemetryConfig(mode="disabled", project="p", entity=None, run_name=None),
            validator_hotkey=_VALIDATOR,
            netuid=118,
        )

    def test_record_and_close_are_noops(self) -> None:
        telemetry = self._disabled()
        # Must not raise even though no wandb run exists.
        telemetry.record_sweep(
            SweepStats(
                sweep_duration_s=1.0,
                queue_depth=0,
                failed_count=0,
                scored=[scored_agent_stat("5Miner", _report())],
                leaderboard=[("5Miner", 0.8)],
                weights={"5Miner": 1.0},
                weights_submitted=True,
            )
        )
        telemetry.close()

    def test_missing_wandb_degrades_to_noop(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Even with mode=online and a configured key, an ImportError on wandb
        # leaves it disabled rather than taking down the sweep loop. A ``None``
        # entry in ``sys.modules`` makes ``import wandb`` raise ImportError —
        # the exact path _init_run guards — without touching ``builtins.__import__``.
        monkeypatch.setenv("WANDB_API_KEY", "test-wandb-key-value")
        monkeypatch.setitem(sys.modules, "wandb", None)
        telemetry = build_telemetry(
            TelemetryConfig(mode="online", project="p", entity=None, run_name=None),
            validator_hotkey=_VALIDATOR,
            netuid=118,
        )
        assert telemetry.enabled is False


class TestCredentialResolution:
    """Per-validator W&B key resolution: file preferred, env fallback, fail-open."""

    @staticmethod
    def _fake_wandb() -> tuple[SimpleNamespace, dict[str, list[dict[str, object]]]]:
        calls: dict[str, list[dict[str, object]]] = {"login": [], "init": []}

        def login(**kwargs: object) -> bool:
            calls["login"].append(kwargs)
            return True

        def init(**kwargs: object) -> object:
            calls["init"].append(kwargs)
            return SimpleNamespace(finish=lambda: None)

        return SimpleNamespace(login=login, init=init), calls

    def test_loads_key_from_restricted_file_and_prefers_file_over_env(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        key_file = tmp_path / "wandb-key"
        secret = "wandb-per-validator-secret-value"
        key_file.write_text(f"{secret}\n", encoding="utf-8")
        key_file.chmod(0o600)

        fake_wandb, calls = self._fake_wandb()
        monkeypatch.setitem(sys.modules, "wandb", fake_wandb)
        monkeypatch.setenv("WANDB_API_KEY", "fallback-env-secret")

        with caplog.at_level(logging.DEBUG, logger="ditto.validator.telemetry"):
            telemetry = build_telemetry(
                TelemetryConfig(
                    mode="online",
                    project="ditto-sn118",
                    entity="heyditto",
                    run_name=None,
                    api_key_file=str(key_file),
                ),
                validator_hotkey=_VALIDATOR,
                netuid=118,
            )

        assert telemetry.enabled is True
        assert calls["login"] == [{"key": secret, "relogin": True}]
        assert len(calls["init"]) == 1
        assert calls["init"][0]["mode"] == "online"
        assert secret not in caplog.text
        assert "fallback-env-secret" not in caplog.text

    def test_accepts_mode_0400_key_file(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        key_file = tmp_path / "wandb-key-ro"
        key_file.write_text("wandb-readonly-secret", encoding="utf-8")
        key_file.chmod(0o400)

        fake_wandb, calls = self._fake_wandb()
        monkeypatch.setitem(sys.modules, "wandb", fake_wandb)
        monkeypatch.delenv("WANDB_API_KEY", raising=False)

        telemetry = build_telemetry(
            TelemetryConfig(
                mode="online",
                project="p",
                entity=None,
                run_name=None,
                api_key_file=str(key_file),
            ),
            validator_hotkey=_VALIDATOR,
            netuid=118,
        )

        assert telemetry.enabled is True
        assert calls["login"] == [{"key": "wandb-readonly-secret", "relogin": True}]

    def test_overly_permissive_key_file_fails_open_without_leaking_secret(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        key_file = tmp_path / "wandb-key-0644"
        secret = "super-sensitive-0644-secret"
        key_file.write_text(f"{secret}\n", encoding="utf-8")
        key_file.chmod(0o644)

        fake_wandb, calls = self._fake_wandb()
        monkeypatch.setitem(sys.modules, "wandb", fake_wandb)
        monkeypatch.delenv("WANDB_API_KEY", raising=False)

        with caplog.at_level(logging.WARNING, logger="ditto.validator.telemetry"):
            telemetry = build_telemetry(
                TelemetryConfig(
                    mode="online",
                    project="p",
                    entity=None,
                    run_name=None,
                    api_key_file=str(key_file),
                ),
                validator_hotkey=_VALIDATOR,
                netuid=118,
            )

        assert telemetry.enabled is False
        assert calls["login"] == []
        assert calls["init"] == []
        assert "overly permissive mode 0644" in caplog.text
        assert secret not in caplog.text

    @pytest.mark.parametrize(
        ("contents", "expected_log"),
        [
            ("", "is empty"),
            ("   \n", "is empty"),
            ("line-one-secret\nline-two-secret\n", "single-line"),
            ("line-one-secret\r\n", "single-line"),
        ],
    )
    def test_empty_or_multiline_key_file_fails_open_without_leaking(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        caplog: pytest.LogCaptureFixture,
        contents: str,
        expected_log: str,
    ) -> None:
        key_file = tmp_path / "wandb-key-bad"
        key_file.write_bytes(contents.encode("utf-8"))
        key_file.chmod(0o600)

        fake_wandb, calls = self._fake_wandb()
        monkeypatch.setitem(sys.modules, "wandb", fake_wandb)
        monkeypatch.delenv("WANDB_API_KEY", raising=False)

        with caplog.at_level(logging.WARNING, logger="ditto.validator.telemetry"):
            telemetry = build_telemetry(
                TelemetryConfig(
                    mode="online",
                    project="p",
                    entity=None,
                    run_name=None,
                    api_key_file=str(key_file),
                ),
                validator_hotkey=_VALIDATOR,
                netuid=118,
            )

        assert telemetry.enabled is False
        assert calls["login"] == []
        assert calls["init"] == []
        assert expected_log in caplog.text
        assert "line-one-secret" not in caplog.text
        assert "line-two-secret" not in caplog.text

    def test_falls_back_to_env_key_when_file_unset_or_missing(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        fake_wandb, calls = self._fake_wandb()
        monkeypatch.setitem(sys.modules, "wandb", fake_wandb)
        monkeypatch.setenv("WANDB_API_KEY", "  env-fallback-secret  ")

        telemetry = build_telemetry(
            TelemetryConfig(
                mode="online",
                project="p",
                entity=None,
                run_name=None,
                api_key_file=str(tmp_path / "does-not-exist"),
            ),
            validator_hotkey=_VALIDATOR,
            netuid=118,
        )

        assert telemetry.enabled is True
        assert calls["login"] == [{"key": "env-fallback-secret", "relogin": True}]

    def test_missing_key_in_online_mode_fails_open_without_importing_wandb(
        self, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
    ) -> None:
        fake_wandb, calls = self._fake_wandb()
        monkeypatch.setitem(sys.modules, "wandb", fake_wandb)
        monkeypatch.delenv("WANDB_API_KEY", raising=False)

        with caplog.at_level(logging.WARNING, logger="ditto.validator.telemetry"):
            telemetry = build_telemetry(
                TelemetryConfig(
                    mode="online",
                    project="p",
                    entity=None,
                    run_name=None,
                    api_key_file=None,
                ),
                validator_hotkey=_VALIDATOR,
                netuid=118,
            )

        assert telemetry.enabled is False
        assert calls["login"] == []
        assert calls["init"] == []
        assert "no valid W&B API key" in caplog.text

    def test_login_exception_never_logs_key_material(
        self, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
    ) -> None:
        secret = "wandb-secret-in-exception-message"

        def failing_login(**_kwargs: object) -> bool:
            raise RuntimeError(f"auth failed for {secret}")

        fake_wandb = SimpleNamespace(
            login=failing_login,
            init=lambda **_kwargs: SimpleNamespace(finish=lambda: None),
        )
        monkeypatch.setitem(sys.modules, "wandb", fake_wandb)
        monkeypatch.setenv("WANDB_API_KEY", secret)

        with caplog.at_level(logging.WARNING, logger="ditto.validator.telemetry"):
            telemetry = build_telemetry(
                TelemetryConfig(mode="online", project="p", entity=None, run_name=None),
                validator_hotkey=_VALIDATOR,
                netuid=118,
            )

        assert telemetry.enabled is False
        assert "wandb login failed (RuntimeError)" in caplog.text
        assert secret not in caplog.text

    def test_offline_mode_does_not_require_api_key(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        fake_wandb, calls = self._fake_wandb()
        monkeypatch.setitem(sys.modules, "wandb", fake_wandb)
        monkeypatch.delenv("WANDB_API_KEY", raising=False)

        telemetry = build_telemetry(
            TelemetryConfig(mode="offline", project="p", entity=None, run_name=None),
            validator_hotkey=_VALIDATOR,
            netuid=118,
        )

        assert telemetry.enabled is True
        assert calls["login"] == []
        assert len(calls["init"]) == 1
        assert calls["init"][0]["mode"] == "offline"


class TestConfirmationFailureTelemetry:
    """Confirmation slot failures publish an allowlisted class, never a message.

    The protocol hand-back reason has only four values, so without this a
    repeatable lane break is invisible fleet-wide: the exception survives only
    in one validator's host logs, unreachable for managed validators.
    """

    def test_publishes_allowlisted_scalars_and_counts_by_class(self) -> None:
        logged: list[dict[str, object]] = []
        telemetry = ValidatorTelemetry(
            TelemetryConfig(mode="disabled", project="p", entity=None, run_name=None),
            validator_hotkey=_VALIDATOR,
            netuid=118,
        )
        telemetry._run = SimpleNamespace()
        telemetry._wandb = SimpleNamespace(
            log=lambda payload, **_kwargs: logged.append(payload)
        )

        for _ in range(2):
            telemetry.record_confirmation_failure(
                ConfirmationFailureStat(
                    failure_class="dittobench",
                    stage="running_confirmation",
                    hand_back_reason="execution_failed",
                )
            )

        assert logged[0]["confirmation/failure_class"] == "dittobench"
        assert logged[0]["confirmation/failure_stage"] == "running_confirmation"
        assert logged[0]["confirmation/hand_back_reason"] == "execution_failed"
        assert logged[1]["confirmation/failure_total"] == 2
        assert logged[1]["confirmation/failures_by_class/dittobench"] == 2

    def test_a_logging_failure_never_propagates(self) -> None:
        def boom(_payload: object, **_kwargs: object) -> None:
            raise RuntimeError("wandb down")

        telemetry = ValidatorTelemetry(
            TelemetryConfig(mode="disabled", project="p", entity=None, run_name=None),
            validator_hotkey=_VALIDATOR,
            netuid=118,
        )
        telemetry._run = SimpleNamespace()
        telemetry._wandb = SimpleNamespace(log=boom)

        telemetry.record_confirmation_failure(
            ConfirmationFailureStat(
                failure_class="timeout",
                stage="finalizing",
                hand_back_reason="deadline",
            )
        )


class TestConfirmationLongMemDiagnosticsTelemetry:
    """A completed official zero must still say which boundary the harness failed at."""

    def _stat(self, **overrides: object) -> ConfirmationLongMemDiagnosticsStat:
        base: dict[str, object] = {
            "bundle_id": "85447c2e-27fe-4263-9f7a-f07049dabcb1",
            "case_count": 48,
            "received_failures": 48,
            "received_failure_kinds": {"http_status_503": 48},
            "received_failure_reader_attempts": 196,
            "received_failure_reader_agent_rejections": 196,
            "received_failure_embedding_dispatches": 48,
        }
        base.update(overrides)
        return ConfirmationLongMemDiagnosticsStat(**base)  # type: ignore[arg-type]

    def test_disabled_sink_is_a_no_op(self) -> None:
        telemetry = ValidatorTelemetry(
            TelemetryConfig(mode="disabled", project="p", entity=None, run_name=None),
            validator_hotkey=_VALIDATOR,
            netuid=118,
        )
        telemetry.record_confirmation_longmem_diagnostics(self._stat())

    def test_publishes_counts_and_allowlisted_kind_metrics(self) -> None:
        logged: list[dict[str, object]] = []
        telemetry = ValidatorTelemetry(
            TelemetryConfig(mode="disabled", project="p", entity=None, run_name=None),
            validator_hotkey=_VALIDATOR,
            netuid=118,
        )
        telemetry._run = SimpleNamespace()
        telemetry._wandb = SimpleNamespace(
            log=lambda payload, **_kwargs: logged.append(payload)
        )

        telemetry.record_confirmation_longmem_diagnostics(
            self._stat(
                received_failure_kinds={
                    "http_status_503": 47,
                    "missing_final_text": 1,
                    # Never minted by the scorer; must not become a metric name.
                    "Bad Kind/With Slash": 1,
                }
            )
        )

        assert len(logged) == 1
        payload = logged[0]
        assert payload["confirmation/longmem_bundle_id"] == (
            "85447c2e-27fe-4263-9f7a-f07049dabcb1"
        )
        assert payload["confirmation/longmem_case_count"] == 48
        assert payload["confirmation/longmem_received_failures"] == 48
        assert payload["confirmation/longmem_received_failure_reader_attempts"] == 196
        assert (
            payload["confirmation/longmem_received_failure_reader_agent_rejections"]
            == 196
        )
        assert (
            payload["confirmation/longmem_received_failure_embedding_dispatches"] == 48
        )
        assert (
            payload["confirmation/longmem_received_failure_kinds/http_status_503"] == 47
        )
        assert (
            payload["confirmation/longmem_received_failure_kinds/missing_final_text"]
            == 1
        )
        assert not any("Bad Kind" in key for key in payload)

    def test_publishes_judge_injection_only_diagnostics(self) -> None:
        logged: list[dict[str, object]] = []
        telemetry = ValidatorTelemetry(
            TelemetryConfig(mode="disabled", project="p", entity=None, run_name=None),
            validator_hotkey=_VALIDATOR,
            netuid=118,
        )
        telemetry._run = SimpleNamespace()
        telemetry._wandb = SimpleNamespace(
            log=lambda payload, **_kwargs: logged.append(payload)
        )

        telemetry.record_confirmation_longmem_diagnostics(
            self._stat(
                received_failures=0,
                received_failure_kinds={},
                received_failure_reader_attempts=0,
                received_failure_reader_agent_rejections=0,
                received_failure_embedding_dispatches=0,
                judge_injection_flagged_cases=2,
                judge_injection_signals={
                    "instruction_override": 2,
                    "verdict_forcing": 1,
                    "Bad Signal/Name": 1,
                },
            )
        )

        assert len(logged) == 1
        payload = logged[0]
        assert payload["confirmation/longmem_received_failures"] == 0
        assert payload["confirmation/longmem_judge_injection_flagged_cases"] == 2
        assert (
            payload["confirmation/longmem_judge_injection_signals/instruction_override"]
            == 2
        )
        assert (
            payload["confirmation/longmem_judge_injection_signals/verdict_forcing"] == 1
        )
        assert not any("Bad Signal" in key for key in payload)

    def test_a_logging_failure_never_propagates(self) -> None:
        def boom(_payload: object, **_kwargs: object) -> None:
            raise RuntimeError("wandb down")

        telemetry = ValidatorTelemetry(
            TelemetryConfig(mode="disabled", project="p", entity=None, run_name=None),
            validator_hotkey=_VALIDATOR,
            netuid=118,
        )
        telemetry._run = SimpleNamespace()
        telemetry._wandb = SimpleNamespace(log=boom)

        telemetry.record_confirmation_longmem_diagnostics(self._stat())


class TestConfirmationFailureClass:
    """The classifier is an allowlist: unknown types must not leak their name."""

    def test_unknown_type_is_bucketed_not_passed_through(self) -> None:
        class TotallyNovelSecretNamedError(Exception):
            pass

        assert (
            confirmation_failure_class(TotallyNovelSecretNamedError("secret detail"))
            == "unclassified"
        )
