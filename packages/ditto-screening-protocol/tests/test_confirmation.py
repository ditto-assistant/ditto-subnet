"""Canonical Bench v9 confirmation evidence and Go adapter guards."""

from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from ditto_screening_protocol.confirmation import (
    AblationEvidence,
    ConfirmationCompletionReport,
)
from ditto_screening_protocol.confirmation_wire import (
    ConfirmationWireError,
    ablation_envelope_from_go,
    completion_report_from_go_fixture,
    longmem_envelope_from_go,
)

_FIXTURE_PATH = (
    Path(__file__).resolve().parents[3]
    / "services"
    / "dittobench-api"
    / "internal"
    / "confirmationwire"
    / "testdata"
    / "go_confirmation_evidence_v9.json"
)
_ZERO_LONGMEM_FIXTURE_PATH = (
    Path(__file__).resolve().parents[3]
    / "services"
    / "dittobench-api"
    / "internal"
    / "longmemeval"
    / "testdata"
    / "go_longmem_official_zero_v2.json"
)


_V12_FIXTURE_PATH = _FIXTURE_PATH.with_name("go_confirmation_evidence_v12.json")
_UNAVAILABLE_ABLATION_PATH = _FIXTURE_PATH.with_name("go_ablation_unavailable_v9.json")
_OBSERVATIONAL_DROP_PATH = _FIXTURE_PATH.with_name(
    "go_ablation_observational_drop_v9.json"
)


def _fixture() -> dict[str, object]:
    return json.loads(_FIXTURE_PATH.read_text())


def _v12_fixture() -> dict[str, object]:
    return json.loads(_V12_FIXTURE_PATH.read_text())


def _report() -> ConfirmationCompletionReport:
    return completion_report_from_go_fixture(
        _fixture(),
        ablation_coordinator_latency_ms=444,
    )


def test_real_go_official_zero_fixture_normalizes_without_synthetic_receipts() -> None:
    raw = json.loads(_ZERO_LONGMEM_FIXTURE_PATH.read_text())
    envelope = longmem_envelope_from_go(raw)

    assert envelope.request_count == 0
    assert envelope.input_tokens == 0
    assert envelope.output_tokens == 0
    assert envelope.provider_cost_microusd == 0
    assert envelope.evidence.score.case_count == 12
    assert envelope.evidence.score.longmem_mean_micros == 0
    assert envelope.evidence.score.longmem_stderr_micros == 0
    assert all(row.correct == 0 for row in envelope.evidence.score.per_capability)
    assert all(row.requests == 0 for row in envelope.evidence.provider_evidence)
    assert all(
        row.receipt_set_sha256 == "" for row in envelope.evidence.provider_evidence
    )


def test_official_zero_requires_explicit_empty_receipt() -> None:
    raw = json.loads(_ZERO_LONGMEM_FIXTURE_PATH.read_text())
    evidence = raw["evidence"]
    assert isinstance(evidence, dict)
    providers = evidence["provider_evidence"]
    assert isinstance(providers, list)
    first = providers[0]
    assert isinstance(first, dict)
    del first["receipt_set_sha256"]
    with pytest.raises(ConfirmationWireError, match="fields drifted"):
        longmem_envelope_from_go(raw)


def _unused_reader_official_zero_fixture() -> dict[str, object]:
    raw = json.loads(_ZERO_LONGMEM_FIXTURE_PATH.read_text())
    evidence = raw["evidence"]
    assert isinstance(evidence, dict)
    providers = evidence["provider_evidence"]
    assert isinstance(providers, list)
    judge = providers[0]
    assert isinstance(judge, dict) and judge["lane"] == "judge"
    judge.update(
        {
            "requests": 12,
            "successes": 12,
            "receipted_requests": 12,
            "prompt_tokens": 120,
            "completion_tokens": 12,
            "total_tokens": 132,
            "cost_usd_micros": 1200,
            "receipt_set_sha256": "e" * 64,
        }
    )
    raw["go_evidence_sha256"] = hashlib.sha256(
        json.dumps(evidence, ensure_ascii=False, separators=(",", ":")).encode()
    ).hexdigest()
    return raw


def test_unused_reader_official_zero_requires_complete_judge_receipts() -> None:
    raw = _unused_reader_official_zero_fixture()
    envelope = longmem_envelope_from_go(raw)
    assert envelope.request_count == 12
    assert envelope.input_tokens == 120
    assert envelope.output_tokens == 12
    assert envelope.provider_cost_microusd == 1200
    assert envelope.evidence.score.longmem_mean_micros == 0
    assert [row.lane for row in envelope.evidence.provider_evidence] == [
        "judge",
        "reader",
    ]

    mutations: dict[str, object] = {
        "positive score": ("score", "longmem_mean", 1),
        "missing judge receipt": ("judge", "receipted_requests", 11),
        "extra judge request": ("judge", "requests", 13),
    }
    for mutation in mutations.values():
        changed = _unused_reader_official_zero_fixture()
        evidence = changed["evidence"]
        assert isinstance(evidence, dict)
        target, field, value = mutation
        if target == "score":
            score = evidence["score"]
            assert isinstance(score, dict)
            score[field] = value
        else:
            providers = evidence["provider_evidence"]
            assert isinstance(providers, list)
            judge = providers[0]
            assert isinstance(judge, dict)
            judge[field] = value
        changed["go_evidence_sha256"] = hashlib.sha256(
            json.dumps(evidence, ensure_ascii=False, separators=(",", ":")).encode()
        ).hexdigest()
        with pytest.raises(
            ValidationError,
            match="mixed LongMem provider evidence|every provider request",
        ):
            longmem_envelope_from_go(changed)

    duplicate = _unused_reader_official_zero_fixture()
    evidence = duplicate["evidence"]
    assert isinstance(evidence, dict)
    providers = evidence["provider_evidence"]
    assert isinstance(providers, list)
    providers.append(copy.deepcopy(providers[1]))
    duplicate["go_evidence_sha256"] = hashlib.sha256(
        json.dumps(evidence, ensure_ascii=False, separators=(",", ":")).encode()
    ).hexdigest()
    with pytest.raises(ValidationError, match="mixed LongMem provider evidence"):
        longmem_envelope_from_go(duplicate)


def test_native_longmem_capability_order_is_frozen_before_normalization() -> None:
    fixture = copy.deepcopy(_fixture())
    longmem = fixture["longmemeval"]
    assert isinstance(longmem, dict)
    evidence = longmem["evidence"]
    assert isinstance(evidence, dict)
    score = evidence["score"]
    assert isinstance(score, dict)
    capabilities = score["per_capability"]
    assert isinstance(capabilities, list)
    score["per_capability"] = list(reversed(capabilities))
    longmem["go_evidence_sha256"] = hashlib.sha256(
        json.dumps(evidence, ensure_ascii=False, separators=(",", ":")).encode()
    ).hexdigest()

    with pytest.raises(ConfirmationWireError, match="frozen order"):
        completion_report_from_go_fixture(
            fixture,
            ablation_coordinator_latency_ms=444,
        )


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("delta_micros", 499_999, "paired means"),
        ("semantic_factor_bps", 10_000, "semantic factor"),
        ("affected_call_count", 0, "affected-call count"),
    ],
)
def test_ablation_semantics_are_enforced_in_shared_model(
    field: str,
    value: int,
    message: str,
) -> None:
    evidence = _report().inference_ablation.evidence.model_dump(mode="json")
    evidence[field] = value
    with pytest.raises(ValidationError, match=message):
        AblationEvidence.model_validate(evidence)


def test_go_dimension_digest_is_verified_before_normalization() -> None:
    fixture = copy.deepcopy(_fixture())
    longmem = fixture["longmemeval"]
    assert isinstance(longmem, dict)
    evidence = longmem["evidence"]
    assert isinstance(evidence, dict)
    evidence["dataset_revision"] = "fabricated"

    with pytest.raises(ConfirmationWireError, match="Go evidence digest mismatch"):
        completion_report_from_go_fixture(
            fixture,
            ablation_coordinator_latency_ms=444,
        )


def test_shared_go_adapter_rejects_self_consistent_v1_positive_claim() -> None:
    fixture = copy.deepcopy(_fixture())
    dimension = fixture["inference_ablation"]
    assert isinstance(dimension, dict)
    evidence = dimension["evidence"]
    assert isinstance(evidence, dict)
    evidence.update(
        {
            "status": "passed",
            "reason": "threshold_met",
            "ablated_mean": 0.7,
            "delta": 0.2,
            "semantic_factor": 1,
        }
    )
    dimension["go_evidence_sha256"] = hashlib.sha256(
        json.dumps(evidence, ensure_ascii=False, separators=(",", ":")).encode()
    ).hexdigest()

    with pytest.raises(ConfirmationWireError, match="unsupported Go ablation"):
        completion_report_from_go_fixture(
            fixture,
            ablation_coordinator_latency_ms=444,
        )


def test_counterfactual_reason_cannot_label_a_completed_result() -> None:
    evidence = _report().inference_ablation.evidence.model_dump(mode="json")
    evidence["reason"] = "counterfactual_proof_unavailable"

    with pytest.raises(ValidationError, match="active unavailable"):
        AblationEvidence.model_validate(evidence)


def test_observational_drop_cannot_label_off_or_a_sub_threshold_delta() -> None:
    evidence = _report().inference_ablation.evidence.model_dump(mode="json")
    evidence.update(
        {
            "mode": "off",
            "status": "failed",
            "reason": "observational_drop_not_causal",
            "baseline_mean_micros": 900_000,
            "ablated_mean_micros": 400_000,
            "delta_micros": 500_000,
            "semantic_factor_bps": 0,
            "applied_factor_bps": 0,
        }
    )
    with pytest.raises(ValidationError, match="completed active-mode failure"):
        AblationEvidence.model_validate(evidence)

    evidence["mode"] = "shadow"
    evidence["applied_factor_bps"] = 10_000
    evidence["baseline_mean_micros"] = 700_000
    evidence["ablated_mean_micros"] = 600_000
    evidence["delta_micros"] = 100_000
    with pytest.raises(ValidationError, match="threshold-meeting delta"):
        AblationEvidence.model_validate(evidence)


def test_evidence_from_an_unconfirmable_epoch_is_refused() -> None:
    """Widening must not become "accept whatever the producer claims".

    The producer's own digest is re-derived here so the rejection is proved on
    the bench_version check itself, not incidentally on a digest mismatch.
    """
    raw = _v12_fixture()
    longmem = raw["longmemeval"]
    assert isinstance(longmem, dict)
    evidence = longmem["evidence"]
    assert isinstance(evidence, dict)
    evidence["bench_version"] = 8
    longmem["go_evidence_sha256"] = hashlib.sha256(
        json.dumps(evidence, ensure_ascii=False, separators=(",", ":")).encode()
    ).hexdigest()

    with pytest.raises(ConfirmationWireError, match="unsupported bench_version"):
        longmem_envelope_from_go(longmem)


def test_production_unavailable_ablation_converts_without_score_commitments() -> None:
    """The live shadow high-drop path, not a hand-mutated failed fixture.

    Go omitempty drops the paired score SHAs on unavailable evidence. The
    converter must accept that exact marshal — sample_count and affected
    calls stay, numeric gates do not — or prepare-report 409s after execute.
    """
    raw = json.loads(_UNAVAILABLE_ABLATION_PATH.read_text())
    for intervention in ("inference", "embedding"):
        dimension = raw[intervention]
        assert isinstance(dimension, dict)
        envelope = ablation_envelope_from_go(
            dimension, expected_intervention=intervention
        )
        evidence_raw = dimension["evidence"]
        assert isinstance(evidence_raw, dict)
        assert "baseline_scores_sha256" not in evidence_raw
        assert "ablated_scores_sha256" not in evidence_raw
        assert envelope.status == "unavailable"
        assert envelope.evidence.status == "unavailable"
        assert envelope.evidence.reason == "counterfactual_proof_unavailable"
        assert envelope.evidence.baseline_scores_sha256 is None
        assert envelope.evidence.ablated_scores_sha256 is None
        assert envelope.evidence.delta_micros is None
        assert envelope.evidence.semantic_factor_bps is None
        assert envelope.evidence.sample_count == 2
        assert envelope.evidence.affected_call_count == 4


def test_production_shadow_high_drop_converts_as_completed_observation() -> None:
    raw = json.loads(_OBSERVATIONAL_DROP_PATH.read_text())
    for intervention in ("inference", "embedding"):
        dimension = raw[intervention]
        assert isinstance(dimension, dict)
        envelope = ablation_envelope_from_go(
            dimension, expected_intervention=intervention
        )
        assert envelope.status == "completed"
        assert envelope.evidence.status == "failed"
        assert envelope.evidence.reason == "observational_drop_not_causal"
        assert envelope.evidence.delta_micros == 800_000
        assert envelope.evidence.semantic_factor_bps == 0
        assert envelope.evidence.applied_factor_bps == 10_000
        assert envelope.evidence.sample_count == 2
        assert envelope.evidence.affected_call_count == 4
