from __future__ import annotations

import argparse
from datetime import UTC, datetime
from unittest.mock import MagicMock, patch
from uuid import uuid4

from ditto.api_models.miner_seed_billing import (
    MinerSeedBillingResponse,
    MinerSeedBillingRunView,
    MinerSeedBillingUpdateRequest,
)
from ditto.miner_cli.commands.seed_billing import run

SESSION = {
    "token": "ditto_ms_abc",
    "hotkey": "5GrwvaEF5zXb26Fz9rcQpDWS57CtERHpNehXCPcNoHGKutQY",
    "scopes": ["read", "profile"],
}


def _args(**overrides: object) -> argparse.Namespace:
    base: dict[str, object] = {
        "seed_billing_command": "status",
        "per_run_cap": None,
        "daily_cap": None,
        "clear_daily_cap": False,
        "json": False,
        "network": "local",
        "chain_endpoint": None,
        "verbose": False,
    }
    base.update(overrides)
    return argparse.Namespace(**base)


def _response(**overrides: object) -> MinerSeedBillingResponse:
    now = datetime(2026, 12, 5, 1, 0, tzinfo=UTC)
    base: dict[str, object] = {
        "billing_mode": "miner_ditto_balance",
        "seed_lane_enabled": True,
        "seed_model": "z-ai/glm-5.3-flash",
        "platform_default_per_run_cap_microusd": 500_000,
        "platform_max_per_run_cap_microusd": 500_000,
        "linked": True,
        "link_source": "hotkey",
        "ditto_user_id": "ditto-user-1",
        "ditto_email": "miner@example.com",
        "credits_spend_enabled": True,
        "paid_seeding_eligible": True,
        "per_run_cap_microusd": 500_000,
        "daily_cap_microusd": 2_000_000,
        "spent_24h_microusd": 120_000,
        "spent_30d_microusd": 450_000,
        "runs_24h": 2,
        "runs_30d": 6,
        "balance_paused": True,
        "last_balance_exhausted_at": now,
        "recent_runs": [
            MinerSeedBillingRunView(
                grant_id=uuid4(),
                agent_id=uuid4(),
                agent_name="seed-hero",
                bench_version=18,
                run_kind="continual_retest",
                seed_model="z-ai/glm-5.3-flash",
                seed_billing_mode="miner_ditto_balance",
                seed_requests=10,
                seed_prompt_tokens=50_000,
                seed_completion_tokens=10_000,
                seed_cost_microusd=60_000,
                seed_cost_ceiling_microusd=500_000,
                balance_exhausted=True,
                balance_exhausted_at=now,
                created_at=now,
            )
        ],
    }
    base.update(overrides)
    return MinerSeedBillingResponse(**base)  # type: ignore[arg-type]


def test_seed_billing_status_prints_402_warning_and_recent_runs(capsys) -> None:
    client = MagicMock()
    client.__enter__.return_value = client
    client.get_seed_billing.return_value = _response()
    with (
        patch(
            "ditto.miner_cli.commands.seed_billing.load_miner_session",
            return_value=SESSION,
        ),
        patch("ditto.miner_cli.commands.seed_billing.ApiClient", return_value=client),
    ):
        assert run(_args()) == 0
    out = capsys.readouterr().out
    assert "miner Ditto credits" in out
    assert "HTTP 402" in out
    assert "seed-hero" in out
    assert "continual_retest" in out


def test_seed_billing_set_updates_per_run_and_daily_caps() -> None:
    client = MagicMock()
    client.__enter__.return_value = client
    client.get_seed_billing.return_value = _response()
    client.update_seed_billing.return_value = _response(
        per_run_cap_microusd=250_000, daily_cap_microusd=3_000_000, balance_paused=False
    )
    with (
        patch(
            "ditto.miner_cli.commands.seed_billing.load_miner_session",
            return_value=SESSION,
        ),
        patch("ditto.miner_cli.commands.seed_billing.ApiClient", return_value=client),
    ):
        assert (
            run(_args(seed_billing_command="set", per_run_cap=0.25, daily_cap=3.0)) == 0
        )
    client.update_seed_billing.assert_called_once_with(
        token="ditto_ms_abc",
        body=MinerSeedBillingUpdateRequest(
            per_run_cap_microusd=250_000, daily_cap_microusd=3_000_000
        ),
    )


def test_seed_billing_set_clear_daily_cap() -> None:
    client = MagicMock()
    client.__enter__.return_value = client
    client.get_seed_billing.return_value = _response(per_run_cap_microusd=400_000)
    client.update_seed_billing.return_value = _response(
        per_run_cap_microusd=400_000, daily_cap_microusd=None
    )
    with (
        patch(
            "ditto.miner_cli.commands.seed_billing.load_miner_session",
            return_value=SESSION,
        ),
        patch("ditto.miner_cli.commands.seed_billing.ApiClient", return_value=client),
    ):
        assert run(_args(seed_billing_command="set", clear_daily_cap=True)) == 0
    client.update_seed_billing.assert_called_once_with(
        token="ditto_ms_abc",
        body=MinerSeedBillingUpdateRequest(
            per_run_cap_microusd=400_000, daily_cap_microusd=None
        ),
    )
