"""The per-run cost ceiling knobs on the inference board (#3271)."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from ditto.api_models.inference_concurrency_settings import (
    InferenceConcurrencySettings,
)


@pytest.mark.parametrize("mode", ["shadow", "enforce"])
def test_a_live_mode_needs_a_ceiling(mode: str) -> None:
    with pytest.raises(ValidationError, match="needs run_cost_ceiling_microusd"):
        InferenceConcurrencySettings.model_validate({"cost_ceiling_mode": mode})


def test_case_report_threshold_cannot_exceed_the_run_ceiling() -> None:
    InferenceConcurrencySettings(
        run_cost_ceiling_microusd=100, case_cost_report_microusd=100
    )
    InferenceConcurrencySettings(case_cost_report_microusd=500)  # no run ceiling
    with pytest.raises(ValidationError, match="may not exceed"):
        InferenceConcurrencySettings(
            run_cost_ceiling_microusd=100, case_cost_report_microusd=101
        )
