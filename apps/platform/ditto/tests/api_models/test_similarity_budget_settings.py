"""The similarity budget board an operator actually turns.

Three things have to hold for this knob to be safe to hand over: the bounds on
the wire are the bounds the queue enforces (or a revision could be accepted here
and refused at the next restart), the kill switch is total, and a whole-object
write cannot silently reset the board an operator did not mention.
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from ditto.api_models.queue_policy_settings import (
    AdminQueuePolicySettingsRequest,
    QueuePolicySettings,
    SimilarityBudgetSettings,
)
from ditto.db.queries.similarity_grouping import (
    policy_from_settings,
)


def test_disabling_the_board_is_a_total_kill_switch() -> None:
    """Off means no policy at all, which is how the whole path spells "off"."""
    assert policy_from_settings(SimilarityBudgetSettings(enabled=False)) is None
    assert policy_from_settings(SimilarityBudgetSettings(enabled=True)) is not None


def test_a_partial_write_names_the_missing_similarity_fields() -> None:
    """A revision stores the whole policy, so silence must not mean "default".

    Without this, an operator sending the rest of the policy would quietly
    re-enable a rail they had turned off, or reset a threshold they had tuned.
    """
    complete = QueuePolicySettings().model_dump()
    complete["similarity_budget"] = {"enabled": False}

    with pytest.raises(ValidationError) as excinfo:
        AdminQueuePolicySettingsRequest(
            expected_revision=0,
            settings=QueuePolicySettings.model_validate(complete),
            reason="turning the similarity rail off for an experiment",
            confirmation="APPLY QUEUE POLICY SETTINGS",
        )

    message = str(excinfo.value)
    assert "similarity_budget is stored whole too" in message
    assert "jaccard_threshold" in message
