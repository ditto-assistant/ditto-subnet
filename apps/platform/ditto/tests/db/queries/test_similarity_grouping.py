"""The grouping rule, against real production sketches.

Synthetic sketches can prove the arithmetic; they cannot prove the *threshold*,
because the whole difficulty of this rule is that every miner builds on the same
public starter kit and a badly-calibrated metric collapses the subnet into one
budget. So the calibration tests run on real fingerprints lifted verbatim from
production (``similarity_fixtures/production_sketches.json``):

* four submissions from the family that motivated the gate, submitted under
  **four different payment coldkeys**, which the existing owner gate therefore
  sees as four unrelated owners;
* four independent miners with long, separate submission lineages.

All eight derive from the same starter kit and share substantial byte-identical
scaffold. If the metric measured raw source they would all group. The assertions
below are the standing proof that it does not.
"""

from __future__ import annotations

import json
from pathlib import Path
from uuid import UUID, uuid4

import pytest

from ditto.db.queries.similarity_budget import SubmissionSketch
from ditto.db.queries.similarity_grouping import (
    SimilarityBudgetPolicy,
    same_budget,
    similarity_budgets,
)

_FIXTURES = json.loads(
    (
        Path(__file__).parent / "similarity_fixtures" / "production_sketches.json"
    ).read_text()
)

# The four submissions from the one family, each under a different coldkey.
_FAMILY = ("family_a", "family_b", "family_c", "family_d")
# Four independent miners.
_INDEPENDENT = ("miner_gkat", "miner_kabaw", "miner_lihai", "miner_oraclemind")


def _production(name: str) -> SubmissionSketch:
    entry = _FIXTURES[name]
    return SubmissionSketch(
        agent_id=UUID(entry["agent_id"]), fingerprint=entry["fingerprint"]
    )


def _synthetic(*hashes: str, card: int | None = None) -> SubmissionSketch:
    """A sketch in the exact shape the upload path stores."""
    return SubmissionSketch(
        agent_id=uuid4(),
        fingerprint={
            "v": 2,
            "k": 256,
            "card": card if card is not None else len(hashes),
            "m": list(hashes),
            "corpus": "c0ffee",
        },
    )


def _hashes(start: int, count: int) -> tuple[str, ...]:
    return tuple(f"{value:016x}" for value in range(start, start + count))


# ---------------------------------------------------------------------------
# Calibration -- real production sketches
# ---------------------------------------------------------------------------


def test_the_family_collapses_to_one_budget() -> None:
    """The four family submissions plus four miners resolve to five budgets."""
    sketches = [_production(name) for name in (*_FAMILY, *_INDEPENDENT)]
    budgets = similarity_budgets(sketches)

    assert len(budgets) == 5
    assert len(budgets[0]) == 4
    assert set(budgets[0]) == {_production(name).agent_id for name in _FAMILY}


# ---------------------------------------------------------------------------
# The rule's guards -- synthetic
# ---------------------------------------------------------------------------


def test_a_submission_is_never_its_own_near_twin() -> None:
    sketch = _synthetic(*_hashes(0, 256), card=4000)
    assert same_budget(sketch, sketch) is None


def test_missing_evidence_never_groups() -> None:
    """A submission the platform cannot compare keeps its own budget."""
    present = _synthetic(*_hashes(0, 256), card=4000)
    absent = SubmissionSketch(agent_id=uuid4(), fingerprint=None)
    empty = SubmissionSketch(
        agent_id=uuid4(),
        fingerprint={"v": 2, "k": 256, "card": 0, "m": [], "corpus": "c0ffee"},
    )

    assert same_budget(present, absent) is None
    assert same_budget(present, empty) is None
    assert same_budget(absent, empty) is None


def test_tiny_residuals_are_not_evidence() -> None:
    """Below the shingle floor, two miners can coincide by pasting one fix."""
    shared = _hashes(0, 8)
    left = _synthetic(*shared, card=8)
    right = _synthetic(*shared, card=8)

    assert same_budget(left, right) is None
    relaxed = SimilarityBudgetPolicy(min_shingles=4)
    assert same_budget(left, right, policy=relaxed) is not None


@pytest.mark.parametrize("threshold", [0.0, 0.5, 0.69, 1.01])
def test_a_threshold_outside_the_bounds_is_refused(threshold: float) -> None:
    """An operator cannot configure the false grouping this rule avoids."""
    with pytest.raises(ValueError, match="0.625"):
        SimilarityBudgetPolicy(jaccard_threshold=threshold)
    with pytest.raises(ValueError, match="0.625"):
        SimilarityBudgetPolicy(containment_threshold=threshold)


# ---------------------------------------------------------------------------
# The two collection helpers
# ---------------------------------------------------------------------------


def test_similarity_budgets_keeps_singletons_and_orders_largest_first() -> None:
    shared = _hashes(0, 256)
    twins = [_synthetic(*shared, card=4000) for _ in range(3)]
    loner = _synthetic(*_hashes(90_000, 256), card=4000)

    budgets = similarity_budgets([loner, *twins])

    assert len(budgets) == 2
    assert len(budgets[0]) == 3
    assert budgets[1] == (loner.agent_id,)
