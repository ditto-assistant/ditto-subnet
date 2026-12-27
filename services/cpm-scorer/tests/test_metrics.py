from __future__ import annotations

import pytest
from cpm_scorer import metrics as m


def test_pack_skips_and_continues():
    ranked = ["big", "small1", "huge", "small2"]
    counts = {"big": 1500, "small1": 400, "huge": 900, "small2": 148}
    # big (1500) + small1 (400) = 1900; huge does not fit and is skipped;
    # small2 (148) brings the total to exactly 2048.
    assert m.pack(ranked, counts, 2048) == ["big", "small1", "small2"]
    assert m.pack(["x"], {"x": 2049}, 2048) == []


def test_recall_and_distractor_share():
    assert m.recall(["a", "b"], ["a", "c"]) == 0.5
    assert m.recall([], ["a"]) == 0.0
    with pytest.raises(ValueError):
        m.recall(["a"], [])
    # d1 is a distractor; r1 carries a distractor span but is relevant.
    assert m.distractor_share(["r1", "d1", "x"], ["r1"], {"r1", "d1"}) == 1 / 3
    assert m.distractor_share([], ["r1"], {"d1"}) == 0.0
