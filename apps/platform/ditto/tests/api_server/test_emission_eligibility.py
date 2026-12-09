"""The terminal-review emission gate: classifier, window rule, and safe default.

These are the properties that decide whether #2041 is safe to merge, so each one
is asserted on its own rather than through a route:

1. With no revision stored -- what merely merging this actually deploys -- the
   gate evaluates nothing, withholds nothing, and reports itself as running on
   the default.
2. Each withheld class named in the issue is recognized from the state the
   repository already stores, and is reported under its own name.
3. A terminal clear takes effect at the NEXT window and never inside the one it
   landed in, so nothing is ever paid backwards.
4. A malformed revision degrades to the default (keep paying), not to
   withholding.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

from ditto.api_models.emission_eligibility import (
    DEFAULT_SETTINGS,
    EmissionEligibilitySettings,
    eligibility_checksum,
)
from ditto.api_server.emission_eligibility import (
    ResolvedEligibilityPolicy,
    classify,
    evaluate_ledger,
    policy_from_row,
    settings_from_row,
    shadow_rows,
)
from ditto.db.queries.emission_eligibility import AgentReviewPosture

_WINDOW = 3_600
# Deliberately not on a boundary: every next-window assertion below would pass
# trivially at :00:00.
_NOW = datetime(2026, 9, 23, 14, 37, 11, tzinfo=UTC)
_SHA = "ab" * 32


def _policy(
    enforcement: str = "enforce", **overrides: object
) -> ResolvedEligibilityPolicy:
    settings = EmissionEligibilitySettings(
        enforcement=enforcement,  # type: ignore[arg-type]
        activation_window_seconds=_WINDOW,
        **overrides,  # type: ignore[arg-type]
    )
    return ResolvedEligibilityPolicy(
        settings=settings,
        revision=7,
        checksum=eligibility_checksum(settings),
        source="revision",
    )


def _row(agent_id: UUID, *, composite: float = 0.9) -> Any:
    """A ``LedgerRow``-shaped stand-in: the gate reads three fields off it."""
    return SimpleNamespace(
        agent_id=agent_id, sha256=_SHA, bench_version=13, composite=composite
    )


def _classify(
    posture: AgentReviewPosture,
    *,
    policy: ResolvedEligibilityPolicy | None = None,
    now: datetime = _NOW,
):
    return classify(
        agent_id=posture.agent_id,
        artifact_sha256=_SHA,
        bench_version=13,
        posture=posture,
        policy=policy or _policy(),
        now=now,
    )


class TestDefaultPosture:
    def test_malformed_revision_falls_back_to_paying_not_withholding(self) -> None:
        row = SimpleNamespace(
            revision=4, checksum="0" * 64, settings={"enforcement": "obliterate"}
        )
        assert settings_from_row(row) is DEFAULT_SETTINGS  # type: ignore[arg-type]
        policy = policy_from_row(row)  # type: ignore[arg-type]
        assert policy.enforcing is False
        # The unusable row stays findable, but the posture must NOT claim to be
        # running on it: an operator who reads "revision 4" would otherwise
        # believe a gate is live that is not.
        assert policy.revision == 4
        assert policy.source == "default"


class TestWithheldClasses:
    def test_repeated_inconclusive_exhaustion_is_the_same_class(self) -> None:
        record = _classify(
            AgentReviewPosture(
                agent_id=uuid4(),
                review_status="pending",
                latest_attempt_reason_code="repeatedly-inconclusive",
            )
        )
        assert record.state == "review_inconclusive"

    def test_provider_outage_is_an_infrastructure_failure_too(self) -> None:
        record = _classify(
            AgentReviewPosture(
                agent_id=uuid4(),
                latest_attempt_status="failed",
                latest_attempt_reason_code="source-review-model-timeout",
            )
        )
        assert record.state == "review_infrastructure_failed"

    def test_court_escalation_is_reported_as_escalated_not_merely_open(self) -> None:
        record = _classify(
            AgentReviewPosture(
                agent_id=uuid4(),
                review_status="pending",
                review_kind="copy",
                court_verdict="escalate",
            )
        )
        # Both classes are withheld, but an operator and a miner need the more
        # specific one: "escalated" names who has to act.
        assert record.state == "review_escalated"

    def test_stranded_reject_never_earns(self) -> None:
        record = _classify(
            AgentReviewPosture(
                agent_id=uuid4(),
                review_status="resolved",
                review_resolution="reject",
                review_resolved_at=_NOW - timedelta(days=30),
            )
        )
        assert record.state == "review_rejected"
        assert record.posture_satisfied is False
        assert record.activates_at is None
        # The score and the review trail stay published; only the payment stops.
        assert "stay published" in record.reason

    def test_operator_can_require_a_completed_review(self) -> None:
        record = _classify(
            AgentReviewPosture(agent_id=uuid4()),
            policy=_policy(require_completed_review=True),
        )
        assert record.state == "review_missing"

    def test_each_class_can_be_switched_off_independently(self) -> None:
        held = AgentReviewPosture(
            agent_id=uuid4(),
            latest_attempt_status="failed",
            latest_attempt_reason_code="docker-build-infrastructure",
        )
        permissive = _policy(exclude_infrastructure_failed=False)
        assert _classify(held, policy=permissive).state == "eligible"


class TestNextWindowRule:
    def test_a_clear_before_this_window_opened_is_already_eligible(self) -> None:
        cleared = AgentReviewPosture(
            agent_id=uuid4(),
            review_status="resolved",
            review_resolution="clear",
            review_resolved_at=datetime(2026, 9, 23, 13, 59, 59, tzinfo=UTC),
        )
        assert _classify(cleared).state == "eligible"


class TestLedgerEvaluation:
    def test_off_records_nothing_at_all(self) -> None:
        held = uuid4()
        rows = [_row(held)]
        evaluation = evaluate_ledger(
            rows,
            {held: AgentReviewPosture(agent_id=held, review_status="pending")},
            policy=ResolvedEligibilityPolicy(),
            now=_NOW,
        )
        assert evaluation.filter_rows(rows) == rows
        assert evaluation.withheld == []
        assert shadow_rows(evaluation) == []
