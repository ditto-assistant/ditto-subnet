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
    ApplyPathUnavailable,
    RefusingApplyPath,
    build_signing_request,
)
from ditto.chain_gamma_route.balance import parse_gamma_service_balance
from ditto.chain_gamma_route.controller import (
    ControllerInputs,
    ControllerParams,
    UsageSample,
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


def test_emergency_stop_targets_zero_past_the_policy_interval() -> None:
    params = ControllerParams(emergency_stop=True)
    decision = decide(
        params,
        _inputs(reserve_usd=10.0, current_bps=400, last_change_block=10_000_000 - 400),
    )
    assert decision.action == "set"
    assert decision.target_bps == 0
    assert decision.reasons[0] == "emergency_stop"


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
