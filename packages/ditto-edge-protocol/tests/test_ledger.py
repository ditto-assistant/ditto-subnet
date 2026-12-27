from __future__ import annotations

import pytest

from ditto_edge_protocol.ledger import (
    HoldInterval,
    LedgerParams,
    Observation,
    score_window,
)
from ditto_edge_protocol.limits import GIB

START, END = 0.0, 3600.0
PARAMS = LedgerParams(min_challenges=3, availability_floor=0.8)


def _score(observations: list[Observation], holds: list[HoldInterval] | None = None):
    return score_window(
        observations=observations,
        holds=holds if holds is not None else [HoldInterval(GIB, START, None)],
        window_start=START,
        window_end=END,
        params=PARAMS,
    )


def _obs(outcome: str, n: int = 1, purpose: str = "possession") -> list[Observation]:
    return [Observation(purpose, outcome)] * n  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("purpose", "outcome"),
    [
        ("revoked", "passed"),
        ("revoked", "failed"),
        ("possession", "violation"),
        ("retrieval", "refused_ok"),
    ],
)
def test_impossible_outcomes_raise_instead_of_miscounting(
    purpose: str, outcome: str
) -> None:
    # A revoked slot that fell back to a possession challenge must be recorded
    # as the possession challenge it became, not dropped from the window.
    with pytest.raises(ValueError, match="cannot end"):
        _score(_obs("passed", 5) + _obs(outcome, 1, purpose))


def test_too_few_challenges_and_nothing_held() -> None:
    score = _score(_obs("passed", 2), holds=[])
    assert score.reasons == ("too_few_challenges", "nothing_held")
    assert not score.eligible
