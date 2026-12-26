"""Unit tests for SN75 Hippius Gamma routing, btauth/1 signing, and 24h runway."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from ditto.chain_gamma_route.controller import ControllerInputs
from ditto.chain_gamma_route.hippius import (
    HIPPIUS_NETUID,
    HIPPIUS_SERVICE_HOTKEY,
    HippiusGammaError,
    HippiusRouteConfig,
    assess_hippius_runway,
    build_btauth_v1_headers,
    build_btauth_v1_signing_message,
    evaluate_hippius_route,
    parse_hippius_gamma_balance,
    read_hippius_gamma_balance,
)
from ditto.chain_gamma_route.split import (
    EMISSION_WEIGHT_ONE,
    EmissionSplit,
    bps_to_parts,
    parts_to_bps,
    route_split,
)


def _sn118_live_split() -> EmissionSplit:
    owner = bps_to_parts(1_800)
    validator = bps_to_parts(4_900)
    miner = EMISSION_WEIGHT_ONE - owner - validator
    return EmissionSplit(
        burn=0, recycle=0, owner=owner, validator=validator, miner=miner
    )


def test_btauth_v1_canonical_message_matches_hippius_docs() -> None:
    hotkey = "5F3sa2TJAWMqDhXG6jhV4N8ko9SxwGy8TpaNS1repo5EYjQX"
    msg = build_btauth_v1_signing_message(
        method="get",
        target="/api/billing/credits/balance/?x=1",
        body=b"",
        nonce_ns="1763827200000000000",
        hotkey=hotkey,
    )
    expected = (
        "btauth/1\n"
        "sr25519\n"
        "GET\n"
        "/api/billing/credits/balance/?x=1\n"
        "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855\n"
        "1763827200000000000\n"
        f"{hotkey}\n"
        f"{HIPPIUS_SERVICE_HOTKEY}"
    ).encode()
    assert msg == expected

    headers = build_btauth_v1_headers(
        hotkey=hotkey,
        nonce_ns="1763827200000000000",
        signature_hex="0x" + "ab" * 64,
    )
    assert headers["X-Bittensor-Version"] == "1"
    assert headers["X-Bittensor-Receiver"] == HIPPIUS_SERVICE_HOTKEY
    assert "X-Bittensor-Crypto" not in headers

    ed_headers = build_btauth_v1_headers(
        hotkey=hotkey,
        nonce_ns="1763827200000000000",
        signature_hex="0x" + "cd" * 64,
        crypto="ed25519",
    )
    assert ed_headers["X-Bittensor-Crypto"] == "ed25519"


def test_parse_and_read_hippius_gamma_balance_strict() -> None:
    hotkey = "5HEouuDaDASnWdqDwYtwQATS5z916W9DyDAtK6WyB2jPRReb"
    parsed = parse_hippius_gamma_balance(
        {
            "hotkey": hotkey,
            "credited_usd": "500.000000000",
            "used_usd": "120.500000000",
            "remaining_usd": "379.500000000",
        },
        hotkey=hotkey,
    )
    assert parsed.remaining_usd == pytest.approx(379.5)
    assert parsed.used_usd == pytest.approx(120.5)

    with pytest.raises(HippiusGammaError, match="different hotkey"):
        parse_hippius_gamma_balance(
            {
                "hotkey": "5Other",
                "credited_usd": "1",
                "used_usd": "0",
                "remaining_usd": "1",
            },
            hotkey=hotkey,
        )
    with pytest.raises(HippiusGammaError, match="negative or not finite"):
        parse_hippius_gamma_balance(
            {
                "hotkey": hotkey,
                "credited_usd": "-1",
                "used_usd": "0",
                "remaining_usd": "0",
            },
            hotkey=hotkey,
        )


@pytest.mark.asyncio
async def test_read_hippius_gamma_balance_sends_user_agent() -> None:
    hotkey = "5HEouuDaDASnWdqDwYtwQATS5z916W9DyDAtK6WyB2jPRReb"
    mock_client = SimpleNamespace(
        get=AsyncMock(
            return_value=SimpleNamespace(
                status_code=200,
                json=lambda: {
                    "hotkey": hotkey,
                    "credited_usd": "100.0",
                    "used_usd": "25.0",
                    "remaining_usd": "75.0",
                },
            )
        )
    )
    bal = await read_hippius_gamma_balance(mock_client, hotkey)
    assert bal.remaining_usd == 75.0
    sent_headers = mock_client.get.call_args.kwargs["headers"]
    assert "User-Agent" in sent_headers


def test_runway_guard_flags_24h_launch_block_and_72h_warn() -> None:
    # 1 Large SSD ($0.1512/hr) + 1 XL NVMe ($0.3507/hr) = $0.5019/hr -> 24h = $12.05
    blocked = assess_hippius_runway(
        balance_usd=10.0,
        active_hourly_burn_usd=0.50,
        pending_launch_hourly_usd=0.15,
    )
    assert blocked.launch_blocked_24h is True
    assert blocked.alert_level == "critical_24h"
    assert blocked.required_24h_usd == pytest.approx(15.6)

    warn = assess_hippius_runway(balance_usd=25.0, active_hourly_burn_usd=0.50)
    assert warn.launch_blocked_24h is False
    assert warn.alert_level == "warn_72h"
    assert warn.runway_hours == pytest.approx(50.0)

    ok = assess_hippius_runway(balance_usd=200.0, active_hourly_burn_usd=0.50)
    assert ok.alert_level == "ok"

    idle = assess_hippius_runway(balance_usd=0.0, active_hourly_burn_usd=0.0)
    assert idle.alert_level == "idle"
    assert idle.launch_blocked_24h is False


def test_route_config_enforces_1_percent_cap_and_composes_multi_target_splits() -> None:
    with pytest.raises(ValueError, match="cap_bps"):
        HippiusRouteConfig(cap_bps=125)

    disabled_eval = evaluate_hippius_route(
        HippiusRouteConfig(enabled=False),
        ControllerInputs(
            block=9_700_000,
            reserve_usd=200.0,
            spend_usd_per_hour=0.65,
            current_bps=0,
            accrual_usd_per_hour_per_bps=0.0103,
        ),
        hippius_balance_usd=5.0,
        active_hourly_burn_usd=0.50,
        current_split=_sn118_live_split(),
    )
    assert disabled_eval.decision.action == "hold"
    assert disabled_eval.decision.reasons == ("disabled",)
    assert disabled_eval.proposed_split is None
    # Hippius balance (not EveryFrame reserve_usd=200) drives the 24h runway alert.
    assert disabled_eval.runway.balance_usd == 5.0
    assert disabled_eval.runway.alert_level == "critical_24h"
    assert disabled_eval.runway.launch_blocked_24h is True

    # Pre-seed SN117 (100 bps) + SN94 (50 bps) to prove SN75 composes cleanly.
    base = _sn118_live_split()
    with_117 = route_split(base, target=117, share_bps=100)
    with_117_and_94 = route_split(with_117, target=94, share_bps=50)

    enabled_eval = evaluate_hippius_route(
        HippiusRouteConfig(enabled=True, dry_run=True, cap_bps=100),
        ControllerInputs(
            block=9_700_000,
            reserve_usd=900.0,
            spend_usd_per_hour=99.0,
            current_bps=0,
            accrual_usd_per_hour_per_bps=0.0103,
        ),
        hippius_balance_usd=80.0,
        active_hourly_burn_usd=0.65,
        current_split=with_117_and_94,
    )
    assert enabled_eval.target_netuid == HIPPIUS_NETUID
    assert enabled_eval.dry_run is True
    assert enabled_eval.decision.action == "set"
    # Forecast must use Hippius burn (0.65/hr), never EveryFrame spend (99.0/hr).
    assert enabled_eval.decision.forecast_usd == pytest.approx(80.0 - 0.65 * 72.0)
    assert 0 < enabled_eval.decision.target_bps <= 100
    assert enabled_eval.proposed_split is not None
    # Existing SN94 and SN117 gamma shares remain untouched.
    assert parts_to_bps(enabled_eval.proposed_split.gamma_parts(117)) == 100
    assert parts_to_bps(enabled_eval.proposed_split.gamma_parts(94)) == 50
    assert (
        parts_to_bps(enabled_eval.proposed_split.gamma_parts(75))
        == enabled_eval.decision.target_bps
    )
    # Gamma targets stay strictly ascending: 75 < 94 < 117.
    assert [n for n, _ in enabled_eval.proposed_split.gamma] == [75, 94, 117]


def test_unknown_burn_and_insufficient_owner_share_hold_cleanly() -> None:
    unknown_eval = evaluate_hippius_route(
        HippiusRouteConfig(enabled=True, dry_run=True, cap_bps=100),
        ControllerInputs(
            block=9_700_000,
            reserve_usd=200.0,
            spend_usd_per_hour=1.0,
            current_bps=0,
            accrual_usd_per_hour_per_bps=0.0103,
        ),
        hippius_balance_usd=80.0,
        active_hourly_burn_usd=None,
        current_split=_sn118_live_split(),
    )
    assert unknown_eval.runway.alert_level == "unknown"
    assert unknown_eval.runway.launch_blocked_24h is True
    assert unknown_eval.decision.action == "hold"
    assert "spend_unknown" in unknown_eval.decision.reasons
    assert unknown_eval.proposed_split is None

    # Owner share too small (10 bps) to fund a 100 bps SN75 allocation -> hold.
    tiny_owner = bps_to_parts(10)
    validator = bps_to_parts(4_900)
    tiny_owner_split = EmissionSplit(
        burn=0,
        recycle=0,
        owner=tiny_owner,
        validator=validator,
        miner=EMISSION_WEIGHT_ONE - tiny_owner - validator,
    )
    infeasible = evaluate_hippius_route(
        HippiusRouteConfig(enabled=True, dry_run=True, cap_bps=100),
        ControllerInputs(
            block=9_700_000,
            reserve_usd=0.0,
            spend_usd_per_hour=0.0,
            current_bps=0,
            accrual_usd_per_hour_per_bps=0.0103,
        ),
        hippius_balance_usd=10.0,
        active_hourly_burn_usd=0.65,
        current_split=tiny_owner_split,
    )
    assert infeasible.decision.action == "hold"
    assert "insufficient_owner_share" in infeasible.decision.reasons
    assert infeasible.decision.cap_insufficient is True
    assert infeasible.proposed_split is None

    # Non-finite values, float-overflow decimals, and non-ASCII nonces fail closed.
    with pytest.raises(ValueError, match="finite"):
        assess_hippius_runway(balance_usd=100.0, active_hourly_burn_usd=float("nan"))
    with pytest.raises(HippiusGammaError, match="overflows float"):
        parse_hippius_gamma_balance(
            {
                "hotkey": "5F3sa2TJAWMqDhXG6jhV4N8ko9SxwGy8TpaNS1repo5EYjQX",
                "credited_usd": "1e400",
                "used_usd": "0",
                "remaining_usd": "1e400",
            },
            hotkey="5F3sa2TJAWMqDhXG6jhV4N8ko9SxwGy8TpaNS1repo5EYjQX",
        )
    with pytest.raises(HippiusGammaError, match="ASCII decimal"):
        build_btauth_v1_signing_message(
            method="GET",
            target="/api/billing/credits/balance/",
            body=b"",
            nonce_ns="1763827200²",
            hotkey="5F3sa2TJAWMqDhXG6jhV4N8ko9SxwGy8TpaNS1repo5EYjQX",
        )
    with pytest.raises(HippiusGammaError, match="128 lowercase hex"):
        build_btauth_v1_headers(
            hotkey="5F3sa2TJAWMqDhXG6jhV4N8ko9SxwGy8TpaNS1repo5EYjQX",
            nonce_ns="1763827200000000000",
            signature_hex="0x" + "zz" * 64,
        )
