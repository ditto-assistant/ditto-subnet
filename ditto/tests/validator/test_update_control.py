"""Tests for the local validator update/drain coordination contract."""

from __future__ import annotations

import stat
from pathlib import Path

from ditto.validator.update_control import (
    bootstrap_should_start_drained,
    mark_bootstrap_resumed,
)


def test_bootstrap_resume_marker_survives_process_restart(tmp_path: Path) -> None:
    marker = tmp_path / "resumed"

    assert bootstrap_should_start_drained(True, marker_path=marker)
    assert mark_bootstrap_resumed(marker_path=marker)

    assert not bootstrap_should_start_drained(True, marker_path=marker)
    assert not bootstrap_should_start_drained(False, marker_path=tmp_path / "missing")
    assert stat.S_IMODE(marker.stat().st_mode) == 0o600


def test_bootstrap_resume_marker_prunes_prior_deployment_tokens(
    tmp_path: Path,
) -> None:
    previous = tmp_path / "previous.resumed"
    current = tmp_path / "current.resumed"
    previous.write_text("resumed\n")

    assert mark_bootstrap_resumed(marker_path=current)

    assert current.read_text() == "resumed\n"
    assert not previous.exists()
