"""Pure age, breach, and classification math for the ATH-hold queue SLO.

These need no database. The Postgres-backed tests in
``test_ath_review_queue_slo.py`` prove the statement feeds these functions
the right rows.
"""

from __future__ import annotations

from uuid import uuid4

import pytest

from ditto.api_models.ath_review_queue_slo import (
    AthReviewQueueClass,
)
from ditto.db.queries.ath_review_queue_slo import (
    AthHoldReason,
    AthHoldRow,
    QueueAgeThresholds,
    ath_queue_class,
    build_ath_hold_row,
    classify_ath_hold_reason,
    percentile_cont,
    summarize_ath_queue,
)


def _row(
    *,
    age_seconds: float,
    review_kind: str | None = "copy",
    trigger: str | None = None,
    agent_status: str = "ath_pending_review",
    attempt_status_since_hold: str | None = None,
) -> AthHoldRow:
    return build_ath_hold_row(
        review_id=uuid4(),
        agent_id=uuid4(),
        agent_status=agent_status,
        review_kind=review_kind,
        trigger=trigger,
        age_seconds=age_seconds,
        attempt_status_since_hold=attempt_status_since_hold,
    )


class TestPercentileCont:
    def test_rejects_out_of_range_fraction(self) -> None:
        with pytest.raises(ValueError):
            percentile_cont([1.0], 1.5)


class TestQueueClass:
    def test_integrity_double_check_is_its_own_clock(self) -> None:
        assert (
            ath_queue_class("deferred_source_review", "integrity_double_check")
            == "integrity_double_check"
        )
        assert (
            ath_queue_class("deferred_source_review", "top_five")
            == "deferred_source_review"
        )

    @pytest.mark.parametrize("kind", ["benchmark_overfit", "anomalous_score"])
    def test_known_kinds_pass_through(self, kind: str) -> None:
        assert ath_queue_class(kind, None) == kind


class TestReason:
    @pytest.mark.parametrize(
        "queue_class", ["deferred_source_review", "integrity_double_check"]
    )
    @pytest.mark.parametrize(
        ("attempt", "reason"),
        [
            (None, "capacity_wait"),
            ("running", "active_work"),
            ("failed", "infrastructure_backoff"),
            ("expired", "infrastructure_backoff"),
            ("passed", "escalation"),
            ("rejected", "escalation"),
            ("quarantined", "escalation"),
        ],
    )
    def test_deep_pass_classes_follow_the_attempt_since_hold(
        self,
        queue_class: AthReviewQueueClass,
        attempt: str | None,
        reason: AthHoldReason,
    ) -> None:
        assert classify_ath_hold_reason(queue_class, attempt) == reason

    def test_stranded_agent_is_a_ghost_not_a_reason(self) -> None:
        row = _row(age_seconds=10.0, agent_status="scored")
        assert row.reason is None
        assert not row.actionable
        assert not row.stranded_terminal


class TestSummarize:
    def test_p95_breach_compares_the_interpolated_p95(self) -> None:
        rows = [_row(age_seconds=age) for age in (10.0, 20.0, 30.0, 40.0)]
        breached = summarize_ath_queue(
            rows,
            queue_class=None,
            throughput_completed_count=0,
            throughput_window_hours=24,
            thresholds=QueueAgeThresholds(p95_age_seconds=38),
        )
        healthy = summarize_ath_queue(
            rows,
            queue_class=None,
            throughput_completed_count=0,
            throughput_window_hours=24,
            thresholds=QueueAgeThresholds(p95_age_seconds=39),
        )
        assert breached.p95_age_seconds == pytest.approx(38.5)
        assert breached.p95_exceeds_threshold is True
        assert healthy.p95_exceeds_threshold is False

    def test_rejects_non_positive_window(self) -> None:
        with pytest.raises(ValueError):
            summarize_ath_queue(
                [],
                queue_class=None,
                throughput_completed_count=0,
                throughput_window_hours=0,
            )
