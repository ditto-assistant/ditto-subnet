"""Unit tests for the pure SN117 gamma-route controller and split math."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from ditto.api_models.gamma_route import (
    CATHEDRAL_BALANCE_URL,
    CATHEDRAL_NETUID,
    CATHEDRAL_SERVICE_HOTKEY,
    GammaRouteSettings,
    cathedral_default_target_settings,
)
from ditto.chain_gamma_route.apply_path import (
    CALL_FUNCTION,
    ApplyPathUnavailable,
    RefusingApplyPath,
    build_signing_request,
)
from ditto.chain_gamma_route.balance import parse_gamma_service_balance
from ditto.chain_gamma_route.controller import (
    ControllerInputs,
    ControllerParams,
    UsageSample,
    accrual_usd_per_hour_per_bps,
    decide,
    estimate_spend_usd_per_hour,
)
from ditto.chain_gamma_route.everyframe import (
    EveryFrameBalanceError,
    parse_everyframe_balance,
)
from ditto.chain_gamma_route.split import (
    EMISSION_WEIGHT_ONE,
    MAX_GAMMA_PARTS,
    EmissionSplit,
    SplitError,
    bps_to_parts,
    parts_to_bps,
    route_split,
    route_splits,
)

# SN118's split read from Finney block 9,650,554 (runtime 498): owner 18%,
# validator 49%, miner 33%, no gamma shares.
LIVE_SN118 = EmissionSplit.from_chain(
    [0, 0, 3320413933267719290, 9038904596117680291, 6087425544324152034], []
)
OWNER_CK_SS58 = "5HGXqHbQjEmwnQsnnMa8pm13VUv9PP2jB4Vuv9nw7NwUYiAN"
OWNER_HK_SS58 = "5HEouuDaDASnWdqDwYtwQATS5z916W9DyDAtK6WyB2jPRReb"
A = 0.0104  # USD/hour per bps at the 2026-12-04 SN118 price and TAO/USD


def _inputs(**overrides) -> ControllerInputs:
    values: dict[str, Any] = {
        "block": 10_000_000,
        "reserve_usd": 375.0,
        "spend_usd_per_hour": 1.0,
        "current_bps": 0,
        "accrual_usd_per_hour_per_bps": A,
        "last_change_block": None,
        "chain_rate_limit_blocks": 360,
    }
    values.update(overrides)
    return ControllerInputs(**values)


# --- split ----------------------------------------------------------------


def test_live_split_is_valid_and_sums_to_one() -> None:
    LIVE_SN118.validate()
    assert LIVE_SN118.total() == EMISSION_WEIGHT_ONE
    assert parts_to_bps(LIVE_SN118.owner) == 1800
    assert parts_to_bps(LIVE_SN118.miner) == 3300


def test_route_split_takes_only_from_owner_and_keeps_the_sum() -> None:
    routed = route_split(LIVE_SN118, target=117, share_bps=250)
    assert routed.total() == EMISSION_WEIGHT_ONE
    assert routed.gamma == ((117, bps_to_parts(250)),)
    assert routed.owner == LIVE_SN118.owner - bps_to_parts(250)
    for slot in ("burn", "recycle", "validator", "miner"):
        assert getattr(routed, slot) == getattr(LIVE_SN118, slot)
    # Back to zero restores the original split byte for byte.
    assert route_split(routed, target=117, share_bps=0) == LIVE_SN118


def test_route_split_max_share_is_exactly_the_chain_cap() -> None:
    routed = route_split(LIVE_SN118, target=117, share_bps=1000)
    assert routed.gamma_parts(117) == MAX_GAMMA_PARTS
    with pytest.raises(SplitError):
        route_split(LIVE_SN118, target=117, share_bps=1025)


def test_route_split_refuses_when_owner_cannot_fund() -> None:
    thin = EmissionSplit(0, 0, bps_to_parts(100), LIVE_SN118.validator, 0, ())
    thin = EmissionSplit(
        0,
        0,
        thin.owner,
        thin.validator,
        EMISSION_WEIGHT_ONE - thin.owner - thin.validator,
    )
    with pytest.raises(SplitError, match="owner slot"):
        route_split(thin, target=117, share_bps=200)


def test_route_split_preserves_other_gamma_targets() -> None:
    with_51 = route_split(LIVE_SN118, target=51, share_bps=100)
    routed = route_split(with_51, target=117, share_bps=300)
    assert [netuid for netuid, _ in routed.gamma] == [51, 117]
    assert routed.gamma_parts(51) == with_51.gamma_parts(51)
    call = routed.as_call_split()
    assert call[5][0] == {"Gamma": {"netuid": 51}}
    assert call[6][0] == {"Gamma": {"netuid": 117}}


# --- controller -------------------------------------------------------------


def test_reserve_above_high_watermark_routes_nothing() -> None:
    decision = decide(ControllerParams(), _inputs(reserve_usd=700.0, current_bps=300))
    assert decision.action == "set"
    assert decision.target_bps == 0
    assert "reserve_at_or_above_high_watermark" in decision.reasons


def test_holds_at_zero_when_reserve_is_high_and_nothing_routed() -> None:
    decision = decide(ControllerParams(), _inputs(reserve_usd=900.0))
    assert decision.action == "hold"
    assert decision.target_bps == 0


def test_ramps_up_when_spend_would_breach_low_watermark() -> None:
    params = ControllerParams()
    # 375 - 3 * 72 = 159 > 150 would hold; 4 USD/h forecasts -363.
    decision = decide(params, _inputs(spend_usd_per_hour=4.0))
    assert decision.action == "set"
    assert "forecast_below_low_watermark" in decision.reasons
    # Smallest step whose forecast reaches the band middle (375).
    need = 4.0 / A
    assert decision.target_bps % params.step_bps == 0
    assert need <= decision.target_bps < need + params.step_bps
    forecast = 375 + (A * decision.target_bps - 4.0) * params.horizon_hours
    assert forecast >= params.mid_watermark_usd


def test_ramp_is_capped_and_flags_cap_insufficient() -> None:
    decision = decide(ControllerParams(cap_bps=200), _inputs(spend_usd_per_hour=10.0))
    assert decision.target_bps == 200
    assert decision.cap_insufficient
    assert "cap_insufficient" in decision.reasons


def test_within_band_holds_current_share() -> None:
    decision = decide(
        ControllerParams(), _inputs(current_bps=100, spend_usd_per_hour=1.0)
    )
    assert decision.action == "hold"
    assert decision.target_bps == 100
    assert decision.reasons == ("within_band",)


def test_ramps_down_when_forecast_overshoots_high_watermark() -> None:
    params = ControllerParams()
    decision = decide(
        params, _inputs(reserve_usd=500.0, current_bps=500, spend_usd_per_hour=0.5)
    )
    assert decision.action == "set"
    assert "forecast_above_high_watermark" in decision.reasons
    assert 0 <= decision.target_bps < 500


def test_hysteresis_no_change_inside_band_from_small_drift() -> None:
    params = ControllerParams()
    # Forecast stays in [150, 600] across a range of spends around equilibrium.
    for spend in (0.6, 0.8, 1.0, 1.2, 1.4):
        decision = decide(params, _inputs(current_bps=100, spend_usd_per_hour=spend))
        assert decision.action == "hold", spend


def test_policy_interval_defers_non_urgent_changes() -> None:
    params = ControllerParams(min_change_blocks=7_200)
    decision = decide(
        params,
        _inputs(
            reserve_usd=500.0,
            current_bps=500,
            spend_usd_per_hour=0.5,
            last_change_block=10_000_000 - 1_000,
        ),
    )
    assert decision.action == "hold"
    assert decision.desired_bps < 500
    assert decision.earliest_change_block == 10_000_000 - 1_000 + 7_200
    assert "waiting_for_change_interval" in decision.reasons


def test_starving_reserve_waits_only_for_chain_rate_limit() -> None:
    params = ControllerParams(min_change_blocks=7_200)
    decision = decide(
        params,
        _inputs(
            reserve_usd=100.0,
            spend_usd_per_hour=2.0,
            last_change_block=10_000_000 - 400,
        ),
    )
    assert decision.action == "set"
    assert "reserve_below_low_watermark" in decision.reasons
    blocked = decide(
        params,
        _inputs(
            reserve_usd=100.0,
            spend_usd_per_hour=2.0,
            last_change_block=10_000_000 - 100,
        ),
    )
    assert blocked.action == "hold"
    assert blocked.earliest_change_block == 10_000_000 - 100 + 360


def test_emergency_stop_targets_zero_past_the_policy_interval() -> None:
    params = ControllerParams(emergency_stop=True)
    decision = decide(
        params,
        _inputs(reserve_usd=10.0, current_bps=400, last_change_block=10_000_000 - 400),
    )
    assert decision.action == "set"
    assert decision.target_bps == 0
    assert decision.reasons[0] == "emergency_stop"


def test_no_price_never_ramps_on_guesswork() -> None:
    decision = decide(
        ControllerParams(),
        _inputs(spend_usd_per_hour=4.0, accrual_usd_per_hour_per_bps=0.0),
    )
    assert decision.cap_insufficient
    assert decision.target_bps == ControllerParams().cap_bps


def test_lowered_cap_pulls_an_existing_share_down() -> None:
    decision = decide(
        ControllerParams(cap_bps=200), _inputs(current_bps=400, spend_usd_per_hour=4.0)
    )
    assert decision.target_bps == 200
    assert "above_cap" in decision.reasons


@pytest.mark.parametrize(
    "kwargs",
    [
        {"low_watermark_usd": 600.0, "high_watermark_usd": 600.0},
        {"horizon_hours": 0.0},
        {"cap_bps": 1_025},
        {"cap_bps": 500, "step_bps": 30},
    ],
)
def test_params_reject_incoherent_policy(kwargs) -> None:
    with pytest.raises(ValueError):
        ControllerParams(**kwargs)


# --- spend and accrual ---------------------------------------------------------


def test_spend_rate_is_the_larger_of_day_and_week() -> None:
    now = datetime(2026, 12, 4, tzinfo=UTC)
    samples = [
        UsageSample(at=now - timedelta(days=7), used_usd=0.0),
        UsageSample(at=now - timedelta(days=1), used_usd=168.0),  # 1 USD/h for 6 days
        UsageSample(at=now, used_usd=168.0),  # quiet day
    ]
    assert estimate_spend_usd_per_hour(samples, now=now) == pytest.approx(1.0)
    burst = [*samples[:2], UsageSample(at=now, used_usd=168.0 + 72.0)]
    assert estimate_spend_usd_per_hour(burst, now=now) == pytest.approx(3.0)


def test_thin_or_reset_history_is_unknown_spend_not_zero() -> None:
    now = datetime(2026, 12, 4, tzinfo=UTC)
    assert estimate_spend_usd_per_hour([], now=now) is None
    assert estimate_spend_usd_per_hour([UsageSample(now, 5.0)], now=now) is None
    reset = [UsageSample(now - timedelta(hours=2), 50.0), UsageSample(now, 0.0)]
    assert estimate_spend_usd_per_hour(reset, now=now) is None
    # Samples after the reset restore a rate.
    recovered = [*reset, UsageSample(now + timedelta(hours=2), 4.0)]
    assert estimate_spend_usd_per_hour(
        recovered, now=now + timedelta(hours=2)
    ) == pytest.approx(2.0)


def test_unknown_spend_holds_but_stop_and_high_reserve_still_act() -> None:
    params = ControllerParams()
    held = decide(params, _inputs(reserve_usd=0.0, spend_usd_per_hour=None))
    assert held.action == "hold"
    assert held.reasons == ("spend_unknown",)
    assert held.forecast_usd is None
    high = decide(
        params, _inputs(reserve_usd=900.0, current_bps=300, spend_usd_per_hour=None)
    )
    assert high.target_bps == 0
    stop = decide(
        ControllerParams(emergency_stop=True),
        _inputs(current_bps=300, spend_usd_per_hour=None),
    )
    assert stop.target_bps == 0


def test_cap_limited_decrease_reports_cap_insufficient() -> None:
    # Lowered cap below the share in force, with demand the cap cannot cover.
    capped = decide(
        ControllerParams(cap_bps=200),
        _inputs(reserve_usd=200.0, current_bps=1000, spend_usd_per_hour=3.0),
    )
    assert capped.target_bps == 200
    assert capped.cap_insufficient
    assert "above_cap" in capped.reasons and "cap_insufficient" in capped.reasons
    assert capped.reasons.count("cap_insufficient") == 1


def test_accrual_matches_live_chain_magnitude() -> None:
    # 1 alpha/block, 0.0022467 TAO/alpha, $160.87/TAO (Finney block 9,650,554).
    a = accrual_usd_per_hour_per_bps(
        alpha_out_per_block=1.0, alpha_price_tao=0.0022466776, tao_usd=160.869547188
    )
    assert a == pytest.approx(0.0103, rel=0.01)
    assert a * 100 * 24 == pytest.approx(24.7, rel=0.01)  # ~$25/day per 1% share
    assert (
        accrual_usd_per_hour_per_bps(
            alpha_out_per_block=1.0, alpha_price_tao=0.0, tao_usd=160.0
        )
        == 0.0
    )


# --- signing request and apply path ------------------------------------------


def _request(target_bps: int = 300):
    return build_signing_request(
        source_netuid=118,
        target_netuid=117,
        current_split=LIVE_SN118,
        target_bps=target_bps,
        block=9_650_554,
        block_hash="0x" + "ab" * 32,
        spec_version=498,
        owner_coldkey=OWNER_CK_SS58,
        owner_hotkey=OWNER_HK_SS58,
        earliest_block=None,
        freeze_window_blocks=10,
    )


def test_signing_request_is_the_exact_v2_call() -> None:
    request = _request()
    call = request.call
    assert call["module"] == "AdminUtils"
    assert call["function"] == CALL_FUNCTION
    assert call["params"]["netuid"] == 118
    slots = [slot for slot, _ in call["params"]["split"]]
    assert slots == [
        "Burn",
        "Recycle",
        "Owner",
        "Validator",
        "Miner",
        {"Gamma": {"netuid": 117}},
    ]
    assert (
        sum(int(parts) for _, parts in call["params"]["split"]) == EMISSION_WEIGHT_ONE
    )
    body = request.to_json()
    assert body["digest"] == request.digest and len(request.digest) == 64
    assert body["proposed_split"]["owner"] == str(LIVE_SN118.owner - bps_to_parts(300))
    assert any("Owner proxy" in line for line in body["preconditions"])


def test_signing_request_digest_is_stable_and_target_sensitive() -> None:
    assert _request().digest == _request().digest
    assert _request(300).digest != _request(325).digest


async def test_refusing_apply_path_never_submits() -> None:
    with pytest.raises(ApplyPathUnavailable):
        await RefusingApplyPath().submit(_request(), approved_digest=_request().digest)


# --- EveryFrame balance ----------------------------------------------------------


def test_everyframe_balance_parses_exact_strings() -> None:
    hotkey = "5HEouuDaDASnWdqDwYtwQATS5z916W9DyDAtK6WyB2jPRReb"
    balance = parse_everyframe_balance(
        {
            "hotkey": hotkey,
            "credited_usd": "12.5",
            "used_usd": "2.000000001",
            "remaining_usd": "10.499999999",
        },
        hotkey=hotkey,
    )
    assert balance.remaining_usd == pytest.approx(10.499999999)


@pytest.mark.parametrize(
    "body",
    [
        [],
        {
            "hotkey": "someone-else",
            "credited_usd": "0",
            "used_usd": "0",
            "remaining_usd": "0",
        },
        {"hotkey": "hk", "credited_usd": "x", "used_usd": "0", "remaining_usd": "0"},
        {"hotkey": "hk", "credited_usd": "0", "used_usd": "0", "remaining_usd": "-1"},
        {"hotkey": "hk", "credited_usd": "0", "used_usd": "0"},
    ],
)
def test_everyframe_balance_rejects_untrustworthy_bodies(body) -> None:
    with pytest.raises(EveryFrameBalanceError):
        parse_everyframe_balance(body, hotkey="hk")


# --- multi-target gamma routing (SN117 + SN94 + SN75) ----------------------


def test_route_splits_coordinates_multiple_targets_atomically() -> None:
    routed = route_splits(
        LIVE_SN118,
        {117: 300, 94: 75, 75: 25},
        max_total_gamma_bps=1_000,
        min_owner_bps=1_200,
    )
    assert routed.total() == EMISSION_WEIGHT_ONE
    assert [netuid for netuid, _ in routed.gamma] == [75, 94, 117]
    assert routed.gamma_parts(75) == bps_to_parts(25)
    assert routed.gamma_parts(94) == bps_to_parts(75)
    assert routed.gamma_parts(117) == bps_to_parts(300)
    expected_owner = (
        LIVE_SN118.owner - bps_to_parts(25) - bps_to_parts(75) - bps_to_parts(300)
    )
    assert routed.owner == expected_owner
    for slot in ("burn", "recycle", "validator", "miner"):
        assert getattr(routed, slot) == getattr(LIVE_SN118, slot)


def test_route_splits_enforces_aggregate_cap_and_owner_floor() -> None:
    with pytest.raises(SplitError, match="aggregate cap"):
        route_splits(
            LIVE_SN118,
            {117: 600, 94: 100, 75: 400},
            max_total_gamma_bps=1_000,
        )
    with pytest.raises(SplitError, match="below floor"):
        route_splits(
            LIVE_SN118,
            {117: 500, 94: 100},
            min_owner_bps=1_300,
        )


def test_btcli_hint_renders_all_active_gamma_targets() -> None:
    with_117 = route_split(LIVE_SN118, target=117, share_bps=300)
    req = build_signing_request(
        source_netuid=118,
        target_netuid=CATHEDRAL_NETUID,
        current_split=with_117,
        target_bps=75,
        block=9_654_037,
        block_hash="0x" + "cd" * 32,
        spec_version=498,
        owner_coldkey=OWNER_CK_SS58,
        owner_hotkey=OWNER_HK_SS58,
        earliest_block=None,
        freeze_window_blocks=10,
        max_total_gamma_bps=1_000,
    )
    assert "--gamma 94=0.0075 --gamma 117=0.0300" in req.btcli_hint
    assert "# SN94 gamma 0.75%" in req.btcli_hint


def test_cathedral_preset_and_v13_balance_parsing() -> None:
    preset = cathedral_default_target_settings()
    assert preset.target_netuid == CATHEDRAL_NETUID == 94
    assert preset.service_hotkey == CATHEDRAL_SERVICE_HOTKEY
    assert preset.balance_url == CATHEDRAL_BALANCE_URL
    assert preset.low_watermark_usd == 100.0
    assert preset.high_watermark_usd == 300.0
    assert preset.cap_bps == 100
    assert preset.step_bps == 25
    assert preset.mode == "off"

    # Settings reject duplicate target_netuid entries.
    with pytest.raises(ValueError, match="duplicate target_netuid"):
        GammaRouteSettings(targets=(preset, preset))

    # Forward-compatible V1.3 payload with extra fields from Cathedral.
    bal = parse_gamma_service_balance(
        {
            "hotkey": OWNER_HK_SS58,
            "credited_usd": "240.50",
            "used_usd": "40.25",
            "remaining_usd": "200.25",
            "unconverted_usd": "0.00",
            "chain_synced_at": "2026-12-05T18:00:00Z",
        },
        hotkey=OWNER_HK_SS58,
    )
    assert bal.credited_usd == pytest.approx(240.50)
    assert bal.used_usd == pytest.approx(40.25)
    assert bal.remaining_usd == pytest.approx(200.25)
