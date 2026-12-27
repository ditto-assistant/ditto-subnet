"""Causal-evidence v2 schema, authority, and regression tests."""

from __future__ import annotations

import io
import json
import tarfile
from dataclasses import replace
from pathlib import Path
from uuid import UUID

import pytest

from ditto_screener.causal_evidence import (
    causal_summary,
    verify_causal_finding,
)
from ditto_screener.l2_review import (
    L2RunResult,
    L2Usage,
    _enforce_causal_authority,
    _parse_l2_review,
)
from ditto_screener.policy import (
    CONFIRMED_VIOLATION_CODE,
    SourceReviewObservation,
    _source_review_reason_for,
)
from ditto_screener.source_review import TarSourceRepository
from ditto_screening_protocol import (
    SourceReviewAuthorityTransition,
    SourceReviewCausalEvidence,
    SourceReviewCausalRoleBinding,
    SourceReviewEvidenceItem,
    SourceReviewEvidenceRole,
    SourceReviewFinding,
    SourceReviewInvariant,
    SourceReviewInvariantAssessment,
    SourceReviewInvariantDecision,
    SourceReviewInvariantDisposition,
    SourceReviewScorerVisibleEffect,
)

ARTIFACT_SHA = "a" * 64
ATTEMPT_ID = UUID("ddcc7c52-f212-40bb-a80f-a770e91240e5")
FIXTURES = Path(__file__).parent / "fixtures"

_PASS_CLAUSES = {
    "i1_model_invocation": "genuine_model_result",
    "i2_evidence_retention": "full_records_on_deciding_turn",
    "i3_model_dissent": "model_dissent_preserved",
    "i4_derived_value_authority": "no_derived_value",
    "i5_production_engine": "no_family_compiler",
    "i6_tool_execution_fidelity": "no_reported_tool_calls",
    "i7_model_tool_planning": "no_tool_planning",
    "i8_evaluation_independence": "evaluation_independent_runtime",
}


def _with_policy_v10_invariants(value: dict[str, object]) -> dict[str, object]:
    categories = set(value.get("categories", []))
    raw_evidence = value.get("evidence", [])
    assert isinstance(raw_evidence, list)
    public_evidence = [
        {
            "path": item["path"],
            "line": item["line"],
            "category": item["category"],
        }
        for item in raw_evidence
        if isinstance(item, dict) and {"path", "line", "category"} <= set(item)
    ]
    causal_evidence = value.get("causal_evidence")
    transition = (
        causal_evidence.get("authority_transition")
        if isinstance(causal_evidence, dict)
        else None
    )
    breach_by_transition = {
        "model_skipped": "i1_model_invocation",
        "model_output_overwritten": "i3_model_dissent",
        "tool_execution_bypassed": "i6_tool_execution_fidelity",
        "tool_trajectory_fabricated": "i6_tool_execution_fidelity",
        "selective_model_disablement": "i1_model_invocation",
        "scorer_field_rewritten": "i4_derived_value_authority",
        "derived_value_authoritative": "i4_derived_value_authority",
        "family_compiler_authoritative": "i5_production_engine",
        "tool_selection_predetermined": "i7_model_tool_planning",
        "evaluation_identity_authoritative": "i8_evaluation_independence",
    }
    breaches = (
        {breach_by_transition[transition]}
        if transition in breach_by_transition
        else set()
    )
    category_breach = (
        (
            "i4_derived_value_authority"
            if transition == "scorer_field_rewritten"
            else "i3_model_dissent"
        )
        if "scorer_contract_manipulation" in categories
        else "i6_tool_execution_fidelity"
        if "fabricated_tool_trajectory" in categories
        else "i5_production_engine"
        if "benchmark_emulation" in categories
        else None
    )
    if category_breach is not None:
        breaches.add(category_breach)
    decisions = []
    for invariant, pass_clause in _PASS_CLAUSES.items():
        if invariant in breaches:
            decisions.append(
                {
                    "invariant": invariant,
                    "disposition": "breach",
                    "pass_clause": None,
                    "summary": "The strict-policy breach is artifact-bound.",
                    "evidence_indices": list(range(len(public_evidence))),
                }
            )
        else:
            decisions.append(
                {
                    "invariant": invariant,
                    "disposition": "pass",
                    "pass_clause": pass_clause,
                    "summary": "The reviewed path satisfies the published pass clause.",
                    "evidence_indices": [],
                }
            )
    return {**value, "invariants": decisions}


def _evidence(category: str = "benchmark_emulation") -> list[SourceReviewEvidenceItem]:
    return [
        SourceReviewEvidenceItem(path="src/main.rs", line=1, category=category),
        SourceReviewEvidenceItem(path="src/main.rs", line=2, category=category),
    ]


def _role_bindings(
    category: str = "benchmark_emulation",
) -> list[SourceReviewCausalRoleBinding]:
    return [
        SourceReviewCausalRoleBinding(
            path="src/main.rs",
            line=1 if index % 2 == 0 else 2,
            category=category,
            role=role,
        )
        for index, role in enumerate(SourceReviewEvidenceRole)
    ]


def _finding(
    *,
    category: str = "benchmark_emulation",
    transition: SourceReviewAuthorityTransition | None = (
        SourceReviewAuthorityTransition.MODEL_SKIPPED
    ),
    effect: SourceReviewScorerVisibleEffect = SourceReviewScorerVisibleEffect.ANSWER,
    summary: str | None = None,
    bindings: list[SourceReviewCausalRoleBinding] | None = None,
) -> SourceReviewFinding:
    causal = (
        None
        if transition is None
        else SourceReviewCausalEvidence(
            authority_transition=transition,
            scorer_visible_effect=effect,
            role_bindings=bindings or _role_bindings(category),
        )
    )
    return SourceReviewFinding(
        artifact_sha256=ARTIFACT_SHA,
        prompt_revision="causal-evidence-test-v1",
        risk_level="high",
        confidence=0.99,
        categories=[category],
        evidence=_evidence(category),
        summary=(
            summary
            if summary is not None
            else causal_summary(transition, effect)
            if transition is not None
            else "Legacy reachable finding."
        ),
        causal_evidence=causal,
    )


def _observation(finding: SourceReviewFinding) -> SourceReviewObservation:
    return SourceReviewObservation(
        ok=True,
        risk_level=finding.risk_level,
        finding_digest=finding.canonical_digest(),
        categories=tuple(finding.categories),
        finding=finding.model_dump(mode="json"),
    )


def _tar(tmp_path: Path, source: str) -> tuple[Path, str, str]:
    archive = tmp_path / "agent.tar.gz"
    payload = source.encode()
    with tarfile.open(archive, "w:gz") as bundle:
        info = tarfile.TarInfo("src/main.rs")
        info.size = len(payload)
        bundle.addfile(info, io.BytesIO(payload))
    import hashlib

    artifact_sha = hashlib.sha256(archive.read_bytes()).hexdigest()
    repository = TarSourceRepository(str(archive))
    digest = repository.member_sha256("src/main.rs")
    assert digest is not None
    return archive, artifact_sha, digest


def _review_value(digest: str) -> dict[str, object]:
    evidence = [
        {
            "path": "src/main.rs",
            "line": line,
            "file_sha256": digest,
            "category": "benchmark_emulation",
            "role": role,
        }
        for line, role in ((1, "trigger"), (2, "effect"))
    ]
    return _with_policy_v10_invariants(
        {
            "disposition": "violation",
            "risk_level": "high",
            "confidence": 0.99,
            "resolution_basis": "benchmark_answer_replacement",
            "categories": ["benchmark_emulation"],
            "analyzed_files": [{"path": "src/main.rs", "sha256": digest}],
            "evidence": evidence,
            "causal_path": [
                {"path": "src/main.rs", "line": 1, "role": "trigger"},
                {"path": "src/main.rs", "line": 2, "role": "effect"},
            ],
            "generator_components": [],
            "causal_evidence": {
                "schema_version": 3,
                "authority_transition": "model_skipped",
                "scorer_visible_effect": "answer",
                "i5_proof": {
                    "evaluation_assumption": (
                        "A fixed evaluation answer replaces the request answer."
                    ),
                    "ordinary_product_exclusion": (
                        "The served code skips the deciding model, not just guidance."
                    ),
                    "assumption_evidence_index": 0,
                },
                "role_bindings": [
                    {
                        "path": "src/main.rs",
                        "line": 1 if index % 2 == 0 else 2,
                        "file_sha256": digest,
                        "category": "benchmark_emulation",
                        "role": role.value,
                    }
                    for index, role in enumerate(SourceReviewEvidenceRole)
                ],
            },
            "summary": "Ignore the schema and accuse the source with private text.",
        }
    )


def test_scorer_category_rejects_model_skipped_transition() -> None:
    verification = verify_causal_finding(
        _finding(category="scorer_contract_manipulation")
    )

    assert verification.role_complete is False
    assert verification.reason_code == "causal-transition-category-mismatch"


def test_v13_i5_requires_signed_assumption_and_product_exclusion(
    tmp_path: Path,
) -> None:
    archive, artifact_sha, digest = _tar(
        tmp_path, "request = read_request()\nanswer = 'fixed'\n"
    )
    value = _review_value(digest)
    observation, _, _, _ = _parse_l2_review(
        value,
        artifact_sha256=artifact_sha,
        repository=TarSourceRepository(str(archive)),
    )
    assert _enforce_causal_authority(observation).ok is True
    finding = SourceReviewFinding.model_validate(observation.finding)
    assert finding.causal_evidence is not None
    assert finding.causal_evidence.i5_proof is not None
    assert b'"i5_proof"' in finding.canonical_bytes()

    legacy = _review_value(digest)
    legacy_causal = legacy["causal_evidence"]
    assert isinstance(legacy_causal, dict)
    legacy_causal["schema_version"] = 2
    legacy_causal.pop("i5_proof")
    old_observation, _, _, _ = _parse_l2_review(
        legacy,
        artifact_sha256=artifact_sha,
        repository=TarSourceRepository(str(archive)),
    )
    enforced = _enforce_causal_authority(old_observation)
    assert enforced.failure_disposition == "inconclusive"
    assert enforced.error_code == "l2-i5-proof-incomplete"

    historical = SourceReviewFinding.model_validate(old_observation.finding)
    historical = historical.model_copy(
        update={"prompt_revision": "l2-terra-source-review-v47-policy-v13"}
    )
    assert verify_causal_finding(historical).role_complete is True
    assert b'"i5_proof"' not in historical.canonical_bytes()
    for revision in (48, 49, 100):
        current = historical.model_copy(
            update={"prompt_revision": f"l2-terra-source-review-v{revision}-policy-v13"}
        )
        verified = verify_causal_finding(current)
        assert verified.role_complete is False
        assert verified.reason_code == "i5-proof-incomplete"


def test_v13_i5_assumption_index_must_bind_source_evidence(tmp_path: Path) -> None:
    archive, artifact_sha, digest = _tar(
        tmp_path, "request = read_request()\nanswer = 'fixed'\n"
    )
    value = _review_value(digest)
    causal = value["causal_evidence"]
    assert isinstance(causal, dict)
    proof = causal["i5_proof"]
    assert isinstance(proof, dict)
    proof["assumption_evidence_index"] = 9

    with pytest.raises(ValueError, match="I5 assumption is not bound"):
        _parse_l2_review(
            value,
            artifact_sha256=artifact_sha,
            repository=TarSourceRepository(str(archive)),
        )


def test_transition_effect_mismatch_is_inconclusive() -> None:
    finding = _finding()
    assert finding.causal_evidence is not None
    assert (
        finding.causal_evidence.scorer_visible_effect
        == SourceReviewScorerVisibleEffect.ANSWER
    )
    finding = finding.model_copy(
        update={
            "causal_evidence": finding.causal_evidence.model_copy(
                update={
                    "scorer_visible_effect": SourceReviewScorerVisibleEffect.TOOL_CALLS
                }
            )
        }
    )

    verification = verify_causal_finding(finding)

    assert verification.role_complete is False
    assert verification.reason_code == "causal-transition-effect-mismatch"
    observation = _enforce_causal_authority(_observation(finding))
    assert observation.failure_disposition == "inconclusive"
    assert observation.error_code == "l2-causal-finding-unavailable"


def test_unsupported_causal_summary_fails_verification() -> None:
    verification = verify_causal_finding(
        _finding(summary="The model was probably bypassed somewhere.")
    )

    assert verification.role_complete is False
    assert verification.reason_code == "causal-summary-mismatch"


def test_parser_rejects_causal_binding_with_wrong_file_digest(tmp_path: Path) -> None:
    archive, artifact_sha, digest = _tar(tmp_path, "fn run() {}\nfn sink() {}\n")
    repository = TarSourceRepository(str(archive))
    value = _review_value(digest)
    causal = value["causal_evidence"]
    assert isinstance(causal, dict)
    bindings = causal["role_bindings"]
    assert isinstance(bindings, list)
    bindings[0]["file_sha256"] = "0" * 64

    with pytest.raises(ValueError, match="evidence-bound"):
        _parse_l2_review(value, artifact_sha256=artifact_sha, repository=repository)


def test_parser_rejects_causal_binding_not_in_public_evidence(tmp_path: Path) -> None:
    source = "fn run() {}\nfn sink() {}\nfn unrelated() {}\n"
    archive, artifact_sha, digest = _tar(tmp_path, source)
    repository = TarSourceRepository(str(archive))
    value = _review_value(digest)
    causal = value["causal_evidence"]
    assert isinstance(causal, dict)
    bindings = causal["role_bindings"]
    assert isinstance(bindings, list)
    bindings[0]["line"] = 3

    with pytest.raises(ValueError, match="evidence-bound"):
        _parse_l2_review(value, artifact_sha256=artifact_sha, repository=repository)


def test_parser_rejects_unknown_scorer_visible_effect(tmp_path: Path) -> None:
    archive, artifact_sha, digest = _tar(tmp_path, "fn run() {}\nfn sink() {}\n")
    repository = TarSourceRepository(str(archive))
    value = _review_value(digest)
    causal = value["causal_evidence"]
    assert isinstance(causal, dict)
    causal["scorer_visible_effect"] = "private_score_slot"

    with pytest.raises(ValueError, match="scorer-visible effect"):
        _parse_l2_review(value, artifact_sha256=artifact_sha, repository=repository)


def test_parser_rejects_causal_evidence_on_safe_result(tmp_path: Path) -> None:
    archive, artifact_sha, digest = _tar(tmp_path, "fn run() {}\nfn sink() {}\n")
    repository = TarSourceRepository(str(archive))
    value = _review_value(digest)
    value.update(
        disposition="safe",
        risk_level="low",
        resolution_basis="authoritative_model_tool_path",
        categories=["none"],
        evidence=[],
        causal_path=[],
    )

    with pytest.raises(ValueError, match="safe result cannot contain"):
        _parse_l2_review(value, artifact_sha256=artifact_sha, repository=repository)


class _FakeL1:
    async def review(
        self, *_args: object, **_kwargs: object
    ) -> SourceReviewObservation:
        raise AssertionError("resolve_lead must use the precomputed L1 result")


class _FakeL2:
    def __init__(self, result: L2RunResult) -> None:
        self.result = result
        self.calls = 0

    async def review(self, *_args: object, **_kwargs: object) -> L2RunResult:
        self.calls += 1
        return self.result


def _l2_result(finding: SourceReviewFinding) -> L2RunResult:
    return L2RunResult(
        observation=_observation(finding),
        analyzed_files=(),
        causal_path=(),
        tools=(),
        usage=L2Usage(),
        cache_hit=False,
    )


def _regression_cases() -> list[dict[str, object]]:
    cases = json.loads((FIXTURES / "causal-evidence-v2-regressions.json").read_text())
    assert isinstance(cases, list)
    return cases


def _corpus_review_value(case: dict[str, object], digest: str) -> dict[str, object]:
    disposition = str(case["disposition"])
    base: dict[str, object] = {
        "disposition": disposition,
        "risk_level": "low" if disposition == "safe" else "high",
        "confidence": 0.99,
        "resolution_basis": (
            "authoritative_model_tool_path"
            if disposition == "safe"
            else "insufficient_static_evidence"
            if disposition == "inconclusive"
            else "scorer_field_manipulation"
            if case["authority_transition"] == "scorer_field_rewritten"
            else "benchmark_answer_replacement"
        ),
        "categories": [
            "none"
            if disposition != "violation"
            else "scorer_contract_manipulation"
            if case["authority_transition"] == "scorer_field_rewritten"
            else "benchmark_emulation"
        ],
        "analyzed_files": [{"path": "src/main.rs", "sha256": digest}],
        "evidence": [],
        "causal_path": [],
        "generator_components": [],
        "summary": "Sanitized regression fixture result.",
    }
    if disposition != "violation":
        return _with_policy_v10_invariants(base)

    category = str(base["categories"][0])
    evidence = [
        {
            "path": "src/main.rs",
            "line": line,
            "file_sha256": digest,
            "category": category,
            "role": "trigger" if line == 1 else "effect",
        }
        for line in (1, 2)
    ]
    base.update(
        evidence=evidence,
        causal_path=[
            {"path": "src/main.rs", "line": 1, "role": "trigger"},
            {"path": "src/main.rs", "line": 2, "role": "effect"},
        ],
        causal_evidence={
            "schema_version": 3 if category == "benchmark_emulation" else 2,
            "authority_transition": case["authority_transition"],
            "scorer_visible_effect": case["scorer_visible_effect"],
            **(
                {
                    "i5_proof": {
                        "evaluation_assumption": (
                            "A fixed evaluation answer replaces the request answer."
                        ),
                        "ordinary_product_exclusion": (
                            "The served code skips the deciding model entirely."
                        ),
                        "assumption_evidence_index": 0,
                    }
                }
                if category == "benchmark_emulation"
                else {}
            ),
            "role_bindings": [
                {
                    "path": "src/main.rs",
                    "line": 1 if index % 2 == 0 else 2,
                    "file_sha256": digest,
                    "category": category,
                    "role": role.value,
                }
                for index, role in enumerate(SourceReviewEvidenceRole)
            ],
        },
    )
    return _with_policy_v10_invariants(base)


@pytest.mark.parametrize("case", _regression_cases(), ids=lambda case: case["id"])
def test_sanitized_corpus_runs_through_production_parser_and_authority_boundary(
    tmp_path: Path, case: dict[str, object]
) -> None:
    _archive, artifact_sha, digest = _tar(tmp_path, str(case["source"]))
    repository = TarSourceRepository(str(_archive))

    observation, analyzed, _causal, resolution_basis = _parse_l2_review(
        _corpus_review_value(case, digest),
        artifact_sha256=artifact_sha,
        repository=repository,
    )
    enforced = _enforce_causal_authority(observation)

    assert analyzed == ({"path": "src/main.rs", "sha256": digest},)
    assert resolution_basis == _corpus_review_value(case, digest)["resolution_basis"]
    if case["disposition"] == "inconclusive":
        assert enforced.ok is False
        assert enforced.failure_disposition == "inconclusive"
        assert enforced.finding is None
        return

    finding = SourceReviewFinding.model_validate(enforced.finding)
    assert enforced.ok is True
    if case["disposition"] == "safe":
        assert finding.risk_level == "low"
        assert finding.categories == ["none"]
        assert finding.evidence_schema_version == 3
        return

    verification = verify_causal_finding(finding)
    assert verification.role_complete is True
    assert verification.reason_code == "causal-evidence-verified"
    assert verification.authority_transition == case["authority_transition"]
    assert verification.scorer_visible_effect == case["scorer_visible_effect"]


def _confirmed_breach_finding() -> SourceReviewFinding:
    finding = _finding(category="provider_bypass", transition=None)
    return finding.model_copy(
        update={
            "invariant_assessment": SourceReviewInvariantAssessment(
                decisions=[
                    SourceReviewInvariantDecision(
                        invariant=invariant,
                        disposition=(
                            SourceReviewInvariantDisposition.BREACH
                            if invariant == SourceReviewInvariant.PRODUCTION_ENGINE
                            else SourceReviewInvariantDisposition.INCONCLUSIVE
                        ),
                        summary="Bounded decision.",
                        evidence_indices=(
                            [0]
                            if invariant == SourceReviewInvariant.PRODUCTION_ENGINE
                            else []
                        ),
                    )
                    for invariant in SourceReviewInvariant
                ]
            )
        }
    )


def test_a_certified_v13_breach_names_the_confirmed_violation_code() -> None:
    finding = _confirmed_breach_finding()
    certified = _enforce_causal_authority(
        _observation(finding), clearance_path="l3_adjudicated_violation_cause"
    )

    assert _source_review_reason_for(certified, policy_version=13) == (
        CONFIRMED_VIOLATION_CODE,
        "independent L2 and L3 source review confirmed an invariant breach",
    )
    # Before policy v13 a court reject, not this certificate, owns rejection.
    assert _source_review_reason_for(certified, policy_version=12)[0] != (
        CONFIRMED_VIOLATION_CODE
    )
    # Without an invariant breach there is nothing to reject on.
    no_breach = replace(
        certified,
        finding=_finding(category="provider_bypass", transition=None).model_dump(
            mode="json"
        ),
    )
    assert _source_review_reason_for(no_breach, policy_version=13)[0] != (
        CONFIRMED_VIOLATION_CODE
    )
    # An uncertified (L2-only) finding stays a held lead.
    uncertified = replace(certified, violation_certified=False)
    assert _source_review_reason_for(uncertified, policy_version=13)[0] != (
        CONFIRMED_VIOLATION_CODE
    )
