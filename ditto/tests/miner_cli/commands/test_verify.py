"""Unit tests for :mod:`ditto.miner_cli.commands.verify`."""

from __future__ import annotations

import argparse
from pathlib import Path

import pytest

from ditto.miner_cli.commands.verify import run


def make_args(tar_path: Path) -> argparse.Namespace:
    return argparse.Namespace(tar_path=tar_path, network="local", verbose=False)


class TestVerify:
    def test_missing_file_exits_one_and_prints_to_stderr(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        exit_code = run(make_args(tmp_path / "nope.tar.gz"))

        captured = capsys.readouterr()
        assert exit_code == 1
        assert captured.err
        # Per-check table should not have been printed.
        assert "CHECK" not in captured.out
