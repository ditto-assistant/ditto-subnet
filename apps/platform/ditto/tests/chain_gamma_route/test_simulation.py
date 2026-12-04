"""Demand-trace simulation: the controller keeps video funded with less emission.

The numbers asserted here are the ones quoted in
``docs/design/sn117-gamma-route.md``. If a controller change moves them,
update the doc's table in the same commit.
"""

from __future__ import annotations

import pytest

from ditto.chain_gamma_route.controller import (
    ControllerParams,
    accrual_usd_per_hour_per_bps,
)
from ditto.chain_gamma_route.simulation import (
    TRACES,
    compare_all,
    simulate_controller,
    simulate_static,
)

# Finney block 9,650,519 (2026-12-04): 1 alpha/block, 3587.68 TAO / 1,596,881 alpha
# in the SN118 pool, $162.19/TAO -> about $25/day of gamma per 1% share.
ACCRUAL = accrual_usd_per_hour_per_bps(
    alpha_out_per_block=1.0,
    alpha_price_tao=3587.677586589 / 1596881.35293868,
    tao_usd=162.189748854,
)
PARAMS = ControllerParams()


@pytest.fixture(scope="module")
def comparison() -> dict:
    return compare_all(PARAMS, accrual_per_bps_hour=ACCRUAL)


def test_every_trace_is_fully_funded(comparison: dict) -> None:
    for row in comparison["rows"]:
        assert row["dynamic"]["shortfall_usd"] == 0.0, row["trace"]


def test_reserve_stays_near_the_band(comparison: dict) -> None:
    for row in comparison["rows"]:
        dynamic = row["dynamic"]
        # The band is [150, 600]. Signing latency (6 tempos) lets a burst dip
        # slightly under the low watermark, and the last accrual before a
        # cut-to-zero lands slightly over the high one.
        assert dynamic["min_reserve_usd"] >= 0.9 * PARAMS.low_watermark_usd, row[
            "trace"
        ]
        assert dynamic["max_reserve_usd"] <= 1.1 * PARAMS.high_watermark_usd, row[
            "trace"
        ]
        assert dynamic["in_band_fraction"] >= 0.95, row["trace"]
        assert dynamic["max_bps"] <= PARAMS.cap_bps


def test_routes_far_less_than_a_safe_static_share(comparison: dict) -> None:
    """One static share safe for every trace overpays; the controller does not."""
    rows = comparison["rows"]
    assert comparison["robust_static_bps"] == 250
    dynamic_total = sum(row["dynamic"]["routed_usd"] for row in rows)
    robust_total = sum(row["static_robust"]["routed_usd"] for row in rows)
    assert dynamic_total < 0.78 * robust_total  # measured 0.750
    for row in rows:
        assert row["dynamic"]["routed_usd"] <= row["static_robust"]["routed_usd"] + 5.0
    idle = next(row for row in rows if row["trace"] == "idle_then_spike")
    # The static share's unspent gamma piles up when demand is low.
    assert idle["static_robust"]["final_reserve_usd"] > 3_000
    assert idle["dynamic"]["final_reserve_usd"] < PARAMS.high_watermark_usd


def test_close_to_the_hindsight_optimum(comparison: dict) -> None:
    """Within 16% of a static share chosen knowing the whole trace in advance."""
    for row in comparison["rows"]:
        hindsight = row["static_hindsight"]
        assert hindsight is not None
        assert row["dynamic"]["routed_usd"] <= 1.16 * hindsight["routed_usd"], row[
            "trace"
        ]


def test_changes_are_bounded_by_the_policy_interval(comparison: dict) -> None:
    days = len(TRACES["steady"]()) / 20
    for row in comparison["rows"]:
        # At most one change per policy interval (1 day), and in practice far fewer.
        assert row["dynamic"]["changes"] <= days / 2, row["trace"]


def test_emergency_stop_drains_to_zero_share() -> None:
    demand = TRACES["steady"]()
    stopped = simulate_controller(
        demand,
        ControllerParams(emergency_stop=True),
        accrual_per_bps_hour=ACCRUAL,
        initial_reserve_usd=375.0,
    )
    assert stopped.routed_usd == 0.0
    assert stopped.max_bps == 0


def test_static_zero_runs_dry() -> None:
    """Sanity: without routing the steady trace exhausts the reserve."""
    result = simulate_static(
        TRACES["steady"](), 0, accrual_per_bps_hour=ACCRUAL, initial_reserve_usd=375.0
    )
    assert result.shortfall_usd > 1_000
