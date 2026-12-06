"""Category guards that cannot match any scored slug."""

from __future__ import annotations

from ditto_screener.category_guards import (
    find_unmatchable_category_guards,
)
from ditto_screener.source_signals import mask_comments


def _scan(source: str, path: str = "src/memcase.rs"):
    return find_unmatchable_category_guards([(path, mask_comments(source, path))])


def test_the_intended_literal_is_not_reported() -> None:
    """`poral-reas` really does match, so the branch is live and stays silent."""
    assert _scan('if category.contains("poral-reas") { return answer; }\n') == []


def test_normalizing_calls_between_subject_and_comparison_are_followed() -> None:
    guards = _scan('if case_category.to_lowercase().contains("proal-reas") { go(); }\n')
    assert len(guards) == 1
