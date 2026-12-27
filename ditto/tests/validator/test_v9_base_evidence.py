"""Typed and canonical Bench v9 base-evidence contract tests."""

from __future__ import annotations

import copy
from datetime import UTC, datetime
from pathlib import Path

import pytest
from pydantic import ValidationError

from ditto.api_models.validator import (
    ScoreReport,
    V9BaseEvidence,
    V9ScoreGateEvidence,
)

_ARTIFACT = "ab" * 32
_DATASET = "cd" * 32
_TRANSCRIPT = "ef" * 32
_CROSS_LANGUAGE_VECTOR = (
    Path(__file__).resolve().parents[3]
    / "services/dittobench-api/testdata/v9_base_contract_vectors.json"
)


def _gates() -> dict:
    return {
        "schema_version": 1,
        "bench_version": 9,
        "rollout_mode": "enforce",
        "threshold_profile": {
            "id": "v9-honest-v8-calibration-2026-08-08",
            "manifest_sha256": (
                "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"
            ),
        },
        "model_use": {
            "administered_cases": 12,
            "eligible_cases": 10,
            "successful_inference_cases": 9,
            "missing_inference_cases": 1,
            "observed_requests": 13,
            "successful_requests": 11,
            "prompt_tokens": 1100,
            "completion_tokens": 220,
            "excluded": {
                "preflight": 1,
                "ablation": 0,
                "undelivered": 1,
                "validator_fault": 0,
            },
            "case_attribution_complete": True,
            "request_coverage_bps": 10000,
            "coverage_bps": 9000,
            "threshold_bps": 9000,
            "result": "passed",
            "factor_bps": 10000,
        },
        "authoritative_tool": {
            "expected_executions": 10,
            "matched_executions": 9,
            "missing_executions": 1,
            "unexpected_executions": 0,
            "observed_executions": 9,
            "coverage_bps": 9000,
            "threshold_bps": 9000,
            "result": "passed",
            "factor_bps": 10000,
        },
    }


def _base() -> dict:
    gates = V9ScoreGateEvidence.model_validate(_gates())
    return {
        "schema_version": 1,
        "bench_version": 9,
        "score_contract": {
            "revision": "bench-v9-base-2026-08-08",
            "manifest_sha256": "12" * 32,
        },
        "run_id": "run-v9-vector",
        "artifact_sha256": _ARTIFACT,
        "dataset_sha256": _DATASET,
        "transcript_sha256": _TRANSCRIPT,
        "ordinary_composite_micros": 812345,
        "ordinary_stderr_micros": 12345,
        "score_gates": _gates(),
        "score_gates_sha256": gates.digest_hex(),
        "semantic_gate_factor_bps": 10000,
        "applied_gate_factor_bps": 10000,
        "effective_composite_micros": 812345,
        "effective_stderr_micros": 12345,
    }


def _report() -> dict:
    base = V9BaseEvidence.model_validate(_base())
    return {
        "run_id": "run-v9-vector",
        "bench_version": 9,
        "base_evidence_sha256": base.digest_hex(),
        "seed": 42,
        "composite": 0.812345,
        "raw_composite": 0.812345,
        "tool_mean": 0.9,
        "memory_mean": 0.75,
        "median_ms": 800,
        "n": 12,
        "composite_stderr": 0.012345,
        "generated_at": datetime(2026, 8, 8, tzinfo=UTC),
        "per_case": [],
        "structural_fingerprint": None,
        "details": {
            "dataset_sha256": _DATASET,
            "transcript_sha256": _TRANSCRIPT,
            "v9_base": _base(),
        },
    }


def test_score_report_accepts_complete_digest_verified_v9_evidence() -> None:
    report = ScoreReport.model_validate(_report())
    assert (
        report.base_evidence_sha256
        == V9BaseEvidence.model_validate(_base()).digest_hex()
    )


@pytest.mark.parametrize(
    ("field", "value", "match"),
    [
        ("run_id", "other-run", "run_id"),
        ("base_evidence_sha256", "00" * 32, "base_evidence_sha256"),
        ("composite", 0.7, "effective composite"),
        ("composite_stderr", 0.02, "effective stderr"),
    ],
)
def test_score_report_rejects_tampered_v9_identity(
    field: str, value: object, match: str
) -> None:
    report = _report()
    report[field] = value
    with pytest.raises(ValidationError, match=match):
        ScoreReport.model_validate(report)


def test_pre_v9_report_bytes_and_shape_reject_v9_only_fields() -> None:
    report = _report()
    report["bench_version"] = 8
    with pytest.raises(ValidationError, match="only valid for benchmark v9"):
        ScoreReport.model_validate(report)

    clean = copy.deepcopy(report)
    clean.pop("base_evidence_sha256")
    clean["details"].pop("v9_base")
    ScoreReport.model_validate(clean)
