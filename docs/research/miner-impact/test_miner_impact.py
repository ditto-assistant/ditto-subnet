import copy

import analyze
import commit_set
import pytest


def test_score_counts_gold_inside_the_cut_only():
    assert analyze.score(["x", "a", "b"], ["a", "b"], 2) == {
        "recall": 0.5,
        "any": 1.0,
        "all": 0.0,
        "mrr": 0.5,
    }


@pytest.mark.parametrize(
    ("low", "high", "want"),
    [
        (-0.05, -0.01, "harm"),
        (0.001, 0.05, "improvement"),
        (-0.01, 0.01, "no improvement"),
        (-0.01, 0.03, "unresolved"),
    ],
)
def test_verdict(low, high, want):
    assert analyze.verdict(low, high, 0.02) == want


def test_report_pairs_by_item_and_signs_on_minus_off():
    items = {i: {"id": i, "src": "s", "gold": ["g"]} for i in "abcd"}
    hit, miss = [{"id": "g"}], [{"id": "z"}]
    runs = {
        "on": {i: {"ms": 3.0, "hits": hit} for i in items},
        "off": {i: {"ms": 1.0, "hits": miss if i in "abc" else hit} for i in items},
    }
    row = analyze.report(items, runs, [("on", "off")], 5, 0.02, draws=500)["contrasts"][
        0
    ]
    assert row["recall"][0] == 0.75
    assert (row["wins"], row["losses"], row["set_changed"], row["ms"][0]) == (
        3,
        0,
        0.75,
        2.0,
    )


@pytest.mark.parametrize("n", [1, 2, 3, 5, 8, 13])
def test_every_item_opens_and_tampering_fails(n):
    items = [{"id": str(i), "q": f"question {i}"} for i in range(n)]
    salts = {x["id"]: f"{i:064x}" for i, x in enumerate(items)}
    root = commit_set.commit(items, salts)
    for x in items:
        proof = commit_set.opening(items, salts, x["id"])
        assert commit_set.verify(root, proof)
        bad = copy.deepcopy(proof)
        bad["item"]["q"] += "?"
        assert not commit_set.verify(root, bad)


def test_changing_one_item_changes_the_root():
    items = [{"id": "a", "q": 1}, {"id": "b", "q": 2}, {"id": "c", "q": 3}]
    salts = {x["id"]: "00" * 32 for x in items}
    changed = [*items[:2], {"id": "c", "q": 4}]
    assert (
        commit_set.commit(items, salts)["root"]
        != commit_set.commit(changed, salts)["root"]
    )
