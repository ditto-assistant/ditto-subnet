"""Tests for the one-command local DittoBench practice wrapper."""

from __future__ import annotations

import argparse
import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest

from ditto.miner_cli.commands import practice
from ditto.miner_cli.errors import MinerCliError


def _args(**overrides: object) -> argparse.Namespace:
    values: dict[str, object] = {
        "starter_kit": None,
        "run_size": "small",
        "bench_version": None,
        "seed": None,
        "timeout": 7200,
        "report": None,
        "longmem_eval": False,
        "longmem_limit": None,
        "longmem_shards": 5,
        "gates": False,
        "keep_artifacts": None,
    }
    values.update(overrides)
    return argparse.Namespace(**values)


def test_rehearsal_argv_forwards_the_v13_gate_replay(tmp_path: Path) -> None:
    command = practice.rehearsal_argv(
        _args(gates=True, keep_artifacts=tmp_path / "kept")
    )
    assert command.count("--gates") == 1
    assert command[command.index("--keep-artifacts") + 1] == str(tmp_path / "kept")
    without_dir = practice.rehearsal_argv(_args(gates=True))
    assert "--gates" in without_dir
    assert "--keep-artifacts" not in without_dir


def test_rehearsal_argv_forwards_the_dueling_slice_options() -> None:
    default = practice.rehearsal_argv(_args())
    assert "--no-slice" not in default
    assert "--slice-sandbox" not in default
    command = practice.rehearsal_argv(
        _args(bench_version=16, no_slice=True, slice_sandbox="docker")
    )
    assert command.count("--no-slice") == 1
    assert command[command.index("--slice-sandbox") + 1] == "docker"


def _assert_runner_rejects_before_work(command: list[str], message: str) -> None:
    flag = message.split()[0]
    assert flag in command
    completed = subprocess.run(
        command, capture_output=True, text=True, timeout=60, check=False
    )
    assert completed.returncode == 2
    assert message in completed.stderr


def test_keep_artifacts_without_gates_fails_fast(tmp_path: Path) -> None:
    command = practice.rehearsal_argv(_args(keep_artifacts=tmp_path / "kept"))
    _assert_runner_rejects_before_work(command, "--keep-artifacts requires --gates")
    assert not (tmp_path / "kept").exists()


def test_rehearsal_argv_forwards_every_reproducibility_option(tmp_path: Path) -> None:
    command = practice.rehearsal_argv(
        _args(
            starter_kit=tmp_path / "kit",
            run_size="full",
            bench_version=11,
            seed=42,
            timeout=99,
            report=tmp_path / "report.json",
            longmem_eval=True,
            longmem_limit=12,
            longmem_shards=3,
        )
    )
    for flag, value in (
        ("--starter-kit", str(tmp_path / "kit")),
        ("--run-size", "full"),
        ("--bench-version", "11"),
        ("--seed", "42"),
        ("--timeout", "99"),
        ("--report", str(tmp_path / "report.json")),
        ("--longmem-limit", "12"),
        ("--longmem-shards", "3"),
    ):
        assert command[command.index(flag) + 1] == value
    assert command.count("--longmem-eval") == 1


def test_run_returns_child_status_without_shell_interpolation() -> None:
    completed: subprocess.CompletedProcess[bytes] = subprocess.CompletedProcess(
        ["practice"], 7
    )
    with (
        patch.object(Path, "is_file", return_value=True),
        patch.object(practice.subprocess, "run", return_value=completed) as run,
    ):
        assert practice.run(_args()) == 7
    called = run.call_args.args[0]
    assert isinstance(called, list)
    assert run.call_args.kwargs == {"check": False}


def test_run_fails_actionably_without_source_assets() -> None:
    with (
        patch.object(Path, "is_file", return_value=False),
        pytest.raises(MinerCliError, match="ditto-subnet source checkout"),
    ):
        practice.run(_args())
