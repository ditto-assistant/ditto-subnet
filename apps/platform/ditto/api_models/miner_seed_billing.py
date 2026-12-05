"""Wire models for miner-billed POST /seed controls and cost visibility (SN-508)."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ditto.api_models.inference_concurrency_settings import (
    MAX_SEED_COST_CEILING_MICROUSD,
    MAX_SEED_DAILY_CAP_MICROUSD,
    SeedBillingMode,
)

ONGOING_SEED_SPEND_NOTICE = (
    "Active agents incur POST /seed inference runs not only during initial "
    "3-validator quorum scoring, but also on continual retests and "
    "generator/dueling panel rounds. Set a per-run cap (or $0 to pause paid "
    "seeding) and an optional rolling 24h daily cap to bound ongoing spend."
)

SeedIneligibleReason = Literal[
    "seed_lane_disabled",
    "unlinked",
    "spend_consent_missing",
    "per_run_cap_zero",
    "daily_cap_reached",
]


class MinerSeedBillingRunView(BaseModel):
    """One scoring run's POST /seed inference spend summary."""

    model_config = ConfigDict(extra="ignore")

    grant_id: UUID
    agent_id: UUID
    agent_name: str | None = None
    bench_version: int
    run_kind: str
    seed_model: str
    seed_billing_mode: SeedBillingMode
    seed_requests: int
    seed_prompt_tokens: int
    seed_completion_tokens: int
    seed_cost_microusd: int
    seed_cost_ceiling_microusd: int
    balance_exhausted: bool
    balance_exhausted_at: datetime | None = None
    created_at: datetime


class MinerSeedBillingResponse(BaseModel):
    """Current miner POST /seed billing state, spend controls, and cost history."""

    model_config = ConfigDict(extra="ignore")

    billing_mode: SeedBillingMode
    seed_lane_enabled: bool
    seed_model: str | None = None
    platform_default_per_run_cap_microusd: int
    platform_max_per_run_cap_microusd: int
    linked: bool
    link_source: Literal["hotkey", "coldkey"] | None = None
    ditto_user_id: str | None = None
    ditto_email: str | None = None
    credits_spend_enabled: bool = False
    paid_seeding_eligible: bool = False
    ineligible_reason: SeedIneligibleReason | None = None
    per_run_cap_microusd: int
    daily_cap_microusd: int | None = None
    spent_24h_microusd: int = 0
    spent_30d_microusd: int = 0
    runs_24h: int = 0
    runs_30d: int = 0
    balance_paused: bool = False
    last_balance_exhausted_at: datetime | None = None
    ongoing_spend_notice: str = ONGOING_SEED_SPEND_NOTICE
    recent_runs: list[MinerSeedBillingRunView] = Field(default_factory=list)


class MinerSeedBillingUpdateRequest(BaseModel):
    """Atomic partial or full update of POST /seed caps.

    Omitted fields keep their stored value on the server so concurrent CLI/UI
    updates to different caps cannot clobber each other. Passing
    ``daily_cap_microusd=None`` explicitly clears the daily cap.
    """

    model_config = ConfigDict(extra="ignore")

    per_run_cap_microusd: (
        Annotated[int, Field(ge=0, le=MAX_SEED_COST_CEILING_MICROUSD)] | None
    ) = None
    daily_cap_microusd: (
        Annotated[int, Field(ge=0, le=MAX_SEED_DAILY_CAP_MICROUSD)] | None
    ) = None

    @model_validator(mode="after")
    def _validate_partial_fields(self) -> MinerSeedBillingUpdateRequest:
        if (
            "per_run_cap_microusd" not in self.model_fields_set
            and "daily_cap_microusd" not in self.model_fields_set
        ):
            raise ValueError(
                "at least one of per_run_cap_microusd or daily_cap_microusd is required"
            )
        if (
            "per_run_cap_microusd" in self.model_fields_set
            and self.per_run_cap_microusd is None
        ):
            raise ValueError("per_run_cap_microusd cannot be null")
        return self
