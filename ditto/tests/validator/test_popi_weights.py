"""Tests for validator PoPI weight envelope folding (off/shadow/hybrid/enforce)."""

from __future__ import annotations

import pytest

from ditto.api_models.validator import PopiWeightEnvelope
from ditto.validator.weights import apply_popi_weight_envelope


def test_popi_envelope_off_and_none_preserve_legacy() -> None:
    legacy = {"hk1": 0.65, "hk2": 0.35}
    w, mode, diff = apply_popi_weight_envelope(legacy, None)
    assert w == legacy
    assert mode == "off"
    assert diff == 0.0

    env_off = PopiWeightEnvelope(mode="off", weights={"hk3": 1.0})
    w2, mode2, diff2 = apply_popi_weight_envelope(legacy, env_off)
    assert w2 == legacy
    assert mode2 == "off"
    assert diff2 == 0.0


def test_popi_envelope_shadow_logs_diff_without_altering_weights() -> None:
    legacy = {"hk1": 0.7, "hk2": 0.3}
    env = PopiWeightEnvelope(mode="shadow", weights={"hk1": 0.2, "hk3": 0.8})
    w, mode, diff = apply_popi_weight_envelope(legacy, env)
    assert w == legacy
    assert mode == "shadow"
    # L1 = |0.2 - 0.7| + |0.0 - 0.3| + |0.8 - 0.0| = 0.5 + 0.3 + 0.8 = 1.6
    assert diff == pytest.approx(1.6)


def test_popi_envelope_hybrid_blends_proportionally() -> None:
    legacy = {"hk1": 1.0}
    env = PopiWeightEnvelope(
        mode="hybrid",
        hybrid_popi_share_bps=2500,
        weights={"hk2": 1.0},
    )
    w, mode, _ = apply_popi_weight_envelope(legacy, env)
    assert mode == "hybrid"
    assert w["hk1"] == pytest.approx(0.75)
    assert w["hk2"] == pytest.approx(0.25)


def test_popi_envelope_enforce_filters_registered_and_normalizes() -> None:
    legacy = {"hk1": 1.0}
    env = PopiWeightEnvelope(
        mode="enforce",
        weights={"hk2": 0.6, "hk3": 0.2, "hk_unregistered": 0.2},
    )
    w, mode, _ = apply_popi_weight_envelope(
        legacy, env, registered_hotkeys={"hk1", "hk2", "hk3"}
    )
    assert mode == "enforce"
    assert set(w) == {"hk2", "hk3"}
    assert w["hk2"] == pytest.approx(0.75)
    assert w["hk3"] == pytest.approx(0.25)
