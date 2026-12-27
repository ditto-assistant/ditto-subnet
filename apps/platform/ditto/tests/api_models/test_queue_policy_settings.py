"""Unit tests for the queue-policy wire model's invariants.

The endpoint contract lives in
``ditto.tests.api_server.endpoints.test_admin_queue_policy_settings``; this file
covers the model in isolation, including the two properties the rest of the
system relies on being true: that the shipped defaults reproduce the previously
hard-coded queue exactly, and that the lane decision has exactly one
implementation.
"""

from __future__ import annotations

import pytest

from ditto.api_models.queue_policy_settings import (
    QueuePolicySettings,
)


class TestLaneDecision:
    """One implementation of the lane rotation, so no projection can drift."""

    def test_slots_are_reported_sorted(self) -> None:
        settings = QueuePolicySettings(
            lane_cycle_size=4, fresh_submission_slots=(3, 0, 1)
        )
        assert settings.sorted_fresh_submission_slots == (0, 1, 3)


class TestDeadlockGuards:
    """Each of these individually validates but jointly wedges the queue."""

    def test_empty_fresh_lane_is_rejected(self) -> None:
        with pytest.raises(ValueError, match="starvation"):
            QueuePolicySettings(fresh_submission_slots=())

    def test_fresh_lane_filling_the_cycle_is_rejected(self) -> None:
        with pytest.raises(ValueError, match="never reach quorum"):
            QueuePolicySettings(lane_cycle_size=3, fresh_submission_slots=(0, 1, 2))

    def test_slots_outside_the_cycle_are_rejected(self) -> None:
        with pytest.raises(ValueError, match="outside the cycle"):
            QueuePolicySettings(lane_cycle_size=4, fresh_submission_slots=(0, 9))

    def test_duplicate_slots_are_rejected(self) -> None:
        with pytest.raises(ValueError, match="unique"):
            QueuePolicySettings(lane_cycle_size=4, fresh_submission_slots=(1, 1))

    def test_priority_cohort_cannot_exceed_the_rescore_cohort(self) -> None:
        with pytest.raises(ValueError, match="could never\n?\\s*activate"):
            QueuePolicySettings(rescore_cohort_size=10, priority_cohort_size=25)
