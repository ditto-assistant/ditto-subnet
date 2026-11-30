"""Tests for dedicated POST /seed lane policy & grant stamping (SN-508)."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from typing import cast
from uuid import UUID

import pytest
from pydantic import ValidationError

from ditto.api_models.inference import InferenceExchangeResponse
from ditto.api_models.inference_concurrency_settings import (
    ADDITIVE_SETTINGS_FIELDS,
    DEFAULT_SEED_COMPLETION_MICROUSD_PER_MTOK,
    DEFAULT_SEED_COST_CEILING_MICROUSD,
    DEFAULT_SEED_MODEL,
    DEFAULT_SEED_PER_TICKET_CONCURRENCY,
    DEFAULT_SEED_PROMPT_MICROUSD_PER_MTOK,
    DEFAULT_SEED_REQUEST_BUDGET,
    DEFAULT_SEED_TOKEN_BUDGET,
    InferenceConcurrencySettings,
    SeedLaneSettings,
)
from ditto.api_server.inference_concurrency_settings import _seed_stamps
from ditto.db.models import InferenceGrant, ValidatorTicket
from ditto.db.queries.inference import _seed_grant_stamps, ledger_cost_microusd
from ditto.tests.api_server.conftest import make_api_server_config


def test_seed_lane_defaults_match_sn508_proposal() -> None:
    settings = InferenceConcurrencySettings()
    lane = settings.seed_lane
    # Ships dark in Part 1 until Part 2's broker wave capability lands.
    assert lane.enabled is False
    assert lane.model == DEFAULT_SEED_MODEL == "z-ai/glm-5.3-flash"
    assert lane.cost_ceiling_microusd == DEFAULT_SEED_COST_CEILING_MICROUSD == 500_000
    assert lane.token_budget == DEFAULT_SEED_TOKEN_BUDGET == 20_000_000
    assert lane.request_budget == DEFAULT_SEED_REQUEST_BUDGET == 4_096
    assert lane.per_ticket_concurrency == DEFAULT_SEED_PER_TICKET_CONCURRENCY == 16
    assert (
        lane.prompt_microusd_per_mtok == DEFAULT_SEED_PROMPT_MICROUSD_PER_MTOK == 52_500
    )
    assert (
        lane.completion_microusd_per_mtok
        == DEFAULT_SEED_COMPLETION_MICROUSD_PER_MTOK
        == 81_500
    )
    assert "seed_lane" in ADDITIVE_SETTINGS_FIELDS


def test_seed_lane_rejects_latest_zero_prices_and_bad_hierarchy() -> None:
    with pytest.raises(ValidationError):
        SeedLaneSettings(enabled=True, model=None)
    with pytest.raises(ValidationError):
        SeedLaneSettings(enabled=True, model="z-ai/glm-flash-latest")
    with pytest.raises(ValidationError):
        SeedLaneSettings(
            enabled=True, prompt_microusd_per_mtok=0, completion_microusd_per_mtok=0
        )
    with pytest.raises(ValidationError):
        SeedLaneSettings(per_ticket_concurrency=100, per_validator_concurrency=64)
    with pytest.raises(ValidationError):
        SeedLaneSettings(
            per_ticket_requests_per_minute=5000,
            per_validator_requests_per_minute=1000,
        )


def test_seed_stamps_and_grant_gating() -> None:
    off_settings = InferenceConcurrencySettings(
        seed_lane=SeedLaneSettings(enabled=False)
    )
    assert _seed_stamps(off_settings)["seed_model"] is None
    on_stamps = _seed_stamps(
        InferenceConcurrencySettings(seed_lane=SeedLaneSettings(enabled=True))
    )
    assert on_stamps["seed_model"] == "z-ai/glm-5.3-flash"
    assert on_stamps["seed_cost_ceiling_microusd"] == 500_000

    cfg = replace(
        make_api_server_config().inference_proxy,
        seed_model=cast(str | None, on_stamps["seed_model"]),
        seed_prompt_microusd_per_mtok=cast(
            int, on_stamps["seed_prompt_microusd_per_mtok"]
        ),
        seed_completion_microusd_per_mtok=cast(
            int, on_stamps["seed_completion_microusd_per_mtok"]
        ),
        seed_cost_ceiling_microusd=cast(int, on_stamps["seed_cost_ceiling_microusd"]),
        seed_request_budget=cast(int, on_stamps["seed_request_budget"]),
        seed_token_budget=cast(int, on_stamps["seed_token_budget"]),
    )
    assert (
        _seed_grant_stamps(
            ValidatorTicket(bench_version=17), cfg, is_model_override=False
        )
        == {}
    )
    assert (
        _seed_grant_stamps(
            ValidatorTicket(bench_version=18), cfg, is_model_override=True
        )
        == {}
    )
    stamped = _seed_grant_stamps(
        ValidatorTicket(bench_version=18), cfg, is_model_override=False
    )
    assert stamped["seed_model"] == "z-ai/glm-5.3-flash"
    assert stamped["seed_cost_ceiling_microusd"] == 500_000
    assert stamped["seed_token_budget"] == 20_000_000
    assert stamped["seed_request_budget"] == 4_096


def test_seed_chat_ledger_cost_uses_max_of_stamped_and_provider() -> None:
    grant = InferenceGrant(
        seed_prompt_microusd_per_mtok=52_500,
        seed_completion_microusd_per_mtok=81_500,
    )
    # Stamped cost wins when higher than provider bill.
    stamped = ledger_cost_microusd(
        grant,
        request_kind="seed_chat",
        prompt_tokens=2_000_000,
        completion_tokens=1_000_000,
        provider_cost_microusd=100_000,
    )
    assert stamped == 2 * 52_500 + 81_500 == 186_500
    # Provider bill wins when upstream ZDR pricing drifts above stamped rates.
    provider_higher = ledger_cost_microusd(
        grant,
        request_kind="seed_chat",
        prompt_tokens=2_000_000,
        completion_tokens=1_000_000,
        provider_cost_microusd=250_000,
    )
    assert provider_higher == 250_000


def test_exchange_response_omits_seed_fields_when_none_or_nonpositive() -> None:
    resp = InferenceExchangeResponse(
        grant_id=UUID("11111111-1111-1111-1111-111111111111"),
        bearer="x" * 40,
        proxy_url="https://platform.example/api/v1/inference/chat/completions",
        expires_at=datetime(2026, 12, 1, tzinfo=UTC),
        generation=1,
    )
    dumped = resp.model_dump(mode="json")
    assert "seed_model" not in dumped
    assert "seed_cost_ceiling_microusd" not in dumped

    # Simulate a legacy row where seed_model is populated but ceiling/budgets are 0.
    legacy_grant = InferenceGrant(
        seed_model="z-ai/glm-5.3-flash",
        seed_cost_ceiling_microusd=0,
        seed_request_budget=0,
        seed_token_budget=20_000_000,
    )
    partial = InferenceExchangeResponse(
        grant_id=UUID("11111111-1111-1111-1111-111111111111"),
        bearer="x" * 40,
        proxy_url="https://platform.example/api/v1/inference/chat/completions",
        expires_at=datetime(2026, 12, 1, tzinfo=UTC),
        generation=1,
        seed_model=legacy_grant.seed_model,
        seed_cost_ceiling_microusd=(
            legacy_grant.seed_cost_ceiling_microusd
            if legacy_grant.seed_model
            and (legacy_grant.seed_cost_ceiling_microusd or 0) > 0
            else None
        ),
        seed_request_budget=(
            legacy_grant.seed_request_budget
            if legacy_grant.seed_model and (legacy_grant.seed_request_budget or 0) > 0
            else None
        ),
        seed_token_budget=(
            legacy_grant.seed_token_budget
            if legacy_grant.seed_model and (legacy_grant.seed_token_budget or 0) > 0
            else None
        ),
    )
    partial_dumped = partial.model_dump(mode="json")
    assert partial_dumped["seed_model"] == "z-ai/glm-5.3-flash"
    assert "seed_cost_ceiling_microusd" not in partial_dumped
    assert "seed_request_budget" not in partial_dumped
    assert partial_dumped["seed_token_budget"] == 20_000_000
