"""Exercise actual Platform revisions through the worker wire contract."""

import importlib.util
import sys
from pathlib import Path

import pytest

from ditto_screener.review_settings import EffectiveReviewSettings


@pytest.fixture
def platform_contract(monkeypatch):
    # Load the standalone API model, not Platform's application/dependencies.
    source = (
        Path(__file__).resolve().parents[3]
        / "apps/platform/ditto/api_models/screener_review_settings.py"
    )
    spec = importlib.util.spec_from_file_location("platform_review_contract", source)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, module)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize(
    "overrides",
    [
        {"probe_battery_mode": "shadow"},
        {"probe_battery_mode": "shadow", "probe_battery_timeout_seconds": 300},
        {"probe_battery_timeout_seconds": 300},
        {"probe_battery_mode": "shadow", "l2_always_escalate": True},
        {"probe_battery_mode": "shadow", "probe_review_mode": "shadow"},
        {
            "probe_battery_mode": "shadow",
            "probe_review_mode": "shadow",
            "probe_review_timeout_seconds": 600,
            "probe_review_max_cost_usd": 0.5,
        },
        {"probe_review_timeout_seconds": 600},
        {
            "probe_battery_mode": "shadow",
            "fanout_shadow_mode": "shadow",
            "fanout_shadow_image_source_sha": "1" * 40,
        },
    ],
)
def test_probe_battery_revisions_verify_and_apply(platform_contract, overrides):
    settings = platform_contract.ScreenerReviewSettings(mode="shadow", **overrides)
    effective = EffectiveReviewSettings.model_validate(
        {
            "revision": 7,
            "scope": "*",
            "max_age_seconds": 900,
            "settings": settings.model_dump(mode="json"),
            "checksum": platform_contract.review_settings_checksum(settings),
        }
    )
    assert effective.settings.probe_battery_mode == settings.probe_battery_mode
    assert (
        effective.settings.probe_battery_timeout_seconds
        == settings.probe_battery_timeout_seconds
    )
    assert effective.settings.probe_review_mode == settings.probe_review_mode
    assert (
        effective.settings.probe_review_max_cost_usd
        == settings.probe_review_max_cost_usd
    )
