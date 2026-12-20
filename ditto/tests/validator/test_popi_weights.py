"""Tests for validator PoPI weight envelope folding & dynamic emission burn."""

from __future__ import annotations

import pytest

from ditto.api_models.validator import PopiWeightEnvelope
from ditto.validator.weights import (
    apply_miner_emission_cap,
    apply_popi_weight_envelope,
)


def test_popi_envelope_off_and_none_preserve_legacy() -> None:
    legacy = {"hk1": 0.65, "hk2": 0.35}
    w, mode, diff, burn = apply_popi_weight_envelope(legacy, None)
    assert w == legacy
    assert mode == "off"
    assert diff == 0.0
    assert burn == 0.0

    env_off = PopiWeightEnvelope(mode="off", weights={"hk3": 1.0}, burn_fraction=0.9)
    w2, mode2, diff2, burn2 = apply_popi_weight_envelope(legacy, env_off)
    assert w2 == legacy
    assert mode2 == "off"
    assert diff2 == 0.0
    assert burn2 == 0.0


def test_popi_envelope_shadow_logs_diff_without_altering_weights() -> None:
    legacy = {"hk1": 0.7, "hk2": 0.3}
    env = PopiWeightEnvelope(mode="shadow", weights={"hk1": 0.2, "hk3": 0.8})
    w, mode, diff, burn = apply_popi_weight_envelope(legacy, env)
    assert w == legacy
    assert mode == "shadow"
    assert burn == 0.0
    # L1 = |0.2 - 0.7| + |0.0 - 0.3| + |0.8 - 0.0| = 0.5 + 0.3 + 0.8 = 1.6
    assert diff == pytest.approx(1.6)


def test_popi_envelope_hybrid_blends_proportionally() -> None:
    legacy = {"hk1": 1.0}
    env = PopiWeightEnvelope(
        mode="hybrid",
        hybrid_popi_share_bps=2500,
        weights={"hk2": 1.0},
    )
    w, mode, _, burn = apply_popi_weight_envelope(legacy, env)
    assert mode == "hybrid"
    assert burn == 0.0
    assert w["hk1"] == pytest.approx(0.75)
    assert w["hk2"] == pytest.approx(0.25)


def test_popi_envelope_enforce_filters_registered_and_normalizes() -> None:
    legacy = {"hk1": 1.0}
    env = PopiWeightEnvelope(
        mode="enforce",
        weights={"hk2": 0.6, "hk3": 0.2, "hk_unregistered": 0.2},
    )
    w, mode, _, burn = apply_popi_weight_envelope(
        legacy, env, registered_hotkeys={"hk1", "hk2", "hk3"}
    )
    assert mode == "enforce"
    assert burn == 0.0
    assert set(w) == {"hk2", "hk3"}
    assert w["hk2"] == pytest.approx(0.75)
    assert w["hk3"] == pytest.approx(0.25)


def test_popi_dynamic_burn_zero_receipts_and_gate_passes_burns_100_percent() -> None:
    """0 receipts & 0 gate passes -> 100% burn in enforce mode."""
    legacy = {"hk_legacy": 1.0}
    env = PopiWeightEnvelope(
        mode="enforce",
        weights={},
        burn_fraction=1.0,
        effective_burn_bps=10_000,
    )
    w, mode, _, burn = apply_popi_weight_envelope(legacy, env)
    assert mode == "enforce"
    assert w == {}
    assert burn == pytest.approx(1.0)

    final = apply_miner_emission_cap(w, miner_share=1.0 - burn, burn_hotkey="burn_uid0")
    assert final == {"burn_uid0": 1.0}


def test_popi_dynamic_burn_single_t1_receipt_burns_90_percent_of_agent_bucket() -> None:
    """1 small T1 receipt (1.0/10.0 = 10% util) -> 90% of Agent bucket burns."""
    legacy = {"hk_legacy": 1.0}
    # Agent bucket = 7200 bps * 10% util = 720 bps (0.072); remaining 92.8% burns.
    env = PopiWeightEnvelope(
        mode="enforce",
        weights={"hk_t1": 0.072},
        burn_fraction=0.928,
        effective_burn_bps=9280,
    )
    w, mode, _, burn = apply_popi_weight_envelope(legacy, env)
    assert mode == "enforce"
    assert burn == pytest.approx(0.928)
    final = apply_miner_emission_cap(w, miner_share=1.0 - burn, burn_hotkey="burn_uid0")
    assert final["hk_t1"] == pytest.approx(0.072)
    assert final["burn_uid0"] == pytest.approx(0.928)
    assert sum(final.values()) == pytest.approx(1.0)


def test_popi_dynamic_burn_hybrid_preserves_legacy_and_burns_unused_popi() -> None:
    """Hybrid 50/50 at 10% PoPI util pays 50% legacy + 3.6% PoPI, burns 46.4%."""
    legacy = {"hk_legacy": 1.0}
    env = PopiWeightEnvelope(
        mode="hybrid",
        hybrid_popi_share_bps=5000,
        weights={"hk_t1": 0.072},
        burn_fraction=0.928,
        effective_burn_bps=9280,
    )
    w, mode, _, burn = apply_popi_weight_envelope(legacy, env)
    assert mode == "hybrid"
    assert burn == pytest.approx(0.5 * 0.928)

    final = apply_miner_emission_cap(w, miner_share=1.0 - burn, burn_hotkey="burn_uid0")
    assert final["hk_legacy"] == pytest.approx(0.5)
    assert final["hk_t1"] == pytest.approx(0.5 * 0.072)
    assert final["burn_uid0"] == pytest.approx(0.5 * 0.928)
    assert sum(final.values()) == pytest.approx(1.0)


def test_popi_dynamic_burn_full_utilization_zero_and_min_burn_floor() -> None:
    """Full utilization has 0% under-utilization burn; min_burn_bps still applies."""
    legacy = {"hk_legacy": 1.0}
    env_full = PopiWeightEnvelope(
        mode="enforce",
        weights={"hk_a": 0.72, "hk_g": 0.16, "hk_s": 0.12},
        burn_fraction=0.0,
        effective_burn_bps=0,
    )
    w, _, _, burn = apply_popi_weight_envelope(legacy, env_full)
    assert burn == 0.0
    final_full = apply_miner_emission_cap(w, miner_share=1.0, burn_hotkey="burn_uid0")
    assert "burn_uid0" not in final_full
    assert final_full["hk_a"] == pytest.approx(0.72)
    assert final_full["hk_g"] == pytest.approx(0.16)
    assert final_full["hk_s"] == pytest.approx(0.12)

    # With 20% min_burn_bps floor at full utilization
    env_floor = PopiWeightEnvelope(
        mode="enforce",
        weights={"hk_a": 0.576, "hk_g": 0.128, "hk_s": 0.096},
        burn_fraction=0.2,
        effective_burn_bps=2000,
    )
    w_f, _, _, burn_f = apply_popi_weight_envelope(legacy, env_floor)
    assert burn_f == pytest.approx(0.2)
    final_floor = apply_miner_emission_cap(
        w_f, miner_share=1.0 - burn_f, burn_hotkey="burn_uid0"
    )
    assert final_floor["hk_a"] == pytest.approx(0.576)
    assert final_floor["hk_g"] == pytest.approx(0.128)
    assert final_floor["hk_s"] == pytest.approx(0.096)
    assert final_floor["burn_uid0"] == pytest.approx(0.2)


def test_popi_enforce_50_percent_burn_not_double_applied() -> None:
    """50% PoPI burn returns normalized weights + 0.5 burn so cap pays 50%, not 25%."""
    legacy = {"hk_legacy": 1.0}
    env = PopiWeightEnvelope(
        mode="enforce",
        weights={"hk_a": 0.3, "hk_b": 0.2},
        burn_fraction=0.5,
        effective_burn_bps=5000,
    )
    w, mode, _, burn = apply_popi_weight_envelope(legacy, env)
    assert mode == "enforce"
    assert burn == pytest.approx(0.5)
    assert sum(w.values()) == pytest.approx(1.0)
    assert w["hk_a"] == pytest.approx(0.6)
    assert w["hk_b"] == pytest.approx(0.4)

    final = apply_miner_emission_cap(w, miner_share=1.0 - burn, burn_hotkey="burn_uid0")
    assert final["hk_a"] == pytest.approx(0.3)
    assert final["hk_b"] == pytest.approx(0.2)
    assert final["burn_uid0"] == pytest.approx(0.5)


def test_popi_shadow_l1_ignores_burn_fraction() -> None:
    """Identical normalized distributions report L1 == 0 even with nonzero burn."""
    legacy = {"hk_a": 0.6, "hk_b": 0.4}
    env = PopiWeightEnvelope(
        mode="shadow",
        weights={"hk_a": 0.3, "hk_b": 0.2},
        burn_fraction=0.5,
        effective_burn_bps=5000,
    )
    w, mode, diff, burn = apply_popi_weight_envelope(legacy, env)
    assert mode == "shadow"
    assert w == legacy
    assert burn == 0.0
    assert diff == pytest.approx(0.0)


def test_popi_hybrid_empty_legacy_does_not_burn_legacy_share() -> None:
    """Empty legacy + active PoPI at 0% burn pays 100% to PoPI in hybrid mode."""
    env = PopiWeightEnvelope(
        mode="hybrid",
        hybrid_popi_share_bps=5000,
        weights={"hk_a": 0.6, "hk_b": 0.4},
        burn_fraction=0.0,
    )
    w, mode, _, burn = apply_popi_weight_envelope({}, env)
    assert mode == "hybrid"
    assert burn == pytest.approx(0.0)
    assert sum(w.values()) == pytest.approx(1.0)
    assert w["hk_a"] == pytest.approx(0.6)
    assert w["hk_b"] == pytest.approx(0.4)

    # Zero hybrid_popi_share_bps with empty legacy burns 100% instead of paying PoPI
    env_zero = PopiWeightEnvelope(
        mode="hybrid",
        hybrid_popi_share_bps=0,
        weights={"hk_a": 0.6, "hk_b": 0.4},
        burn_fraction=0.0,
    )
    w0, mode0, _, burn0 = apply_popi_weight_envelope({}, env_zero)
    assert mode0 == "hybrid"
    assert w0 == {}
    assert burn0 == pytest.approx(1.0)
