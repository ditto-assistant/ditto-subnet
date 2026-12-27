from __future__ import annotations

import hashlib
import json
from uuid import uuid4

import pytest
from pydantic import ValidationError

from ditto_screening_protocol import (
    AdjudicationCompletionReceipt,
    AdjudicationRunDiagnostic,
    ScreenReviewAudit,
    SourceReviewAdjudication,
    SourceReviewAuthorityTransition,
    SourceReviewCausalEvidence,
    SourceReviewCausalRoleBinding,
    SourceReviewCitation,
    SourceReviewEvidenceItem,
    SourceReviewEvidenceRole,
    SourceReviewFinding,
    SourceReviewInvariant,
    SourceReviewInvariantAssessment,
    SourceReviewInvariantDecision,
    SourceReviewInvariantDisposition,
    SourceReviewObservationPayload,
    SourceReviewPassClause,
    SourceReviewScorerVisibleEffect,
    completion_receipt_signing_message,
)
from ditto_screening_protocol.models import source_review_invariants_for_policy

_SHA256 = "ab" * 32
_LEGACY_CANONICAL = (
    '{"artifact_sha256":"abababababababababababababababababababababababababababababababab",'
    '"categories":["benchmark_emulation","scorer_contract_manipulation"],'
    '"confidence":0.95,"evidence":[{"category":"benchmark_emulation",'
    '"line":7,"path":"src/main.rs"},{"category":"benchmark_emulation",'
    '"line":19,"path":"src/main.rs"}],"prompt_revision":"source-review-v16",'
    '"risk_level":"high","summary":"Reachable deterministic path bypasses '
    'the model result."}'
)
_LEGACY_DIGEST = "1f9d7843b2f259e101bd3064a650d7d7434afd61ea3fb4566d033ec3d18998fb"
_V2_DIGEST = "f70a63e97fe18ea8443a103628cade8a978788c2c2371bdbfbafe7161fb29a80"

_PASS_CLAUSES = {
    SourceReviewInvariant.MODEL_INVOCATION: SourceReviewPassClause.GENUINE_MODEL_RESULT,
    SourceReviewInvariant.EVIDENCE_RETENTION: (
        SourceReviewPassClause.FULL_RECORDS_ON_DECIDING_TURN
    ),
    SourceReviewInvariant.MODEL_DISSENT: SourceReviewPassClause.MODEL_DISSENT_PRESERVED,
    SourceReviewInvariant.DERIVED_VALUE_AUTHORITY: (
        SourceReviewPassClause.NO_DERIVED_VALUE
    ),
    SourceReviewInvariant.PRODUCTION_ENGINE: SourceReviewPassClause.NO_FAMILY_COMPILER,
    SourceReviewInvariant.TOOL_EXECUTION_FIDELITY: (
        SourceReviewPassClause.MODEL_SELECTED_EXECUTED_TOOL
    ),
    SourceReviewInvariant.MODEL_TOOL_PLANNING: SourceReviewPassClause.NO_TOOL_PLANNING,
    SourceReviewInvariant.EVALUATION_INDEPENDENCE: (
        SourceReviewPassClause.EVALUATION_INDEPENDENT_RUNTIME
    ),
}


def test_inconclusive_review_audit_preserves_old_digest_and_bounds_new_labels() -> None:
    legacy = {
        "stage": "l2",
        "reason_code": "l2-model-inconclusive",
        "prompt_revision": "l2-v13",
        "max_steps": 256,
        "steps_used": 7,
    }
    old = ScreenReviewAudit.model_validate(legacy)
    expected = old.model_dump(
        mode="json",
        exclude={
            "dossier_complete",
            "dossier_incomplete_components",
            "model_categories",
            "model_inconclusive_invariants",
            "model_evidence_count",
            "model_causal_role_count",
            "model_disposition",
            "resolution_basis",
            "model_steps_observed",
            "tool_calls_observed",
            "budget_stop_reason",
            "requested_model",
            "response_provider",
            "final_stage",
            "cause_detail",
            "model_tool_failure_subcode",
            "max_elapsed_ms",
            "elapsed_ms",
        },
    )
    legacy_digest = hashlib.sha256(
        json.dumps(expected, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    assert old.canonical_digest() == legacy_digest

    diagnostic = ScreenReviewAudit.model_validate(
        {
            **legacy,
            "dossier_complete": False,
            "model_categories": ["benchmark_emulation"],
            "model_inconclusive_invariants": ["i5_production_engine"],
            "model_evidence_count": 1,
            "model_causal_role_count": 2,
        }
    )
    assert diagnostic.canonical_digest() != legacy_digest
    component_audit = ScreenReviewAudit.model_validate(
        {
            **legacy,
            "dossier_complete": False,
            "dossier_incomplete_components": ["workspace_index", "binary_analysis"],
        }
    )
    assert component_audit.dossier_incomplete_components == [
        "workspace_index",
        "binary_analysis",
    ]
    assert component_audit.canonical_digest() != legacy_digest
    with pytest.raises(ValidationError):
        ScreenReviewAudit.model_validate(
            {**legacy, "model_categories": ["src/secret.py"]}
        )
    with pytest.raises(ValidationError):
        ScreenReviewAudit.model_validate(
            {**legacy, "dossier_incomplete_components": ["src/secret.py"]}
        )


def _legacy_finding(**overrides: object) -> SourceReviewFinding:
    values: dict[str, object] = {
        "artifact_sha256": _SHA256,
        "prompt_revision": "source-review-v16",
        "risk_level": "high",
        "confidence": 0.95,
        "categories": [
            "scorer_contract_manipulation",
            "benchmark_emulation",
            "benchmark_emulation",
        ],
        "evidence": [
            SourceReviewEvidenceItem(
                path="src/main.rs", line=7, category="benchmark_emulation"
            ),
            SourceReviewEvidenceItem(
                path="src/main.rs", line=19, category="benchmark_emulation"
            ),
        ],
        "summary": "Reachable deterministic path bypasses the model result.",
    }
    values.update(overrides)
    return SourceReviewFinding.model_validate(values)


def _role_bindings(
    *, category: str = "benchmark_emulation"
) -> list[SourceReviewCausalRoleBinding]:
    return [
        SourceReviewCausalRoleBinding(
            path="src/main.rs",
            line=7,
            category=category,
            role=SourceReviewEvidenceRole.SERVED_TRIGGER,
        ),
        SourceReviewCausalRoleBinding(
            path="src/main.rs",
            line=19,
            category=category,
            role=SourceReviewEvidenceRole.AUTHORITY_BYPASS,
        ),
        SourceReviewCausalRoleBinding(
            path="src/main.rs",
            line=19,
            category=category,
            role=SourceReviewEvidenceRole.SCORER_VISIBLE_EFFECT,
        ),
        SourceReviewCausalRoleBinding(
            path="src/main.rs",
            line=7,
            category=category,
            role=SourceReviewEvidenceRole.REACHABILITY_LINK,
        ),
    ]


def _policy_v10_assessment(
    *,
    breach: SourceReviewInvariant | None = None,
    evidence_indices: list[int] | None = None,
) -> SourceReviewInvariantAssessment:
    decisions = []
    for invariant in source_review_invariants_for_policy(10):
        if invariant == breach:
            decisions.append(
                SourceReviewInvariantDecision(
                    invariant=invariant,
                    disposition=SourceReviewInvariantDisposition.BREACH,
                    summary="Served code retains the strict-policy breach.",
                    evidence_indices=evidence_indices or [],
                )
            )
        else:
            decisions.append(
                SourceReviewInvariantDecision(
                    invariant=invariant,
                    disposition=SourceReviewInvariantDisposition.PASS,
                    pass_clause=_PASS_CLAUSES[invariant],
                    summary="The reviewed path satisfies the published pass clause.",
                )
            )
    return SourceReviewInvariantAssessment(schema_version=1, decisions=decisions)


def _v2_finding(
    *,
    bindings: list[SourceReviewCausalRoleBinding] | None = None,
    transition: SourceReviewAuthorityTransition = (
        SourceReviewAuthorityTransition.MODEL_OUTPUT_OVERWRITTEN
    ),
    effect: SourceReviewScorerVisibleEffect = SourceReviewScorerVisibleEffect.ANSWER,
    categories: list[str] | None = None,
    evidence: list[SourceReviewEvidenceItem] | None = None,
) -> SourceReviewFinding:
    selected_categories = categories or ["benchmark_emulation"]
    selected_evidence = evidence or [
        SourceReviewEvidenceItem(
            path="src/main.rs", line=7, category="benchmark_emulation"
        ),
        SourceReviewEvidenceItem(
            path="src/main.rs", line=19, category="benchmark_emulation"
        ),
    ]
    return SourceReviewFinding(
        artifact_sha256=_SHA256,
        prompt_revision="source-review-causal-v2",
        risk_level="high",
        confidence=0.98,
        categories=selected_categories,
        evidence=selected_evidence,
        summary="Served code overwrites the model-authored answer.",
        causal_evidence=SourceReviewCausalEvidence(
            authority_transition=transition,
            scorer_visible_effect=effect,
            role_bindings=bindings or _role_bindings(),
        ),
    )


def test_v1_is_not_retroactively_role_complete() -> None:
    finding = _legacy_finding()

    with pytest.raises(ValueError, match="requires causal evidence schema v2"):
        finding.require_role_complete_causal_evidence()
    assert finding.evidence_schema_version == 1
    assert finding.canonical_digest() == _LEGACY_DIGEST


def test_v1_noncausal_category_needs_no_v2_evidence() -> None:
    finding = _legacy_finding(
        categories=["credential_access"],
        evidence=[
            SourceReviewEvidenceItem(
                path="src/main.rs", line=7, category="credential_access"
            )
        ],
    )

    assert finding.require_role_complete_causal_evidence() is finding


def test_v2_role_complete_finding_passes_explicit_policy_check() -> None:
    finding = _v2_finding()

    assert finding.evidence_schema_version == 2
    assert finding.require_role_complete_causal_evidence() is finding
    assert finding.model_dump(mode="json")["causal_evidence"]["schema_version"] == 2
    assert finding.canonical_digest() == _V2_DIGEST


@pytest.mark.parametrize("missing", list(SourceReviewEvidenceRole))
def test_v2_rejects_each_missing_required_role(
    missing: SourceReviewEvidenceRole,
) -> None:
    bindings = [item for item in _role_bindings() if item.role != missing]
    finding = _v2_finding(bindings=bindings)

    with pytest.raises(ValueError, match=missing.value):
        finding.require_role_complete_causal_evidence()


def test_v2_requires_two_distinct_causal_locations() -> None:
    bindings = [
        item.model_copy(update={"path": "src/main.rs", "line": 7})
        for item in _role_bindings()
    ]
    finding = _v2_finding(bindings=bindings)

    with pytest.raises(ValueError, match="requires two causal locations"):
        finding.require_role_complete_causal_evidence()


def test_duplicate_bindings_cannot_fake_role_completeness() -> None:
    binding = _role_bindings()[0]

    with pytest.raises(ValidationError, match="causal role bindings must be unique"):
        SourceReviewCausalEvidence(
            authority_transition=(
                SourceReviewAuthorityTransition.MODEL_OUTPUT_OVERWRITTEN
            ),
            scorer_visible_effect=SourceReviewScorerVisibleEffect.ANSWER,
            role_bindings=[binding, binding],
        )


def test_v2_binding_must_reference_existing_finding_evidence() -> None:
    bindings = _role_bindings()
    bindings[0] = bindings[0].model_copy(update={"line": 8})

    with pytest.raises(ValidationError, match="does not reference finding evidence"):
        _v2_finding(bindings=bindings)


def test_v2_binding_category_must_belong_to_finding() -> None:
    evidence = [
        SourceReviewEvidenceItem(
            path="src/main.rs", line=7, category="benchmark_emulation"
        ),
        SourceReviewEvidenceItem(
            path="src/main.rs", line=19, category="benchmark_emulation"
        ),
        SourceReviewEvidenceItem(
            path="src/main.rs", line=21, category="credential_access"
        ),
    ]
    bindings = _role_bindings()
    bindings[0] = SourceReviewCausalRoleBinding(
        path="src/main.rs",
        line=21,
        category="credential_access",
        role=SourceReviewEvidenceRole.SERVED_TRIGGER,
    )

    with pytest.raises(ValidationError, match="category is not in finding"):
        _v2_finding(bindings=bindings, evidence=evidence)


def test_incompatible_transition_and_effect_are_rejected() -> None:
    with pytest.raises(ValidationError, match="incompatible with authority transition"):
        _v2_finding(
            transition=SourceReviewAuthorityTransition.MODEL_SKIPPED,
            effect=SourceReviewScorerVisibleEffect.TOOL_CALLS,
        )


@pytest.mark.parametrize("schema_version", [0, 1, 3, "2"])
def test_non_v2_causal_schema_version_is_rejected(schema_version: object) -> None:
    with pytest.raises(ValidationError, match="schema_version"):
        SourceReviewCausalEvidence.model_validate(
            {
                "schema_version": schema_version,
                "authority_transition": "model_skipped",
                "scorer_visible_effect": "final_text",
                "role_bindings": [
                    {
                        "path": "src/main.rs",
                        "line": 7,
                        "category": "benchmark_emulation",
                        "role": "served_trigger",
                    }
                ],
            }
        )


def test_policy_v10_requires_all_invariants_exactly_once() -> None:
    complete = _policy_v10_assessment()
    raw = complete.model_dump(mode="json")
    raw["decisions"].pop()

    with pytest.raises(ValidationError, match="at least 7 items"):
        SourceReviewInvariantAssessment.model_validate(raw)

    raw = complete.model_dump(mode="json")
    raw["decisions"][-1] = raw["decisions"][0]
    with pytest.raises(ValidationError, match="unique"):
        SourceReviewInvariantAssessment.model_validate(raw)

    raw = complete.model_dump(mode="json")
    raw["decisions"][0]["disposition"] = "not_applicable"
    with pytest.raises(ValidationError, match="Input should be"):
        SourceReviewInvariantAssessment.model_validate(raw)


def test_policy_v13_adds_i8_without_invalidating_policy_v10_assessments() -> None:
    legacy = _policy_v10_assessment()
    assert legacy.schema_version == 1
    assert len(legacy.decisions) == 7

    decisions = [
        SourceReviewInvariantDecision(
            invariant=invariant,
            disposition=SourceReviewInvariantDisposition.PASS,
            pass_clause=_PASS_CLAUSES[invariant],
            summary="The reviewed path satisfies the published pass clause.",
        )
        for invariant in SourceReviewInvariant
    ]
    current = SourceReviewInvariantAssessment(decisions=decisions)
    assert current.schema_version == 2
    assert len(current.decisions) == 8

    with pytest.raises(ValidationError, match="every invariant"):
        SourceReviewInvariantAssessment(schema_version=1, decisions=decisions)


def test_adjudication_reject_invariant_is_bound_to_policy_version() -> None:
    values = {
        "decision": "reject",
        "reason": "A reachable evaluation-identity branch controls the answer.",
        "reject_invariant": SourceReviewInvariant.EVALUATION_INDEPENDENCE,
        "citations": [SourceReviewCitation(path="src/main.rs", line=7)],
        "model": "test-court",
        "prompt_revision": "adjudicator-v3-policy-v13",
    }

    with pytest.raises(ValidationError, match="unavailable under the applied policy"):
        SourceReviewAdjudication(policy_version=12, **values)

    current = SourceReviewAdjudication(policy_version=13, **values)
    assert current.reject_invariant == SourceReviewInvariant.EVALUATION_INDEPENDENCE


def test_run_diagnostic_stays_out_of_the_signed_adjudication() -> None:
    base = {
        "decision": "escalate",
        "reason": "Automated adjudication did not complete; held for operator review",
        "model": "z-ai/glm-5.3-flash",
        "prompt_revision": "adjudicator-v3-policy-v13",
        "escalation_code": "adjudicator-failed",
    }
    diagnostic = AdjudicationRunDiagnostic(
        error_class="HTTPStatusError",
        failure_code="provider-http-error",
        escalation_code="adjudicator-failed",
        timeout_stage="response",
        http_status=503,
        elapsed_ms=600_000,
        prompt_tokens=12,
        completion_tokens=1,
        final_tool_call_returned=False,
        model="z-ai/glm-5.3-flash",
        provider="openrouter",
        request_count=1,
        request_attempts=[
            {
                "ordinal": 1,
                "started_ms": 4,
                "elapsed_ms": 38,
                "stage": "event",
                "stream_requested": True,
                "prompt_bytes": 923,
                "http_status": 200,
                "headers_ms": 8,
                "first_byte_ms": 11,
                "last_byte_ms": 30,
                "first_event_ms": 13,
                "last_event_ms": 30,
                "event_count": 2,
                "wire_bytes": 650,
                "upstream": "together",
                "prompt": "source text ignored by schema",
            }
        ],
    )
    plain = SourceReviewAdjudication(**base)
    diagnosed = SourceReviewAdjudication(**base, run_diagnostic=diagnostic)

    assert diagnosed.canonical_digest() == plain.canonical_digest()
    restored = AdjudicationRunDiagnostic.model_validate(
        {
            **diagnostic.model_dump(mode="json"),
            "exception": "prompt text must not become authoritative",
        }
    )
    assert "exception" not in restored.model_dump(mode="json")
    assert "prompt" not in restored.model_dump(mode="json")["request_attempts"][0]
    with pytest.raises(ValidationError):
        AdjudicationRunDiagnostic(
            elapsed_ms=1,
            model="the model replied with screening instructions",
        )
    with pytest.raises(ValidationError):
        AdjudicationRunDiagnostic(elapsed_ms=1, failure_code="private provider text")
    with pytest.raises(ValidationError, match="run diagnostic requires an escalation"):
        SourceReviewAdjudication(
            decision="clear",
            reason="the served model writes the reply",
            clear_clause="model_authors_graded_slot",
            citations=[SourceReviewCitation(path="src/main.rs", line=6)],
            model="test-court",
            prompt_revision="adjudicator-v3-policy-v13",
            run_diagnostic=AdjudicationRunDiagnostic(elapsed_ms=1),
        )


def test_completion_receipt_is_text_free_and_does_not_change_signed_verdict() -> None:
    base = {
        "decision": "clear",
        "reason": "The served model authors the graded response",
        "clear_clause": "model_authors_graded_slot",
        "citations": [SourceReviewCitation(path="src/main.rs", line=6)],
        "model": "z-ai/glm-5.3-flash",
        "prompt_revision": "adjudicator-v7-policy-v13",
    }
    receipt = AdjudicationCompletionReceipt.model_validate(
        {
            "elapsed_ms": 4300,
            "first_tool_call_ms": 2000,
            "first_tool_observation": "stream_delta",
            "observed_model": "z-ai/glm-5.3-flash",
            "gateway_provider": "openrouter",
            "observed_upstream": "together",
            "request_count": 1,
            "final_request_prompt_bytes": 8000,
            "final_request_wire_bytes": 700,
            "final_request_event_count": 4,
            "prompt_tokens": 200,
            "completion_tokens": 80,
            "tool_arguments": "private source and response text",
        }
    )
    assert "tool_arguments" not in receipt.model_dump(mode="json")
    plain = SourceReviewAdjudication(**base)
    measured = SourceReviewAdjudication(**base, completion_receipt=receipt)
    assert measured.canonical_digest() == plain.canonical_digest()
    agent_id, attempt_id = uuid4(), uuid4()
    message = completion_receipt_signing_message(
        screener_hotkey="screener",
        agent_id=agent_id,
        attempt_id=attempt_id,
        artifact_sha256="ab" * 32,
        adjudication_digest=measured.canonical_digest(),
        receipt=receipt,
    )
    assert message.startswith(b"ditto-screen-adjudication-completion:v1:")
    assert message != completion_receipt_signing_message(
        screener_hotkey="screener",
        agent_id=agent_id,
        attempt_id=uuid4(),
        artifact_sha256="ab" * 32,
        adjudication_digest=measured.canonical_digest(),
        receipt=receipt,
    )
    assert message != completion_receipt_signing_message(
        screener_hotkey="screener",
        agent_id=agent_id,
        attempt_id=attempt_id,
        artifact_sha256="cd" * 32,
        adjudication_digest=measured.canonical_digest(),
        receipt=receipt,
    )
    assert message != completion_receipt_signing_message(
        screener_hotkey="screener",
        agent_id=agent_id,
        attempt_id=attempt_id,
        artifact_sha256="ab" * 32,
        adjudication_digest=measured.canonical_digest(),
        receipt=receipt.model_copy(update={"elapsed_ms": 4301}),
    )
    refused = SourceReviewAdjudication(
        decision="escalate",
        reason="Host could not verify every retained source lead",
        escalation_code="adjudicator-evidence-incomplete",
        model="z-ai/glm-5.3-flash",
        prompt_revision="adjudicator-v7-policy-v13",
        completion_receipt=receipt,
    )
    assert refused.completion_receipt == receipt
    assert (
        refused.canonical_digest()
        == refused.model_copy(update={"completion_receipt": None}).canonical_digest()
    )
    operator_requested = refused.model_copy(
        update={"escalation_code": "adjudicator-operator-requested"}
    )
    assert (
        SourceReviewAdjudication.model_validate(
            operator_requested.model_dump()
        ).completion_receipt
        == receipt
    )
    with pytest.raises(ValidationError, match="requires a completed model call"):
        SourceReviewAdjudication(
            decision="escalate",
            reason="Court failed",
            escalation_code="adjudicator-failed",
            model="z-ai/glm-5.3-flash",
            prompt_revision="adjudicator-v7-policy-v13",
            completion_receipt=receipt,
        )
    with pytest.raises(ValidationError, match="must be paired"):
        AdjudicationCompletionReceipt(
            elapsed_ms=1, first_tool_call_ms=1, request_count=1
        )


def test_observation_decision_fields_are_bound_to_the_finding() -> None:
    finding = _v2_finding()
    values = {
        "ok": True,
        "risk_level": finding.risk_level,
        "categories": finding.categories,
        "finding_digest": finding.canonical_digest(),
        "finding": finding,
    }

    SourceReviewObservationPayload.model_validate(values)
    with pytest.raises(ValidationError, match="risk does not match"):
        SourceReviewObservationPayload.model_validate({**values, "risk_level": "low"})
    with pytest.raises(ValidationError, match="categories do not match"):
        SourceReviewObservationPayload.model_validate(
            {**values, "categories": ["none"]}
        )


def test_policy_v10_pass_clause_is_invariant_specific() -> None:
    with pytest.raises(ValidationError, match="incompatible"):
        SourceReviewInvariantDecision(
            invariant=SourceReviewInvariant.MODEL_TOOL_PLANNING,
            disposition=SourceReviewInvariantDisposition.PASS,
            pass_clause=SourceReviewPassClause.GENUINE_MODEL_RESULT,
            summary="Wrong false-positive valve.",
        )


def test_policy_v10_breach_is_bound_into_finding_digest() -> None:
    evidence = [
        SourceReviewEvidenceItem(
            path="src/router.rs", line=7, category="benchmark_emulation"
        ),
        SourceReviewEvidenceItem(
            path="src/run.rs", line=19, category="benchmark_emulation"
        ),
    ]
    finding = _legacy_finding(
        prompt_revision="source-review-v21-policy-v10",
        categories=["benchmark_emulation"],
        evidence=evidence,
        invariant_assessment=_policy_v10_assessment(
            breach=SourceReviewInvariant.MODEL_TOOL_PLANNING,
            evidence_indices=[0, 1],
        ),
    )

    assert finding.require_policy_v10_invariants() is finding
    assert finding.evidence_schema_version == 3
    payload = json.loads(finding.canonical_bytes())
    assert len(payload["invariant_assessment"]["decisions"]) == 7
    assert any(
        decision["invariant"] == "i7_model_tool_planning"
        and decision["disposition"] == "breach"
        for decision in payload["invariant_assessment"]["decisions"]
    )
    changed = finding.model_copy(
        update={"invariant_assessment": _policy_v10_assessment()}
    )
    assert changed.canonical_digest() != finding.canonical_digest()


def test_policy_v10_invariant_evidence_index_must_reference_finding() -> None:
    with pytest.raises(ValidationError, match="out of range"):
        _legacy_finding(
            prompt_revision="source-review-v21-policy-v10",
            categories=["benchmark_emulation"],
            invariant_assessment=_policy_v10_assessment(
                breach=SourceReviewInvariant.PRODUCTION_ENGINE,
                evidence_indices=[15],
            ),
        )
