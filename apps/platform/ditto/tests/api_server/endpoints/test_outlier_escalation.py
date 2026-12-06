"""Out-of-band composite escalation to ATH review (issue #476).

Covers the pure :func:`evaluate_score_outlier` statistic, its edge cases and
the env parsing. Score finalization no longer opens a hold from it (automatic
score holds retired 2026-11-07); the operator dry-run read still uses it.
"""

from __future__ import annotations

from typing import cast

import pytest

from ditto.api_server.outlier_escalation import (
    AxisObservation,
    OutlierEscalationSettings,
    evaluate_score_outlier,
    public_audit_evidence,
)

# A cohort with real spread (median 0.60, MAD 0.01), for the modified-z path.
_SPREAD_COHORT = [0.58, 0.59, 0.60, 0.61, 0.62, 0.60, 0.60, 0.61]
# The same spread shifted to 0.50 (median 0.50, MAD 0.01): an axis cohort.
_AXIS_COHORT = [round(value - 0.10, 2) for value in _SPREAD_COHORT]
# A composite cohort sitting just above the 0.90 floor (median 0.91, MAD 0.01),
# so an in-band composite can still be ranks-threatening.
_HIGH_COHORT = [round(value + 0.31, 2) for value in _SPREAD_COHORT]


def _enforce(**overrides: object) -> OutlierEscalationSettings:
    base = {
        "mode": "enforce",
        "min_bench_version": 12,
        "min_cohort_size": 8,
        "modified_z_threshold": 6.0,
        "min_composite_floor": 0.90,
    }
    base.update(overrides)
    return OutlierEscalationSettings(**base)  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# Pure statistic
# ---------------------------------------------------------------------------


def test_small_cohort_does_not_hold() -> None:
    decision = evaluate_score_outlier(
        composite=0.99, cohort=[0.50, 0.51, 0.52], settings=_enforce()
    )
    assert decision.held is False
    assert decision.evidence["anomaly_unavailable"] == "cohort_too_small"
    # Fails closed: no median/MAD invented from three points.
    assert "cohort_median" not in decision.evidence


# ---------------------------------------------------------------------------
# Per-axis evidence (outlier-escalation-v2)
# ---------------------------------------------------------------------------

_PER_AXIS_KEYS = ("per_axis", "per_axis_outlier_axes", "per_axis_enforce", "trigger")
# What the public audit chain records for a memory-only outlier.
_NEUTRAL_AXES = [
    {"axis": "tool_mean", "outlier": False},
    {"axis": "memory_mean", "outlier": True},
]


def _axes(
    tool: float,
    memory: float,
    *,
    tool_cohort: list[float] | None = None,
    memory_cohort: list[float] | None = None,
) -> dict[str, AxisObservation]:
    return {
        "tool_mean": AxisObservation(
            value=tool,
            cohort=_SPREAD_COHORT if tool_cohort is None else tool_cohort,
        ),
        "memory_mean": AxisObservation(
            value=memory,
            cohort=_AXIS_COHORT if memory_cohort is None else memory_cohort,
        ),
    }


def _axis(decision_evidence: dict[str, object], name: str) -> dict[str, object]:
    entries = cast(list[dict[str, object]], decision_evidence["per_axis"])
    [entry] = [entry for entry in entries if entry["axis"] == name]
    return entry


def test_small_axis_cohort_fails_closed() -> None:
    decision = evaluate_score_outlier(
        composite=0.615,
        cohort=_SPREAD_COHORT,
        settings=_enforce(per_axis_enforce=True),
        axes=_axes(0.99, 0.99, tool_cohort=[0.5, 0.51], memory_cohort=[0.5]),
    )
    assert decision.held is False
    assert decision.axis_outliers == ()
    for name in ("tool_mean", "memory_mean"):
        entry = _axis(decision.evidence, name)
        assert entry["anomaly_unavailable"] == "cohort_too_small"
        assert entry["outlier"] is False
        assert entry["cohort_median"] is None
        assert entry["modified_z"] is None


def test_downward_and_degenerate_axis_cohorts() -> None:
    decision = evaluate_score_outlier(
        composite=0.615,
        cohort=_SPREAD_COHORT,
        settings=_enforce(),
        axes=_axes(0.01, 0.51, memory_cohort=[0.50] * 10),
    )
    tool = _axis(decision.evidence, "tool_mean")
    assert tool["upward"] is False
    assert tool["outlier"] is False
    # Zero-MAD axis cohort: no division by zero, any upward value is out of band.
    memory = _axis(decision.evidence, "memory_mean")
    assert memory["cohort_mad"] == 0.0
    assert memory["modified_z"] is None
    assert memory["outlier"] is True
    assert decision.axis_outliers == ("memory_mean",)


def test_public_audit_evidence_keeps_only_neutral_axis_fields() -> None:
    decision = evaluate_score_outlier(
        composite=0.92,
        cohort=_HIGH_COHORT,
        settings=_enforce(per_axis_enforce=True),
        axes=_axes(0.91, 0.95, tool_cohort=_HIGH_COHORT),
    )
    public = public_audit_evidence(decision.evidence)
    assert public["per_axis"] == _NEUTRAL_AXES
    assert public["trigger"] == "per_axis"
    assert "per_axis_enforce" not in public
    assert "per_axis_outlier_axes" not in public
    # The private decision itself is untouched.
    assert "cohort_median" in _axis(decision.evidence, "memory_mean")


@pytest.mark.parametrize(
    ("composite", "cohort"),
    [
        (0.99, _SPREAD_COHORT),
    ],
)
def test_public_audit_evidence_is_identity_without_axes(
    composite: float, cohort: list[float]
) -> None:
    """Composite-only evidence publishes exactly what it always has."""
    evidence = evaluate_score_outlier(
        composite=composite, cohort=cohort, settings=_enforce()
    ).evidence
    public = public_audit_evidence(evidence)
    assert public == evidence
    assert list(public) == list(evidence)
