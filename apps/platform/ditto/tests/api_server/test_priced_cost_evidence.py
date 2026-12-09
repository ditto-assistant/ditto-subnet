"""Bench v16 priced inference cost on the stored, public and owner projections.

The scorer reports ``details.priced_cost`` (whole-run inference priced at the
contract's locked rates and the factor it maps to). Platform carries the block
on every gate-evidence surface, adds the dollar figures, and recomputes the
factor from the block's own token counts with the shared Python mirror of the
Go rule; a block the published rule does not reproduce is flagged, never
corrected. Inputs are the shared Go/Python vectors.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from ditto.api_models.validator import ScoreReport
from ditto.api_server.gate_evidence import build_gate_evidence

_FIXTURE = (
    Path(__file__).resolve().parents[1] / "api_models/fixtures/score_report_v13.json"
)
_VECTORS = (
    Path(__file__).resolve().parents[5]
    / "services/dittobench-api/internal/scoregates/testdata/priced_cost_vectors.json"
)


def _vector(name: str) -> dict[str, Any]:
    vectors = json.loads(_VECTORS.read_text())["vectors"]
    return next(v for v in vectors if v["name"] == name)


def _report_with(priced_cost: object) -> ScoreReport:
    raw = json.loads(_FIXTURE.read_text())
    raw["details"]["priced_cost"] = priced_cost
    return ScoreReport.model_validate(raw)


def test_a_block_the_rule_does_not_reproduce_is_flagged() -> None:
    block = dict(_vector("v15_full_catalog")["summary"])
    block["factor_bps"] = block["applied_factor_bps"] = 10_000
    stored = build_gate_evidence(_report_with(block), bench_version=16)
    assert stored is not None
    assert stored["priced_cost"]["factor_bps"] == 10_000
    assert stored["priced_cost"]["rule_consistent"] is False
