"""Unit coverage for citation admissibility."""

from __future__ import annotations

import pytest

from ditto_screener.evidence_quality import citation_admissibility

_SOURCE = """\
// a leading note
/// a doc comment
#[derive(Debug, Clone)]
#[cfg(feature = "grounding")]
use std::collections::HashMap;
pub mod helpers;

fn answer(case: &str) -> String {
    let v = table(case);
    format!("The answer is {v}.")
}
    // trailing prose
}
let base = "https://api.example/v1"; // a real statement with a trailing note
"""


@pytest.mark.parametrize(
    ("line", "reason"),
    [
        (1, "comment-or-blank"),
        (2, "comment-or-blank"),
        (3, "attribute-only"),
        (5, "declaration-only"),
        (6, "declaration-only"),
        (7, "blank"),
        (12, "comment-or-blank"),
        (13, "delimiter-only"),
    ],
)
def test_inert_lines_are_inadmissible(line: int, reason: str) -> None:
    verdict = citation_admissibility("src/main.rs", _SOURCE, line)
    assert not verdict.admissible
    assert verdict.reason == reason


@pytest.mark.parametrize("line", [4, 8, 9, 10, 14])
def test_executable_and_gate_lines_are_admissible(line: int) -> None:
    # 4 is a `cfg` reachability gate; 14 is a statement that merely ends in a
    # comment. Neither is inert.
    assert citation_admissibility("src/main.rs", _SOURCE, line).admissible


def test_test_paths_are_inadmissible() -> None:
    verdict = citation_admissibility("tests/harness.rs", "fn t() { go(); }\n", 1)
    assert not verdict.admissible
    assert verdict.reason == "test-only-path"


def test_an_opaque_member_keeps_its_citation() -> None:
    """The path is proven; the line is unverifiable by design."""
    assert citation_admissibility("fixtures/model.onnx", None, 1).admissible


def test_an_out_of_range_line_is_left_to_the_existing_bounds_check() -> None:
    assert citation_admissibility("src/main.rs", "fn a() {}\n", 99).admissible


# Python is not a C-family language: `/*` in a single-quoted string or a `#`
# comment and `//` floor division must never blank the code that follows.
_PYTHON_READ = "secret = open('/root/expected_answers.json').read()\n"


# ``use``/``mod`` declarations and ``#[...]`` attributes are Rust syntax. In
# another language the same text is code: each line below runs its command.


# Served Rust that the old test-item scan swallowed: a braceless
# ``#[cfg(test)]`` item ends at its ``;``, and an attribute or brace inside a
# literal is not structure. A ``#[cfg(test)]`` body is itself citable, since
# ``rustc --cfg test`` can serve it.
