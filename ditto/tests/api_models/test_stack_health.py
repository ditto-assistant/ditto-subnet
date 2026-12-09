"""Schema tests for the signed per-component stack health (heartbeat v9).

The schema is a public, signed wire surface: it must stay closed (no
host-shaped extras), bounded, and internally consistent — an ``unknown``
component cannot smuggle observations, an ``identity_mismatch`` must show the
mismatching observation, and an observed identity is evidence, never a copied
configured pin.
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from ditto.api_models.stack_health import (
    ObservedComponentIdentity,
    ValidatorComponentHealth,
    ValidatorStackHealth,
)

_REV = "ab" * 20


def _healthy(observed_at: int = 1_784_020_800) -> ValidatorComponentHealth:
    return ValidatorComponentHealth(
        health="healthy", required=True, observed_at=observed_at, ready=True
    )


def _unknown() -> ValidatorComponentHealth:
    return ValidatorComponentHealth(health="unknown", required=True)


def _stack_health(**overrides: ValidatorComponentHealth) -> ValidatorStackHealth:
    components: dict[str, ValidatorComponentHealth] = {
        "ditto_subnet": ValidatorComponentHealth(
            health="healthy",
            required=True,
            observed_at=1_784_020_800,
            ready=True,
            observed_identity=ObservedComponentIdentity(version="1.2.3"),
        ),
        "dittobench_api": _healthy(),
        "sandbox_docker": _unknown(),
        "model_relay": _unknown(),
        "pylon": _healthy(),
        "ollama": _healthy(),
    }
    components.update(overrides)
    return ValidatorStackHealth(**components)


class TestObservedComponentIdentity:
    def test_requires_at_least_one_observation(self) -> None:
        with pytest.raises(ValidationError, match="at least one observed field"):
            ObservedComponentIdentity()


class TestValidatorComponentHealth:
    def test_unknown_cannot_carry_observations(self) -> None:
        for observation in (
            {"observed_at": 1},
            {"ready": True},
            {"model_ready": False},
            {"observed_identity": ObservedComponentIdentity(version="1.0")},
        ):
            with pytest.raises(ValidationError, match="cannot carry observations"):
                ValidatorComponentHealth(
                    health="unknown",
                    required=True,
                    **observation,  # type: ignore[arg-type]
                )

    def test_observed_states_require_observed_at(self) -> None:
        for health in ("healthy", "degraded", "unreachable"):
            with pytest.raises(ValidationError, match="requires observed_at"):
                ValidatorComponentHealth(health=health, required=True)

    def test_unreachable_cannot_claim_readiness_or_identity(self) -> None:
        with pytest.raises(ValidationError, match="unreachable"):
            ValidatorComponentHealth(
                health="unreachable", required=True, observed_at=1, ready=True
            )
        with pytest.raises(ValidationError, match="unreachable"):
            ValidatorComponentHealth(
                health="unreachable",
                required=True,
                observed_at=1,
                observed_identity=ObservedComponentIdentity(version="1.0"),
            )

    def test_identity_mismatch_requires_the_observation(self) -> None:
        with pytest.raises(ValidationError, match="mismatching observed identity"):
            ValidatorComponentHealth(
                health="identity_mismatch", required=True, observed_at=1, ready=True
            )

    def test_healthy_cannot_be_unready(self) -> None:
        with pytest.raises(ValidationError, match="unready"):
            ValidatorComponentHealth(
                health="healthy", required=True, observed_at=1, ready=False
            )


class TestValidatorStackHealth:
    def test_reporter_must_observe_itself(self) -> None:
        with pytest.raises(ValidationError, match="always required"):
            _stack_health(
                ditto_subnet=ValidatorComponentHealth(
                    health="healthy", required=False, observed_at=1, ready=True
                )
            )
        with pytest.raises(ValidationError, match="unreachable or unknown"):
            _stack_health(ditto_subnet=_unknown())
