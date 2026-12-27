"""Candidate IDs are server-owned bindings, not semantic model suggestions."""

import pytest

from ditto_screener.fanout_review import (
    _normalize_candidate_adjudications,
)
from ditto_screener.source_review import TarSourceRepository

from .test_source_review import _archive_files


def _candidates():
    return [
        {
            "candidate_id": f"candidate-{i:03d}",
            "source_pass": "generalist",
            "finding": {
                "evidence": [
                    {
                        "path": "src/main.rs",
                        "line": i,
                        "category": "benchmark_emulation",
                    }
                ]
            },
        }
        for i in (1, 2)
    ]


def _assessment(disposition="unresolved"):
    return {
        "disposition": disposition,
        "supporting_evidence": [],
        "counterevidence": [],
        "summary": "Evidence remains unresolved.",
    }


def test_keyed_assessments_bind_in_server_order_without_guessing(tmp_path):
    repository = TarSourceRepository(
        str(_archive_files(tmp_path, {"src/main.rs": b"one\ntwo\n"}))
    )
    result = _normalize_candidate_adjudications(
        {
            "candidate_assessments": {
                "candidate-002": _assessment(),
                "candidate-001": _assessment("supported"),
            }
        },
        candidates=_candidates(),
        repository=repository,
        opened_lines=set(),
    )
    assert [row["candidate_id"] for row in result["candidate_assessments"]] == [
        "candidate-001",
        "candidate-002",
    ]
    # Binding alone never certifies support or bypasses original-source reads.
    assert [row["disposition"] for row in result["candidate_assessments"]] == [
        "unresolved",
        "unresolved",
    ]


@pytest.mark.parametrize(
    "submitted,diagnostic",
    [
        ({"candidate-001": _assessment()}, "missing_count=1"),
        (
            {
                "candidate-001": _assessment(),
                "candidate-002": _assessment(),
                "invented": _assessment(),
            },
            "unknown_count=1",
        ),
        (
            {
                "candidate-001": {**_assessment(), "candidate_id": "candidate-002"},
                "candidate-002": _assessment(),
            },
            "must not repeat",
        ),
        (
            [{**_assessment(), "candidate_id": "candidate-001"}] * 2,
            "duplicate candidate_id",
        ),
        (
            [{**_assessment(), "candidate_id": "arbitrary private text"}],
            "unknown candidate_id",
        ),
        ([_assessment()], "missing or not a string"),
    ],
)
def test_binding_errors_are_specific_and_do_not_echo_untrusted_ids(
    tmp_path, submitted, diagnostic
):
    repository = TarSourceRepository(
        str(_archive_files(tmp_path, {"src/main.rs": b"one\ntwo\n"}))
    )
    with pytest.raises(ValueError, match=diagnostic) as error:
        _normalize_candidate_adjudications(
            {"candidate_assessments": submitted},
            candidates=_candidates(),
            repository=repository,
            opened_lines=set(),
        )
    assert "arbitrary private text" not in str(error.value)


def test_keyed_candidate_summary_bounds_preserve_evidence_and_full_text():
    import json
    from copy import deepcopy

    from ditto_screener.fanout_review import ExperimentalReviewer

    # The method only needs these presentation-audit fields; no inference occurs.
    reviewer = object.__new__(ExperimentalReviewer)
    reviewer._review_policy_version = 13
    reviewer.full_summaries = []
    assessment = {
        **_assessment("supported"),
        "summary": "x" * 300,
        "supporting_evidence": [
            {"path": "src/main.rs", "line": 1, "category": "benchmark_emulation"}
        ],
    }
    payload = {"candidate_assessments": {"candidate-001": deepcopy(assessment)}}
    message = {
        "tool_calls": [
            {
                "id": "bound",
                "type": "function",
                "function": {
                    "name": "submit_fanout_adjudication",
                    "arguments": json.dumps(payload),
                },
            }
        ]
    }
    bounded = reviewer._bound_summary_fields(message)
    actual = json.loads(bounded["tool_calls"][0]["function"]["arguments"])[
        "candidate_assessments"
    ]["candidate-001"]
    assert len(actual["summary"]) == 240
    assert {key: value for key, value in actual.items() if key != "summary"} == {
        key: value for key, value in assessment.items() if key != "summary"
    }
    assert (
        reviewer.full_summaries[0]["field"]
        == "candidate_assessments[candidate-001].summary"
    )
    assert reviewer.full_summaries[0]["original_chars"] == 300


def _keyed_review():
    from .test_source_review import _with_policy_v10_invariants

    review = _with_policy_v10_invariants(
        {
            "risk_level": "low",
            "confidence": 0.9,
            "categories": ["none"],
            "evidence": [],
            "summary": "Source independently reviewed.",
        }
    )
    review["invariants"] = {
        row["invariant"]: {k: v for k, v in row.items() if k != "invariant"}
        for row in review["invariants"]
    }
    return review


@pytest.mark.parametrize(
    "fault", [None, "missing", "unknown", "repeated", "contradictory"]
)
def test_keyed_invariants_normalize_without_weakening_policy(tmp_path, fault):
    from ditto_screener.fanout_review import _normalize_final_adjudication

    review = _keyed_review()
    first = next(iter(review["invariants"]))
    if fault == "missing":
        review["invariants"].pop(first)
    elif fault == "unknown":
        review["invariants"]["invented"] = review["invariants"].pop(first)
    elif fault == "repeated":
        review["invariants"][first]["invariant"] = first
    elif fault == "contradictory":
        review["invariants"][first].update(disposition="inconclusive", pass_clause=None)
    archive = _archive_files(tmp_path, {"src/main.rs": b"fn main() {}"})

    def normalize():
        return _normalize_final_adjudication(
            {"final_review": review, "candidate_assessments": {}},
            artifact_sha256="a" * 64,
            policy_version=13,
            candidates=[],
            repository=TarSourceRepository(str(archive)),
            opened_lines=set(),
            clearance_certified=True,
        )

    if fault:
        with pytest.raises(ValueError):
            normalize()
    else:
        result = normalize()
        assert isinstance(
            result["final_review"]["invariant_assessment"]["decisions"], list
        )
        assert len(result["final_review"]["invariant_assessment"]["decisions"]) == 8
        assert result["outcome"] == "no_findings"


def test_keyed_invariant_summaries_are_bounded_without_semantic_changes():
    import json

    from ditto_screener.fanout_review import ExperimentalReviewer

    reviewer = object.__new__(ExperimentalReviewer)
    reviewer._review_policy_version = 13
    reviewer.full_summaries = []
    review = _keyed_review()
    for row in review["invariants"].values():
        row["summary"] = "x" * 300
    message = {
        "tool_calls": [
            {
                "id": "bound",
                "type": "function",
                "function": {
                    "name": "submit_fanout_adjudication",
                    "arguments": json.dumps({"final_review": review}),
                },
            }
        ]
    }
    result = reviewer._bound_summary_fields(message)
    bounded = json.loads(result["tool_calls"][0]["function"]["arguments"])[
        "final_review"
    ]["invariants"]
    assert set(bounded) == set(review["invariants"])
    assert all(len(row["summary"]) == 210 for row in bounded.values())
    assert all(
        row["disposition"] == review["invariants"][key]["disposition"]
        for key, row in bounded.items()
    )
    assert len(reviewer.full_summaries) == 8


@pytest.mark.parametrize(
    "field,value,diagnostic",
    [
        (
            "disposition",
            "private unknown disposition",
            "expected=supported|refuted|unresolved",
        ),
        ("summary", None, "summary:type=NoneType"),
        ("summary", "", "summary:length=0 expected=1..240"),
        ("summary", "x" * 241, "summary:length=241 expected=1..240"),
        ("supporting_evidence", {}, "supporting_evidence:type=dict"),
        ("counterevidence", "private counter text", "counterevidence:type=str"),
    ],
)
def test_candidate_field_diagnostics_are_precise_and_private(
    tmp_path, field, value, diagnostic
):
    assessment = {**_assessment(), field: value}
    repo = TarSourceRepository(
        str(_archive_files(tmp_path, {"src/main.rs": b"one\ntwo\n"}))
    )
    with pytest.raises(ValueError) as error:
        _normalize_candidate_adjudications(
            {
                "candidate_assessments": {
                    "candidate-001": assessment,
                    "candidate-002": _assessment(),
                }
            },
            candidates=_candidates(),
            repository=repo,
            opened_lines=set(),
        )
    assert diagnostic in str(error.value)
    assert "candidate-001" in str(error.value)
    assert "private" not in str(error.value)
