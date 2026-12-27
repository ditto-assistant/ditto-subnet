"""lease_screening_policy_floor: the only screening-policy gate on leasing."""

from __future__ import annotations

from ditto.screener_policy_state import (
    lease_screening_policy_floor,
)


def test_unknown_era_falls_back_to_the_era_free_floor() -> None:
    assert lease_screening_policy_floor(10_000) == lease_screening_policy_floor()
