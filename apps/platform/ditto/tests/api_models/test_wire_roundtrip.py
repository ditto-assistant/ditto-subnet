"""Cross-repo wire round-trip: the Go scoring engine's ScoreReport survives ingest.

``fixtures/score_report_v3.json`` is emitted by the Go source of truth
(``dittobench-datagen/protocol``) with every wire field populated, including the
bench_version 3 audit fields (``result_usage``, ``twin_group``, ``confidence``,
``observed``, ``injection``). Pydantic's default ``extra="ignore"`` silently
drops any key the model does not declare, so this test is the drift guard the
v3 review asked for (finding 16): if the Go protocol grows a field, regenerate
the fixture and this test fails until the model declares it. The ditto-subnet
copy of these models carries the same fixture and test.

Regenerate the fixture from a dittobench-datagen checkout with a small program
that marshals a fully-populated ``protocol.ScoreReport`` (see the PR that added
this file), or copy the emitted report of any bench_version 3 run.
"""

import copy
import json
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from ditto.api_models import ScoreReport
from ditto.api_models.validator import V9BaseEvidence, V9ScoreGateEvidence

FIXTURE = Path(__file__).parent / "fixtures" / "score_report_v3.json"
V9_VECTOR = (
    Path(__file__).resolve().parents[5]
    / "services/dittobench-api/testdata/v9_base_contract_vectors.json"
)

# Wire keys the Go engine emits whose absence from the parsed model would mean
# silent data loss. ``details`` is deliberately opaque (dict), so its inner
# keys always survive and are asserted verbatim instead.
V3_CASE_AUDIT_FIELDS = {
    "result_usage",
    "twin_group",
    "confidence",
    "observed",
    "injection",
}


def _fixture() -> dict:
    return json.loads(FIXTURE.read_text())


def _go_omitted_zero_v9_report() -> dict[str, Any]:
    details = copy.deepcopy(json.loads(V9_VECTOR.read_text())["vectors"][0]["details"])
    model_use = details["score_gates"]["model_use"]
    model_use.update(
        successful_inference_cases=0,
        missing_inference_cases=3,
        observed_requests=0,
        successful_requests=0,
        prompt_tokens=0,
        completion_tokens=0,
        case_attribution_complete=True,
        request_coverage_bps=0,
        coverage_bps=0,
        result="zero_inference",
        factor_bps=0,
    )
    gates = V9ScoreGateEvidence.model_validate(details["score_gates"])
    details.update(
        score_gates_sha256=gates.digest_hex(),
        semantic_gate_factor_bps=0,
        applied_gate_factor_bps=0,
        effective_composite_micros=0,
        effective_stderr_micros=0,
    )
    evidence = V9BaseEvidence.model_validate(details)
    return {
        "run_id": details["run_id"],
        "bench_version": 9,
        "base_evidence_sha256": evidence.digest_hex(),
        "seed": 42,
        "composite": 0.0,
        "tool_mean": 0.0,
        "memory_mean": 0.0,
        "median_ms": 1,
        "n": 351,
        "generated_at": "2026-08-11T00:00:00Z",
        "per_case": [],
        "details": {
            "dataset_sha256": details["dataset_sha256"],
            "transcript_sha256": details["transcript_sha256"],
            "v9_base": details,
        },
    }


def test_go_omitted_zero_v9_stderr_round_trips_into_platform() -> None:
    raw = _go_omitted_zero_v9_report()
    assert "composite_stderr" not in raw

    report = ScoreReport.model_validate(raw)

    assert report.composite == 0.0
    assert report.composite_stderr == 0.0


def test_nonzero_v9_evidence_still_rejects_omitted_stderr() -> None:
    raw = _go_omitted_zero_v9_report()
    raw["details"]["v9_base"]["effective_stderr_micros"] = 1

    with pytest.raises(ValidationError):
        ScoreReport.model_validate(raw)


# ---------------------------------------------------------------------------
# bench_version 13: the v10 tool-provenance record and the v13 gate records.
# ``fixtures/score_report_v13.json`` is a ``protocol.ScoreReport`` marshalled
# by the Go engine on the v13 scorer branches (catalog gate, claim provenance,
# twins/cost) and unioned field-by-field -- so every key here is what the
# scorer really emits, not a Python-side guess. Before this fixture existed,
# ``tool_provenance`` / ``catalog`` / ``claim_provenance`` / ``inference_cost``
# / ``relation`` were silently stripped at ingest (pydantic ``extra="ignore"``),
# which is exactly the drift this test guards.

FIXTURE_V13 = Path(__file__).parent / "fixtures" / "score_report_v13.json"

V13_CASE_WIRE_FIELDS = {
    "audit_half",
    "undelivered",
    "validator_fault",
    "allow_extra_tools",
    "relation",
    "tool_provenance",
    "catalog",
    "claim_provenance",
    "inference_cost",
}


def _fixture_v13() -> dict:
    return json.loads(FIXTURE_V13.read_text())
