"""Shared title-duel arithmetic (protocol 35, docs/title-duels.md)."""

from __future__ import annotations

import pytest

from ditto_screening_protocol.title_duel import (
    collapse_records,
    duel_pairs,
    duel_required_lead,
    duel_statistic,
    season_seed_key,
)


def test_records_collapse_to_one_median_per_season_seed() -> None:
    collapsed = collapse_records(
        [
            (season_seed_key("s1", 1, 7), 0.6),
            (season_seed_key("s1", 1, 7), 0.8),
            (season_seed_key("s1", 1, 7), 0.7),
            (season_seed_key("s2", 2, 7), 0.5),
            # Disagreeing season indices for one pair: dropped, never guessed.
            (season_seed_key("s3", 3, 9), 0.5),
            (season_seed_key("s3", 4, 9), 0.5),
        ]
    )
    assert collapsed == {("s1", 7): (1, 0.7), ("s2", 7): (2, 0.5)}


def test_statistic_and_required_lead() -> None:
    a = {(f"s{i}", i): (i, 0.7 + d) for i, d in enumerate((0.01, 0.03, 0.02), 1)}
    b = {(f"s{i}", i): (i, 0.7) for i in range(1, 4)}
    stat = duel_statistic(duel_pairs(a, b))
    assert stat is not None and stat.count == 3
    assert stat.mean_difference == pytest.approx(0.02)
    assert stat.standard_error == pytest.approx(0.01 / 3**0.5)
    lead = duel_required_lead(stat, margin_floor=0.007)
    assert lead == pytest.approx(6.965 * 0.01 / 3**0.5)
    two = duel_statistic(duel_pairs(dict(list(a.items())[:2]), b))
    assert two is not None and duel_required_lead(two, margin_floor=0.007) is None
    assert duel_statistic(duel_pairs(dict(list(a.items())[:1]), b)) is None
