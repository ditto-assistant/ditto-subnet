"""Wire models for the SN118 -> SN117 (EveryFrame) gamma-route controller.

The controller decides how much SN118 emission to route into SN117 gamma so
Ditto's EveryFrame video spend stays funded without overpaying. Platform only
observes and records: ``mode`` is ``off`` or ``dry_run``. There is no apply
mode, because Platform holds no key; a ``would_set`` decision carries an
unsigned signing request that a human signs (see
``docs/design/sn117-gamma-route.md``).
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

EVERYFRAME_SERVICE_HOTKEY = "5G9K4zDrdcAE8F1MaaZNxLGXuhMApR5ENZGTs2wAEhiptHEf"
"""EveryFrame's published SN117 service (``Services(117, ...)``)."""
EVERYFRAME_BALANCE_URL = "https://app.everyframe.studio/api/v1/gamma/balance"
GAMMA_ROUTE_CONFIRMATION = "APPLY GAMMA ROUTE SETTINGS"

GammaRouteMode = Literal["off", "dry_run"]
GammaRouteAction = Literal["hold", "would_set", "error"]


class GammaRouteSettings(BaseModel):
    """The complete controller policy stored per revision."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    mode: GammaRouteMode = "off"
    """``off`` reads nothing. ``dry_run`` reads chain and EveryFrame state each
    interval and records what it would sign. Neither can change the chain."""
    target_netuid: Annotated[int, Field(ge=1, le=65_535)] = 117
    service_hotkey: Annotated[str, Field(min_length=47, max_length=48)] = (
        EVERYFRAME_SERVICE_HOTKEY
    )
    balance_url: Annotated[str, Field(pattern=r"^https://")] = EVERYFRAME_BALANCE_URL
    reserve_hotkeys: Annotated[tuple[str, ...], Field(max_length=8)] = ()
    """Extra hotkeys whose SN117 deposit and EveryFrame credit count as
    reserve. The SN118 owner hotkey is always counted: conversion credits it."""
    low_watermark_usd: Annotated[float, Field(ge=0, le=1_000_000)] = 150.0
    high_watermark_usd: Annotated[float, Field(gt=0, le=1_000_000)] = 600.0
    horizon_hours: Annotated[float, Field(gt=0, le=24 * 60)] = 72.0
    cap_bps: Annotated[int, Field(ge=0, le=1_000)] = 500
    step_bps: Annotated[int, Field(ge=1, le=1_000)] = 25
    min_change_blocks: Annotated[int, Field(ge=360, le=216_000)] = 7_200
    conversion_efficiency: Annotated[float, Field(gt=0, le=1)] = 0.95
    interval_seconds: Annotated[int, Field(ge=60, le=86_400)] = 900
    emergency_stop: bool = False
    """Target 0% now, waiting only for the chain rate limit. Signing is still
    a human act: the stop is a recorded request, not a transaction."""

    @model_validator(mode="after")
    def _coherent(self) -> GammaRouteSettings:
        if self.low_watermark_usd >= self.high_watermark_usd:
            raise ValueError("low_watermark_usd must be below high_watermark_usd")
        if self.cap_bps % self.step_bps:
            raise ValueError("step_bps must divide cap_bps")
        return self


class GammaRouteSettingsRevision(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    revision: int
    parent_revision: int
    settings: GammaRouteSettings
    reason: str
    actor: str
    created_at: datetime
    checksum: str


class AdminGammaRouteSettingsRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    expected_revision: Annotated[int, Field(ge=0)]
    settings: GammaRouteSettings
    reason: Annotated[str, Field(min_length=8)]
    actor: Annotated[str, Field(min_length=1, max_length=120)] = "admin_api"
    confirmation: str


class GammaRouteDecisionRecord(BaseModel):
    """One audited controller evaluation (append-only)."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    id: int
    created_at: datetime
    settings_revision: int
    mode: GammaRouteMode
    action: GammaRouteAction
    block_number: int | None
    block_hash: str | None
    spec_version: int | None
    current_bps: int | None
    target_bps: int | None
    desired_bps: int | None
    reasons: list[str]
    reserve_usd: float | None
    chain_reserve_usd: float | None
    everyframe_remaining_usd: float | None
    everyframe_used_usd: float | None
    spend_usd_per_hour: float | None
    accrual_usd_per_hour_per_bps: float | None
    forecast_usd: float | None
    earliest_change_block: int | None
    signing_request: dict | None
    """Unsigned ``sudo_set_subnet_emission_weights_v2`` call, ``digest`` and
    preconditions; present only on ``would_set``."""
    evidence: dict
    error: str | None


class GammaRouteLoopStatus(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    running: bool
    state: str
    last_run_at: datetime | None
    last_error: str | None


class AdminGammaRouteResponse(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    current: list[GammaRouteSettingsRevision]
    history: list[GammaRouteSettingsRevision]
    default: GammaRouteSettings
    effective: GammaRouteSettings
    source: Literal["revision", "default"]
    apply_path: Literal["none"] = "none"
    """No signer is wired; a human signs ``would_set`` requests."""
    loop: GammaRouteLoopStatus
    decisions: list[GammaRouteDecisionRecord]
