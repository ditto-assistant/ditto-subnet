"""Cross-repo determinism vectors for the transform audit derivation.

The vectors below were emitted by the Go implementation in dittobench-datagen
``persona/transform.go``. If this file fails, the validator and the generator
disagree about which cases are audited, and no verdict either one computes is
reproducible by the other. Mirrors the pairing that
``test_onchain_seed.py`` pins for the dataset seed.
"""

from __future__ import annotations

import pytest

from ditto.validator.transform_audit import (
    ALPHA,
    AUDIT_BPS,
    audit_selected,
    audit_transform_id,
    binomial_tail,
    brittleness_pvalue,
    brittleness_signature,
)

# (seed, case_id, selected, transform_id) straight from the Go implementation
# (research/dittobench-datagen/persona/transform.go, AuditBps = 2500).
GO_VECTORS = [
    (0, "q-rec-city", False, 2785),
    (0, "q-ku-occupation", False, 3664),
    (0, "q-pit-employer", False, 321),
    (0, "q-inv-a-partner", False, 2814),
    (1, "q-rec-city", False, 1653),
    (1, "q-ku-occupation", True, 608),
    (1, "q-pit-employer", True, 3814),
    (1, "q-inv-a-partner", False, 4068),
    (42, "q-rec-city", True, 2675),
    (42, "q-ku-occupation", False, 3823),
    (42, "q-pit-employer", False, 955),
    (42, "q-inv-a-partner", False, 1203),
    (123456789, "q-rec-city", False, 1086),
    (123456789, "q-ku-occupation", False, 3507),
    (123456789, "q-pit-employer", False, 398),
    (123456789, "q-inv-a-partner", False, 2781),
    (9223372036854775807, "q-rec-city", True, 2546),
    (9223372036854775807, "q-ku-occupation", False, 3101),
    (9223372036854775807, "q-pit-employer", False, 1141),
    (9223372036854775807, "q-inv-a-partner", False, 1662),
    # Boundary-band vectors in [1500, 2500) and [2500, 2600) emitted by Go
    # persona.AuditSelected / persona.AuditTransformID so AUDIT_BPS=2500
    # stays pinned against regression to the legacy 1500 rate.
    (3, "q-inv-a-partner", True, 1685),
    (8, "q-rec-city", True, 2959),
    (10, "q-pit-employer", True, 4095),
    (16, "q-rec-city", True, 1008),
    (10, "q-rec-city", False, 987),
]


def test_audit_bps_matches_datagen_contract() -> None:
    assert AUDIT_BPS == 2500


@pytest.mark.parametrize("seed,case_id,selected,transform_id", GO_VECTORS)
def test_matches_go_implementation(
    seed: int, case_id: str, selected: bool, transform_id: int
) -> None:
    assert audit_selected(seed, case_id) is selected
    assert audit_transform_id(seed, case_id) == transform_id


def pairs(both_correct=0, base_only=0, transform_only=0, both_wrong=0):
    return {
        "audit_pairs": {
            "both_correct": both_correct,
            "base_only": base_only,
            "transform_only": transform_only,
            "both_wrong": both_wrong,
        }
    }


def test_binomial_tail_matches_known_values() -> None:
    assert binomial_tail(0, 0) == 1.0
    assert binomial_tail(6, 6) == pytest.approx(0.5**6)
    assert binomial_tail(0, 6) == pytest.approx(1.0)
    assert binomial_tail(3, 6) == pytest.approx(0.65625)


def test_directional_splits_are_brittleness() -> None:
    """The measured brittle harness: discordant pairs all one way."""
    assert brittleness_pvalue(7, 0) <= ALPHA
    assert brittleness_signature([pairs(base_only=7)]) is True


@pytest.mark.parametrize("details", [None, {}, {"audit_pairs": "nope"}])
def test_absent_counts_are_not_a_failure(details) -> None:
    """An older engine reporting nothing must not read as a failed audit."""
    assert brittleness_signature([details]) is False
