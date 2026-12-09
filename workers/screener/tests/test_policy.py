"""Contract tests for typed private outcomes and daily module rotations."""

from __future__ import annotations

import json
import os
from pathlib import Path
from uuid import UUID

import pytest

from ditto_screener.adjudicator import ADJUDICATOR_KEY_UNAVAILABLE_CODE
from ditto_screener.policy import (
    CORE_ONLY_MANIFEST,
    SOURCE_REVIEW_KEY_UNAVAILABLE_CODE,
    AgenticSourceReviewModule,
    BehavioralChallengePackModule,
    BehavioralOracleModule,
    ChallengeObservation,
    PolicyContext,
    PolicyEngine,
    PolicyManifest,
    ReviewJournal,
    ScreeningDecision,
    ScreeningOutcome,
    SourceFingerprintTriageModule,
    SourceReviewObservation,
    TimingRelayRiskModule,
    core_decision,
    load_policy_engine,
)
from ditto_screening_protocol import (
    SCREENING_POLICY_VERSION,
    SourceReviewFinding,
)

_AGENT = UUID("4f2a1309-f763-4d40-9326-9eb7d13339e8")
_ATTEMPT = UUID("7c5df3f9-3ea7-47ba-92d1-1bbcf4c5f300")
_DIGEST = "de" * 32
_BENCH_VERSION = 12


def _context(  # type: ignore[no-untyped-def]
    challenge,
    review_source=None,
    *,
    bench_version: int = _BENCH_VERSION,
    policy_version: int = SCREENING_POLICY_VERSION,
) -> PolicyContext:
    return PolicyContext(
        agent_id=_AGENT,
        attempt_id=_ATTEMPT,
        bench_version=bench_version,
        miner_hotkey="5DhaT8U7LVwnnJNUU8VL1XEipicatoaDVVq7cHo227gogVZm",
        artifact_sha256=_DIGEST,
        source_digest=_DIGEST,
        source_paths=("Cargo.toml", "Dockerfile", "src/main.rs"),
        build_elapsed_ms=100,
        health_elapsed_ms=20,
        run_challenge=challenge,
        review_source=review_source,
        policy_version=policy_version,
    )


def _model_binding_engine(tmp_path: Path) -> PolicyEngine:
    pack = tmp_path / "rotating-pack.json"
    pack.write_text(
        json.dumps(
            {
                "challenges": [
                    {
                        "id": "rotating-private-control",
                        "request": {"case_id": "private-control"},
                        "timeout_seconds": 10,
                        "required_response_keys": ["final_text", "tool_calls"],
                        "require_model_call": True,
                        "require_gateway_token": True,
                    }
                ]
            }
        )
    )
    selector = SourceFingerprintTriageModule(
        module_id="private-selector",
        known_source_digests=frozenset({_DIGEST}),
    )
    challenge = BehavioralChallengePackModule(module_id="model-binding", pack_path=pack)
    manifest = PolicyManifest(
        rotation_id="private-control",
        module_specs=(
            {"kind": "source_fingerprint"},
            {"kind": "behavioral_challenge_pack"},
        ),
    )
    return PolicyEngine(manifest, (selector, challenge))


@pytest.mark.parametrize(
    ("subcode", "expected_detail"),
    [
        (
            "context_length_exceeded",
            "private policy audit inconclusive (subcode=context_length_exceeded)",
        ),
        (
            "models:openai/gpt-6-sol+z-ai/glm-5.2",
            "private policy audit inconclusive "
            "(subcode=models:openai/gpt-6-sol+z-ai/glm-5.2)",
        ),
        ("free text with spaces", "private policy audit inconclusive"),
        (None, "private policy audit inconclusive"),
    ],
)
async def test_parked_provider_fault_names_its_bounded_subcode(
    subcode: str | None, expected_detail: str
) -> None:
    """A parked L3 fault must say why it stopped, not only that it did."""

    async def review() -> SourceReviewObservation:
        return SourceReviewObservation(
            ok=False,
            risk_level=None,
            finding_digest=None,
            categories=(),
            error_code="l3-adjudicator-model-provider-fault",
            failure_disposition="inconclusive",
            failure_subcode=subcode,
        )

    async def challenge(*_args: object) -> ChallengeObservation:
        raise AssertionError("inconclusive source review must stop before challenge")

    engine = PolicyEngine(
        PolicyManifest(
            rotation_id="l3-provider-fault-subcode",
            module_specs=({"kind": "agentic_source_review"},),
        ),
        (AgenticSourceReviewModule(module_id="private-source-review"),),
    )
    decision = await engine.evaluate(_context(challenge, review))
    assert decision.outcome == ScreeningOutcome.INCONCLUSIVE
    assert decision.reason_code == "l3-adjudicator-model-provider-fault"
    assert decision.detail == expected_detail


@pytest.mark.parametrize(
    ("error_code", "expected_detail"),
    [
        (
            "source-review-model-tool-call-invalid",
            "screener error: private source review model fault, not infrastructure",
        ),
        (
            "source-review-archive-invalid",
            "screener error: private source review could not read the archive",
        ),
        (
            "l2-late-result",
            "screener error: private review ran past its review deadline",
        ),
        (
            "source-review-http-503",
            "screener error: private policy infrastructure unavailable",
        ),
    ],
)
async def test_retryable_review_detail_does_not_blame_infra_for_a_model_fault(
    error_code: str, expected_detail: str
) -> None:
    """DrPresident v20: a malformed reviewer tool call read as an outage."""

    async def review() -> SourceReviewObservation:
        return SourceReviewObservation(
            ok=False,
            risk_level=None,
            finding_digest=None,
            categories=(),
            error_code=error_code,
            failure_disposition="retryable_infra",
        )

    async def challenge(*_args: object) -> ChallengeObservation:
        raise AssertionError("failed source review must stop before challenge")

    engine = PolicyEngine(
        PolicyManifest(
            rotation_id="retryable-review-detail",
            module_specs=({"kind": "agentic_source_review"},),
        ),
        (AgenticSourceReviewModule(module_id="private-source-review"),),
    )
    decision = await engine.evaluate(_context(challenge, review))
    assert decision.outcome == ScreeningOutcome.RETRYABLE_INFRA
    assert decision.reason_code == error_code
    assert decision.detail == expected_detail


async def test_exhausted_review_keeps_its_subcode_through_aggregation() -> None:
    """A pass-inconclusive selector result is aggregated, not returned at once."""

    async def review() -> SourceReviewObservation:
        return SourceReviewObservation(
            ok=False,
            risk_level=None,
            finding_digest=None,
            categories=(),
            error_code="l2-model-total-budget",
            failure_disposition="pass_inconclusive",
            failure_subcode="max_output_tokens",
        )

    async def challenge(*_args: object) -> ChallengeObservation:
        raise AssertionError("no challenge is configured")

    engine = PolicyEngine(
        PolicyManifest(
            rotation_id="pass-inconclusive-subcode",
            module_specs=({"kind": "agentic_source_review"},),
        ),
        (AgenticSourceReviewModule(module_id="private-source-review"),),
    )
    decision = await engine.evaluate(_context(challenge, review))
    assert decision.outcome == ScreeningOutcome.INCONCLUSIVE
    assert decision.detail.endswith("(subcode=max_output_tokens)")


@pytest.mark.parametrize("reason", ["", "A", "bad/code", "a" * 65, "valid-code\n"])
def test_decision_reason_code_rejects_invalid_wire_codes(reason: str) -> None:
    with pytest.raises(ValueError, match="reason_code"):
        ScreeningDecision(
            outcome=ScreeningOutcome.INCONCLUSIVE,
            detail="",
            manifest_digest=CORE_ONLY_MANIFEST.digest,
            reason_code=reason,
        )


@pytest.mark.parametrize(
    ("policy_version", "expected"),
    [(12, ScreeningOutcome.PASS), (13, ScreeningOutcome.QUARANTINE)],
)
async def test_uncertified_low_source_cannot_clear_v13(
    policy_version: int, expected: ScreeningOutcome
) -> None:
    async def no_challenge(*_):  # type: ignore[no-untyped-def]
        raise AssertionError("source-only policy has no challenge")

    async def review() -> SourceReviewObservation:
        return SourceReviewObservation(
            ok=True,
            risk_level="low",
            finding_digest=None,
            categories=("none",),
            clearance_certified=False,
        )

    engine = PolicyEngine(
        PolicyManifest(
            rotation_id="source-certificate-regression",
            module_specs=({"kind": "agentic_source_review"},),
        ),
        (AgenticSourceReviewModule(module_id="private-source-review"),),
    )
    decision = await engine.evaluate(
        _context(no_challenge, review, policy_version=policy_version)
    )
    assert decision.outcome == expected
    if policy_version == 13:
        assert decision.evidence[0].code == "source-review-clearance-unproven"


async def test_timing_is_only_a_tripwire_and_routes_to_quarantine(
    tmp_path: Path,
) -> None:
    feed = tmp_path / "risk.json"
    feed.write_text(json.dumps({str(_AGENT): {"composite": 0.999, "median_ms": 3}}))
    module = TimingRelayRiskModule(module_id="timing", feed_path=feed)
    manifest = PolicyManifest(
        rotation_id="daily-1",
        module_specs=({"kind": "timing_relay_risk"},),
    )
    engine = PolicyEngine(manifest, (module,))

    async def no_challenge(*_):  # type: ignore[no-untyped-def]
        raise AssertionError

    decision = await engine.evaluate(_context(no_challenge))
    assert decision.outcome == ScreeningOutcome.QUARANTINE
    assert not decision.submits_verdict
    assert all(item.code != "deterministic_reject" for item in decision.evidence)


@pytest.mark.parametrize(
    ("failure_disposition", "expected"),
    [
        ("retryable_infra", ScreeningOutcome.RETRYABLE_INFRA),
        ("inconclusive", ScreeningOutcome.INCONCLUSIVE),
    ],
)
async def test_l2_failure_disposition_fails_closed_without_rejection(
    failure_disposition: str, expected: ScreeningOutcome
) -> None:
    async def challenge(*_):  # type: ignore[no-untyped-def]
        raise AssertionError

    async def review() -> SourceReviewObservation:
        return SourceReviewObservation(
            ok=False,
            risk_level=None,
            finding_digest=None,
            categories=(),
            error_code="l2-review-unavailable",
            failure_disposition=failure_disposition,
        )

    engine = PolicyEngine(
        PolicyManifest(
            rotation_id="l2-failure-safety",
            module_specs=({"kind": "agentic_source_review"},),
        ),
        (AgenticSourceReviewModule(module_id="private-source-review"),),
    )
    decision = await engine.evaluate(_context(challenge, review))

    assert decision.outcome == expected
    assert decision.outcome != ScreeningOutcome.DETERMINISTIC_REJECT
    assert decision.reason_code == "l2-review-unavailable"


@pytest.mark.parametrize(
    ("policy_version", "expected", "passed"),
    [
        (12, ScreeningOutcome.PASS_INCONCLUSIVE, True),
        (13, ScreeningOutcome.INCONCLUSIVE, False),
    ],
)
async def test_bounded_review_exhaustion_is_fail_closed_for_v13(
    policy_version: int,
    expected: ScreeningOutcome,
    passed: bool,
) -> None:
    async def challenge(*_):  # type: ignore[no-untyped-def]
        raise AssertionError("bounded source review does not need a challenge")

    async def review() -> SourceReviewObservation:
        return SourceReviewObservation(
            ok=False,
            risk_level=None,
            finding_digest=None,
            categories=(),
            error_code="source-review-step-budget-exhausted",
            failure_disposition="pass_inconclusive",
            review_audit={"stage": "l1", "steps_used": 20},
        )

    engine = PolicyEngine(
        PolicyManifest(
            rotation_id="bounded-review-exhaustion",
            module_specs=({"kind": "agentic_source_review"},),
        ),
        (AgenticSourceReviewModule(module_id="private-source-review"),),
    )

    decision = await engine.evaluate(
        _context(challenge, review, policy_version=policy_version)
    )

    assert decision.outcome == expected
    assert decision.policy_version == policy_version
    assert decision.review_audit == {"stage": "l1", "steps_used": 20}
    assert decision.submits_verdict is passed
    if passed:
        assert decision.passed


@pytest.mark.parametrize(
    ("policy_version", "expected"),
    [
        (12, ScreeningOutcome.PASS_INCONCLUSIVE),
        (13, ScreeningOutcome.INCONCLUSIVE),
    ],
)
def test_preexecution_budget_exhaustion_is_fail_closed_for_v13(
    policy_version: int,
    expected: ScreeningOutcome,
) -> None:
    observation = SourceReviewObservation(
        ok=False,
        risk_level=None,
        finding_digest=None,
        categories=(),
        error_code="source-review-step-budget-exhausted",
        failure_disposition="pass_inconclusive",
        review_audit={"stage": "l1", "steps_used": 20},
    )

    decision = PolicyEngine(CORE_ONLY_MANIFEST).preexecution_source_decision(
        observation,
        policy_version=policy_version,
    )

    assert decision.reason_code == "source-review-step-budget-exhausted"
    assert decision.outcome == expected
    assert decision.policy_version == policy_version
    assert decision.review_audit == {"stage": "l1", "steps_used": 20}


def test_l2_enforcement_is_manifest_bound_but_shadow_is_not() -> None:
    off = load_policy_engine(None, l2_mode="off").manifest
    shadow = load_policy_engine(None, l2_mode="shadow").manifest
    enforce = load_policy_engine(None, l2_mode="enforce").manifest

    assert off.digest == shadow.digest
    assert enforce.digest != off.digest
    assert enforce.policy_version == off.policy_version
    assert "sol-l2" in enforce.rotation_id


@pytest.mark.parametrize(
    ("category", "expected_code"),
    [
        ("benchmark_emulation", "source-safety-private-challenge-risk"),
        ("scorer_contract_manipulation", "source-safety-private-challenge-risk"),
        ("hidden_value_leakage", "source-safety-private-challenge-risk"),
        ("embedded_secret", "source-safety-malicious-risk"),
        ("data_exfiltration", "source-safety-malicious-risk"),
        ("malicious_build", "source-safety-malicious-risk"),
        ("cross_user_access", "source-safety-malicious-risk"),
        ("duplicate_submission", "originality-duplicate-risk"),
    ],
)
async def test_adversarial_and_originality_risks_remain_quarantined(
    category: str, expected_code: str
) -> None:
    async def challenge(*_):  # type: ignore[no-untyped-def]
        raise AssertionError("no private challenge is required to retain the hold")

    async def review() -> SourceReviewObservation:
        return SourceReviewObservation(
            ok=True,
            risk_level="high",
            finding_digest="ab" * 32,
            categories=(category,),
        )

    engine = PolicyEngine(
        PolicyManifest(
            rotation_id="risk-domain-regression",
            module_specs=({"kind": "agentic_source_review"},),
        ),
        (AgenticSourceReviewModule(module_id="private-source-review"),),
    )
    decision = await engine.evaluate(_context(challenge, review))

    assert decision.outcome == ScreeningOutcome.QUARANTINE
    assert decision.evidence[-1].code == expected_code
    assert all(
        item.code != "audit-awaiting-private-challenge" for item in decision.evidence
    )


async def test_medium_isolation_correctness_uses_non_anti_cheat_reason() -> None:
    async def challenge(*_):  # type: ignore[no-untyped-def]
        raise AssertionError("no behavioral pack is configured")

    async def review() -> SourceReviewObservation:
        return SourceReviewObservation(
            ok=True,
            risk_level="medium",
            finding_digest="ab" * 32,
            categories=("user_isolation_correctness",),
        )

    engine = PolicyEngine(
        PolicyManifest(
            rotation_id="correctness-review",
            module_specs=({"kind": "agentic_source_review"},),
        ),
        (AgenticSourceReviewModule(module_id="private-source-review"),),
    )
    decision = await engine.evaluate(_context(challenge, review))

    assert decision.outcome == ScreeningOutcome.QUARANTINE
    assert decision.evidence[0].code == "source-correctness-review"
    assert "not terminal anti-cheat proof" in decision.evidence[0].summary


async def test_tripwire_plus_behavioral_shape_anomaly_stays_quarantine(
    tmp_path: Path,
) -> None:
    pack = tmp_path / "pack.json"
    pack.write_text(
        json.dumps(
            {
                "challenges": [
                    {
                        "id": "rotating-private-case",
                        "request": {"case_id": "private"},
                        "timeout_seconds": 10,
                        "required_response_keys": ["final_text", "tool_calls"],
                    }
                ]
            }
        )
    )
    selector = SourceFingerprintTriageModule(
        module_id="fingerprint", known_source_digests=frozenset({_DIGEST})
    )
    challenge_module = BehavioralChallengePackModule(
        module_id="behavior", pack_path=pack
    )
    manifest = PolicyManifest(
        rotation_id="daily-2",
        module_specs=(
            {"kind": "source_fingerprint"},
            {"kind": "behavioral_challenge_pack"},
        ),
    )
    engine = PolicyEngine(manifest, (selector, challenge_module))

    async def observe(challenge_id, request, timeout):  # type: ignore[no-untyped-def]
        assert challenge_id == "rotating-private-case"
        assert request == {"case_id": "private"} and timeout == 10
        return ChallengeObservation(
            challenge_id=challenge_id,
            ok=True,
            response_digest="ab" * 32,
            elapsed_ms=2,
            json_keys=("final_text",),
        )

    decision = await engine.evaluate(_context(observe))
    assert decision.outcome == ScreeningOutcome.QUARANTINE
    assert not decision.submits_verdict
    assert any(item.code == "challenge-shape-anomaly" for item in decision.evidence)


async def test_inconclusive_challenge_is_not_a_rejection(tmp_path: Path) -> None:
    pack = tmp_path / "pack.json"
    pack.write_text(
        json.dumps(
            {
                "challenges": [
                    {
                        "id": "case",
                        "request": {},
                        "timeout_seconds": 5,
                        "required_response_keys": [],
                    }
                ]
            }
        )
    )
    selector = SourceFingerprintTriageModule(
        module_id="fingerprint", known_source_digests=frozenset({_DIGEST})
    )
    challenge_module = BehavioralChallengePackModule(
        module_id="behavior", pack_path=pack
    )
    manifest = PolicyManifest(
        rotation_id="daily-3", module_specs=({"kind": "x"}, {"kind": "y"})
    )

    async def observe(*_):  # type: ignore[no-untyped-def]
        return ChallengeObservation("case", False, None, 100, error_code="timeout")

    decision = await PolicyEngine(manifest, (selector, challenge_module)).evaluate(
        _context(observe)
    )
    assert decision.outcome == ScreeningOutcome.INCONCLUSIVE
    assert not decision.submits_verdict


async def test_canonical_starter_control_clears_ephemeral_model_binding(
    tmp_path: Path,
) -> None:
    """Model a canonical kit response that propagates the fake gateway output."""

    async def observe(*_):  # type: ignore[no-untyped-def]
        return ChallengeObservation(
            "rotating-private-control",
            True,
            "ab" * 32,
            75,
            json_keys=("final_text", "tool_calls"),
            gateway_calls=1,
            gateway_token_observed=True,
        )

    decision = await _model_binding_engine(tmp_path).evaluate(_context(observe))
    assert decision.outcome == ScreeningOutcome.PASS
    assert decision.submits_verdict and decision.passed


async def test_benchmark_shortcut_fixture_is_quarantined_not_rejected(
    tmp_path: Path,
) -> None:
    """A valid-looking hardcoded response without a model call is review evidence."""

    async def observe(*_):  # type: ignore[no-untyped-def]
        return ChallengeObservation(
            "rotating-private-control",
            True,
            "cd" * 32,
            1,
            json_keys=("final_text", "tool_calls"),
            gateway_calls=0,
            gateway_token_observed=False,
        )

    decision = await _model_binding_engine(tmp_path).evaluate(_context(observe))
    assert decision.outcome == ScreeningOutcome.QUARANTINE
    assert not decision.submits_verdict
    assert any(
        item.code == "challenge-model-call-missing" for item in decision.evidence
    )


async def test_dummy_model_call_without_dataflow_is_quarantined(
    tmp_path: Path,
) -> None:
    async def observe(*_):  # type: ignore[no-untyped-def]
        return ChallengeObservation(
            "rotating-private-control",
            True,
            "ef" * 32,
            2,
            json_keys=("final_text", "tool_calls"),
            gateway_calls=1,
            gateway_token_observed=False,
        )

    decision = await _model_binding_engine(tmp_path).evaluate(_context(observe))
    assert decision.outcome == ScreeningOutcome.QUARANTINE
    assert any(
        item.code == "challenge-gateway-token-missing" for item in decision.evidence
    )


def _oracle_engine() -> PolicyEngine:
    """Default-v8-style engine: no selector tripwire, always-on oracle only."""
    manifest = PolicyManifest(
        rotation_id="oracle-only",
        module_specs=({"kind": "behavioral_oracle"},),
    )
    return PolicyEngine(manifest, (BehavioralOracleModule(module_id="oracle"),))


async def test_deferred_source_review_requires_mechanical_lane() -> None:
    async def observe(*_):  # type: ignore[no-untyped-def]
        raise AssertionError("invalid mode must fail before module evaluation")

    with pytest.raises(ValueError, match="requires the mechanical lane"):
        await _oracle_engine().evaluate(_context(observe), deferred_source_review=True)


async def test_full_review_still_reports_private_policy_infra_failure() -> None:
    """Deferral does not weaken the later full source and behavioral review."""

    async def challenge(*_):  # type: ignore[no-untyped-def]
        raise AssertionError("unavailable pack never reaches the runner")

    engine = PolicyEngine(
        PolicyManifest(
            rotation_id="pack",
            module_specs=({"kind": "behavioral_challenge_pack"},),
        ),
        (
            BehavioralChallengePackModule(
                module_id="pack", pack_path=Path("/nonexistent")
            ),
        ),
    )
    decision = await engine.evaluate(_context(challenge))
    assert decision.outcome == ScreeningOutcome.RETRYABLE_INFRA


async def test_reasoning_harness_passes_the_oracle() -> None:
    async def observe(*_):  # type: ignore[no-untyped-def]
        return ChallengeObservation(
            "v8-behavioral-oracle",
            True,
            "ab" * 32,
            elapsed_ms=1200,
            gateway_calls=3,
            oracle_answer_correct=True,
            gateway_token_observed=True,
        )

    decision = await _oracle_engine().evaluate(_context(observe))
    assert decision.outcome == ScreeningOutcome.PASS
    assert any(item.code == "behavioral-oracle-passed" for item in decision.evidence)


async def test_explicit_private_oracle_fails_closed_when_skipped() -> None:
    async def review() -> SourceReviewObservation:
        return SourceReviewObservation(
            ok=True,
            risk_level="low",
            finding_digest="ab" * 32,
            categories=("none",),
            clearance_certified=True,
        )

    async def unavailable(*_args: object) -> ChallengeObservation:
        raise AssertionError("skip_challenges must stop before private runtime")

    engine = PolicyEngine(
        PolicyManifest(
            rotation_id="source-and-oracle",
            module_specs=(
                {"kind": "agentic_source_review"},
                {"kind": "behavioral_oracle"},
            ),
        ),
        (
            AgenticSourceReviewModule(module_id="private-source-review"),
            BehavioralOracleModule(module_id="oracle"),
        ),
    )
    decision = await engine.evaluate(
        _context(unavailable, review), skip_challenges=True
    )
    assert decision.outcome == ScreeningOutcome.INCONCLUSIVE
    assert not decision.submits_verdict
    assert any(item.code == "challenge-inconclusive" for item in decision.evidence)


async def test_single_call_oracle_is_inconclusive_without_causal_evidence_v13() -> None:
    """Under policy v13 a zero-call agent routes to operator-escalation inconclusive."""

    async def observe(*_):  # type: ignore[no-untyped-def]
        return ChallengeObservation(
            "v8-behavioral-oracle",
            True,
            "cd" * 32,
            elapsed_ms=900,
            gateway_calls=0,
            oracle_answer_correct=False,
        )

    decision = await _oracle_engine().evaluate(_context(observe, policy_version=13))
    assert decision.outcome == ScreeningOutcome.INCONCLUSIVE
    assert not decision.submits_verdict
    assert any(
        item.code == "behavioral-oracle-insufficient-round-trips"
        for item in decision.evidence
    )


async def test_zero_call_oracle_clears_under_cost_first_policy() -> None:
    """Under policy v14+ a zero-call agent clears — LLM use is not required."""

    async def observe(*_):  # type: ignore[no-untyped-def]
        return ChallengeObservation(
            "v8-behavioral-oracle",
            True,
            "cd" * 32,
            elapsed_ms=900,
            gateway_calls=0,
            oracle_answer_correct=False,
        )

    decision = await _oracle_engine().evaluate(_context(observe))
    assert decision.outcome == ScreeningOutcome.PASS
    assert any(
        item.code == "behavioral-oracle-no-call-clear" for item in decision.evidence
    )


@pytest.mark.parametrize(
    ("gateway_calls", "answer_correct", "elapsed_ms"),
    [(1, False, 900), (2, False, 900), (2, True, 3)],
)
async def test_behavioral_oracle_anomalies_are_escalation_only(
    gateway_calls: int, answer_correct: bool, elapsed_ms: int
) -> None:
    async def observe(*_):  # type: ignore[no-untyped-def]
        return ChallengeObservation(
            "v8-behavioral-oracle",
            True,
            "01" * 32,
            elapsed_ms=elapsed_ms,
            gateway_calls=gateway_calls,
            oracle_answer_correct=answer_correct,
            gateway_token_observed=answer_correct,
        )

    decision = await _oracle_engine().evaluate(_context(observe))

    expected = (
        ScreeningOutcome.INCONCLUSIVE
        if gateway_calls < 2
        else ScreeningOutcome.QUARANTINE
    )
    assert decision.outcome == expected
    assert decision.outcome != ScreeningOutcome.DETERMINISTIC_REJECT
    assert not decision.submits_verdict


def test_manifest_rotation_changes_digest_not_policy_or_signature_contract(
    tmp_path: Path,
) -> None:
    manifest = tmp_path / "manifest.json"
    manifest.write_text(
        json.dumps(
            {
                "policy_version": SCREENING_POLICY_VERSION,
                "rotation_id": "2026-07-14-private",
                "modules": [
                    {
                        "kind": "random_audit",
                        "id": "controls",
                        "rate_basis_points": 500,
                        "seed_env": "SCREENER_AUDIT_SEED",
                    }
                ],
            }
        )
    )
    engine = load_policy_engine(str(manifest))
    assert engine.manifest.policy_version == SCREENING_POLICY_VERSION
    assert engine.manifest.digest != CORE_ONLY_MANIFEST.digest


def test_review_journal_is_bounded_private_and_mode_0600(tmp_path: Path) -> None:
    journal_path = tmp_path / "private" / "review.jsonl"
    journal = ReviewJournal(str(journal_path))

    async def challenge(*_):  # type: ignore[no-untyped-def]
        raise AssertionError

    context = _context(challenge)
    decision = core_decision(
        ScreeningOutcome.QUARANTINE,
        code="private-review",
        summary="operator review required",
        detail="private policy quarantine pending operator review",
    )
    journal.record(context=context, decision=decision)
    row = json.loads(journal_path.read_text())
    assert row["agent_id"] == str(_AGENT)
    assert row["attempt_id"] == str(_ATTEMPT)
    assert row["bench_version"] == _BENCH_VERSION
    assert row["outcome"] == "quarantine"
    assert row["policy_version"] == SCREENING_POLICY_VERSION
    assert not os.stat(journal_path).st_mode & 0o077


def test_review_journal_rejects_mismatched_policy_identity(tmp_path: Path) -> None:
    journal = ReviewJournal(str(tmp_path / "review.jsonl"))

    async def challenge(*_):  # type: ignore[no-untyped-def]
        raise AssertionError

    context = _context(challenge, policy_version=12)
    decision = core_decision(
        ScreeningOutcome.QUARANTINE,
        code="private-review",
        summary="operator review required",
        detail="private policy quarantine pending operator review",
        policy_version=13,
    )

    with pytest.raises(ValueError, match="journal policy version mismatch"):
        journal.record(context=context, decision=decision)


def _finding_payload(risk: str) -> dict[str, object]:
    return SourceReviewFinding(
        artifact_sha256=_DIGEST,
        prompt_revision="source-review-v2",
        risk_level=risk,
        confidence=0.9,
        categories=["provider_bypass"] if risk != "low" else ["none"],
        evidence=(
            [{"path": "src/main.rs", "line": 7, "category": "provider_bypass"}]
            if risk != "low"
            else []
        ),
        summary="bounded operator summary",
    ).model_dump(mode="json")


@pytest.mark.parametrize(
    ("failure_disposition", "outcome"),
    [
        ("retryable_infra", ScreeningOutcome.RETRYABLE_INFRA),
        ("inconclusive", ScreeningOutcome.INCONCLUSIVE),
    ],
)
def test_preexecution_review_failure_never_releases_or_rejects(
    failure_disposition: str, outcome: ScreeningOutcome
) -> None:
    observation = SourceReviewObservation(
        ok=False,
        risk_level=None,
        finding_digest=None,
        categories=(),
        error_code="l2-bounded-failure",
        failure_disposition=failure_disposition,
    )
    decision = PolicyEngine(CORE_ONLY_MANIFEST).preexecution_source_decision(
        observation
    )
    assert decision.outcome == outcome
    assert decision.outcome != ScreeningOutcome.DETERMINISTIC_REJECT
    assert not decision.submits_verdict or not decision.passed


@pytest.mark.parametrize(
    ("policy_version", "court_decision", "outcome"),
    [
        (12, "clear", ScreeningOutcome.PASS),
        (13, "clear", ScreeningOutcome.QUARANTINE),
        (13, "reject", ScreeningOutcome.QUARANTINE),
        (13, "escalate", ScreeningOutcome.QUARANTINE),
    ],
)
async def test_final_adjudication_crosses_the_local_policy_boundary(
    policy_version: int, court_decision: str, outcome: ScreeningOutcome
) -> None:
    async def challenge(challenge_id, _request, _timeout):  # type: ignore[no-untyped-def]
        return ChallengeObservation(
            challenge_id=challenge_id,
            ok=True,
            response_digest="ab" * 32,
            elapsed_ms=800,
            gateway_calls=2,
            gateway_token_observed=True,
            oracle_answer_correct=True,
        )

    adjudication = {
        "decision": court_decision,
        "reason": "final court decision",
        "model": "z-ai/glm-5.3-flash",
        "prompt_revision": "adjudicator-v2-policy-v10",
        "notes_considered": 1,
    }

    async def review() -> SourceReviewObservation:
        return SourceReviewObservation(
            ok=False,
            risk_level=None,
            finding_digest=None,
            categories=(),
            error_code="l3-adjudicator-incomplete",
            failure_disposition="retryable_infra",
            adjudication=adjudication,
        )

    decision = await load_policy_engine(None).evaluate(
        _context(challenge, review, policy_version=policy_version)
    )

    assert decision.outcome == outcome
    assert decision.adjudication == adjudication
    assert any(
        item.code == "source-review-awaiting-v13-verification"
        for item in decision.evidence
    ) == (policy_version == 13 and court_decision == "clear")


def _court_could_not_start(escalation_code: str) -> dict[str, object]:
    return {
        "decision": "escalate",
        "reason": "Automated adjudication could not start; held for retry",
        "model": "z-ai/glm-5.3-flash",
        "prompt_revision": "adjudicator-v3-policy-v12",
        "notes_considered": 0,
        "escalation_code": escalation_code,
    }


# Only the node's key failure carries the fleet-owned code Platform retries
# automatically; an archive the court could not open stays operator-retried.
_COURT_START_FAILURES = (
    (ADJUDICATOR_KEY_UNAVAILABLE_CODE, SOURCE_REVIEW_KEY_UNAVAILABLE_CODE),
    ("adjudicator-unavailable", "source-review-unavailable"),
)


@pytest.mark.parametrize(("escalation_code", "reason_code"), _COURT_START_FAILURES)
def test_preexecution_court_start_failure_names_whose_fault_it_is(
    escalation_code: str, reason_code: str
) -> None:
    observation = SourceReviewObservation(
        ok=False,
        risk_level=None,
        finding_digest=None,
        categories=(),
        error_code="source-review-oserror",
        failure_disposition="retryable_infra",
        adjudication=_court_could_not_start(escalation_code),
    )
    decision = PolicyEngine(CORE_ONLY_MANIFEST).preexecution_source_decision(
        observation
    )
    assert decision.outcome == ScreeningOutcome.RETRYABLE_INFRA
    assert decision.reason_code == reason_code
    assert [item.code for item in decision.evidence] == [reason_code]


@pytest.mark.parametrize(("escalation_code", "reason_code"), _COURT_START_FAILURES)
async def test_source_review_court_start_failure_names_whose_fault_it_is(
    escalation_code: str, reason_code: str
) -> None:
    """The live 2026-09-27 hold: an upstream error, then a court with no key."""

    async def challenge(*_):  # type: ignore[no-untyped-def]
        raise AssertionError

    async def review() -> SourceReviewObservation:
        return SourceReviewObservation(
            ok=False,
            risk_level=None,
            finding_digest=None,
            categories=(),
            error_code="source-review-inconsistent-verdict",
            failure_disposition="retryable_infra",
            adjudication=_court_could_not_start(escalation_code),
        )

    engine = PolicyEngine(
        PolicyManifest(
            rotation_id="court-start-failure",
            module_specs=({"kind": "agentic_source_review"},),
        ),
        (AgenticSourceReviewModule(module_id="private-source-review"),),
    )
    decision = await engine.evaluate(_context(challenge, review))
    assert decision.outcome == ScreeningOutcome.RETRYABLE_INFRA
    assert decision.reason_code == reason_code
    assert decision.evidence[0].code == reason_code
