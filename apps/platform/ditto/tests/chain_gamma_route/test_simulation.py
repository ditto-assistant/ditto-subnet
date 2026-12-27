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
    compare_all,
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
