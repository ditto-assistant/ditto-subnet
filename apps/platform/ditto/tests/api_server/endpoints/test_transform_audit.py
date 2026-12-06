"""Reproduce-under-transform audit verdict at score finalization (v3 Part A4)."""

from __future__ import annotations

from types import SimpleNamespace

from ditto.api_server.endpoints.validator import (
    _transform_audit_verdict,
)


def score(
    both_correct=0,
    base_only=0,
    transform_only=0,
    both_wrong=0,
    key="audit_pairs_pooled",
):
    return SimpleNamespace(
        details={
            key: {
                "both_correct": both_correct,
                "base_only": base_only,
                "transform_only": transform_only,
                "both_wrong": both_wrong,
            }
        }
    )


def test_both_wrong_pairs_do_not_drive_the_verdict() -> None:
    """Both-wrong was 81% of pairs in calibration and reflects accuracy, which
    the composite already scores."""
    _, _, failed = _transform_audit_verdict([score(both_wrong=500)])
    assert failed is False
    _, _, failed2 = _transform_audit_verdict([score(both_correct=500)])
    assert failed2 is False


def test_reads_per_run_counts_when_validator_did_not_pool() -> None:
    """A validator that emitted raw per-run counts still contributes."""
    _, pooled, _ = _transform_audit_verdict([score(base_only=6, key="audit_pairs")])
    assert pooled["base_only"] == 6
