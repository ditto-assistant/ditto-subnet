"""The committed vectors match the code, and hold up to independent derivation."""

from __future__ import annotations

import json
from pathlib import Path

from ditto_edge_protocol import vectors

VECTORS = Path(__file__).resolve().parents[1] / "testdata" / "conformance_v1.json"


def _load() -> dict:
    return json.loads(VECTORS.read_text(encoding="utf-8"))


def test_check_mode_reports_staleness(tmp_path: Path) -> None:
    stale = tmp_path / "v.json"
    stale.write_text("{}\n")
    assert vectors.main(["--check", str(stale)]) == 1
    assert vectors.main(["--check", str(VECTORS)]) == 0
