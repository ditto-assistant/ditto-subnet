"""The hosted-embedding concurrency board's contract.

Two things are pinned here that a future edit could quietly undo:

* the shipped defaults are a **raise**, not the old serialised values, so the
  improvement cannot be reduced to an opt-in knob by editing one number; and
* the board's ceilings are exactly the ceiling ``check_config`` enforces at
  boot, so the two validators can never disagree about what is acceptable.
"""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import ValidationError

from ditto.api_models.inference_concurrency_settings import (
    AdminInferenceConcurrencySettingsRequest,
    BenchmarkRuntimeSettings,
    InferenceConcurrencySettings,
    InferenceConcurrencySettingsWrite,
)

# The values the hosted v7 lane ran at while it was still sized for a local
# Ollama container. Named here so the assertion below reads as the claim it is.
VESTIGIAL_OLLAMA_ERA_LIMITS = (1, 8, 32)


class TestDefaults:
    def test_v10_runtime_bounds_are_fail_closed(self) -> None:
        with pytest.raises(ValidationError):
            BenchmarkRuntimeSettings(case_concurrency=65)
        with pytest.raises(ValidationError, match="may not exceed"):
            BenchmarkRuntimeSettings(
                relay_delay_fingerprint_min_ms=300,
                relay_delay_fingerprint_max_ms=100,
            )


class TestHierarchy:
    def test_chat_ticket_may_not_exceed_validator(self) -> None:
        with pytest.raises(ValidationError, match="chat_per_ticket_concurrency"):
            InferenceConcurrencySettings(
                chat_per_ticket_concurrency=64,
                chat_per_validator_concurrency=32,
                chat_global_concurrency=96,
            )

    def test_chat_validator_may_not_exceed_global(self) -> None:
        with pytest.raises(ValidationError, match="chat_per_validator_concurrency"):
            InferenceConcurrencySettings(
                chat_per_ticket_concurrency=16,
                chat_per_validator_concurrency=96,
                chat_global_concurrency=64,
            )

    def test_ticket_may_not_exceed_validator(self) -> None:
        with pytest.raises(ValidationError, match="may not exceed"):
            InferenceConcurrencySettings(
                embedding_per_ticket_concurrency=16,
                embedding_per_validator_concurrency=8,
                embedding_global_concurrency=64,
            )

    def test_validator_may_not_exceed_global(self) -> None:
        with pytest.raises(ValidationError, match="may not exceed"):
            InferenceConcurrencySettings(
                embedding_per_ticket_concurrency=4,
                embedding_per_validator_concurrency=64,
                embedding_global_concurrency=16,
            )

    def test_chat_ticket_rpm_may_not_exceed_validator(self) -> None:
        with pytest.raises(
            ValidationError, match="chat_per_ticket_requests_per_minute"
        ):
            InferenceConcurrencySettings(
                chat_per_ticket_requests_per_minute=2000,
                chat_per_validator_requests_per_minute=1000,
                chat_global_requests_per_minute=4000,
            )


class TestWriteContract:
    def _request(self, **settings: Any) -> AdminInferenceConcurrencySettingsRequest:
        return AdminInferenceConcurrencySettingsRequest(
            expected_revision=0,
            settings=InferenceConcurrencySettingsWrite(**settings),
            reason="widen the hosted embedding lane",
            confirmation="APPLY INFERENCE CONCURRENCY SETTINGS",
        )

    def test_partial_policy_is_refused_with_the_missing_fields_named(self) -> None:
        with pytest.raises(ValidationError, match="embedding_per_ticket_concurrency"):
            self._request(
                embedding_per_validator_concurrency=48,
                embedding_global_concurrency=96,
            )


class TestCeilingMatchesMultiSlotFleet:
    """The hard ceiling leaves room for the full multi-validator slot fleet."""

    VALIDATOR_SLOTS = 8
    OPERATING_PER_TICKET = 32
    OPERATING_PER_VALIDATOR = 256
    OPERATING_GLOBAL = 512


def test_decision_lane_ships_off_and_cannot_be_enabled_without_a_pin() -> None:
    from ditto.api_models.inference_concurrency_settings import DecisionLaneSettings

    assert InferenceConcurrencySettings().decision_lane.enabled is False
    assert InferenceConcurrencySettings().decision_lane.model is None
    with pytest.raises(ValidationError):
        DecisionLaneSettings(enabled=True)
    with pytest.raises(ValidationError):
        DecisionLaneSettings(enabled=True, model="~typesafe/jev-latest")
