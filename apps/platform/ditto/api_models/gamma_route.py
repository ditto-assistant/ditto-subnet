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

EVERYFRAME_NETUID = 117
EVERYFRAME_SERVICE_HOTKEY = "5G9K4zDrdcAE8F1MaaZNxLGXuhMApR5ENZGTs2wAEhiptHEf"
"""EveryFrame's published SN117 service (``Services(117, ...)``)."""
EVERYFRAME_BALANCE_URL = "https://app.everyframe.studio/api/v1/gamma/balance"

CATHEDRAL_NETUID = 94
CATHEDRAL_SERVICE_HOTKEY = "5FQsFkui1UvS7S7Sf3JAqN9FPCR7RmufSEZTGuVPPN5EDmsN"
"""Cathedral's published SN94 service (``Services(94, ...)``)."""
CATHEDRAL_BALANCE_URL = "https://cathedral.computer/v1/gamma/balance"

GAMMA_ROUTE_CONFIRMATION = "APPLY GAMMA ROUTE SETTINGS"

GammaRouteMode = Literal["off", "dry_run"]
GammaRouteAction = Literal["hold", "would_set", "error"]


class GammaRouteTargetSettings(BaseModel):
    """Per-target reserve policy for any Gamma Integration Standard V1.3 subnet
    (e.g. SN117 EveryFrame, SN94 Cathedral, SN75 Hippius)."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    target_netuid: Annotated[int, Field(ge=1, le=65_535)]
    label: Annotated[str, Field(min_length=1, max_length=64)] = "gamma"
    mode: GammaRouteMode = "off"
    service_hotkey: Annotated[str, Field(min_length=47, max_length=48)]
    balance_url: Annotated[str, Field(pattern=r"^https://")]
    reserve_hotkeys: Annotated[tuple[str, ...], Field(max_length=8)] = ()
    low_watermark_usd: Annotated[float, Field(ge=0, le=1_000_000)] = 150.0
    high_watermark_usd: Annotated[float, Field(gt=0, le=1_000_000)] = 600.0
    horizon_hours: Annotated[float, Field(gt=0, le=24 * 60)] = 72.0
    cap_bps: Annotated[int, Field(ge=0, le=1_000)] = 500
    step_bps: Annotated[int, Field(ge=1, le=1_000)] = 25
    min_change_blocks: Annotated[int, Field(ge=360, le=216_000)] = 7_200
    conversion_efficiency: Annotated[float, Field(gt=0, le=1)] = 0.95
    emergency_stop: bool = False

    @model_validator(mode="after")
    def _coherent(self) -> GammaRouteTargetSettings:
        if self.low_watermark_usd >= self.high_watermark_usd:
            raise ValueError("low_watermark_usd must be below high_watermark_usd")
        if self.cap_bps % self.step_bps:
            raise ValueError("step_bps must divide cap_bps")
        return self


def cathedral_default_target_settings(
    *,
    mode: GammaRouteMode = "off",
    reserve_hotkeys: tuple[str, ...] = (),
) -> GammaRouteTargetSettings:
    """SN118 -> SN94 (Cathedral) policy preset: $100-$300 watermark, 100 bps cap."""
    return GammaRouteTargetSettings(
        target_netuid=CATHEDRAL_NETUID,
        label="cathedral",
        mode=mode,
        service_hotkey=CATHEDRAL_SERVICE_HOTKEY,
        balance_url=CATHEDRAL_BALANCE_URL,
        reserve_hotkeys=reserve_hotkeys,
        low_watermark_usd=100.0,
        high_watermark_usd=300.0,
        horizon_hours=72.0,
        cap_bps=100,
        step_bps=25,
        min_change_blocks=7_200,
        conversion_efficiency=0.95,
        emergency_stop=False,
    )


class GammaRouteSettings(BaseModel):
    """The complete controller policy stored per revision.

    Supports both legacy single-target SN117 fields and an explicit
    multi-target ``targets`` tuple (e.g. SN117 + SN94 + SN75) bounded by
    ``max_total_gamma_bps`` (combined cap across all Gamma targets).
    """

    model_config = ConfigDict(extra="ignore", frozen=True)

    mode: GammaRouteMode = "off"
    """``off`` reads nothing. ``dry_run`` reads chain and service balance state
    each interval and records what it would sign. Neither can change the chain."""
    target_netuid: Annotated[int, Field(ge=1, le=65_535)] = EVERYFRAME_NETUID
    service_hotkey: Annotated[str, Field(min_length=47, max_length=48)] = (
        EVERYFRAME_SERVICE_HOTKEY
    )
    balance_url: Annotated[str, Field(pattern=r"^https://")] = EVERYFRAME_BALANCE_URL
    reserve_hotkeys: Annotated[tuple[str, ...], Field(max_length=8)] = ()
    """Extra hotkeys whose chain deposit and service credit count as reserve.
    The SN118 owner hotkey is always counted: conversion credits it."""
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
    max_total_gamma_bps: Annotated[int, Field(ge=0, le=1_000)] = 1_000
    """Combined cap across all SN118 Gamma targets (SN117 + SN94 + SN75 <= 10%)."""
    targets: Annotated[tuple[GammaRouteTargetSettings, ...], Field(max_length=16)] = ()
    """Optional multi-target policies. When empty, the top-level fields define
    the sole target (full backwards compatibility with SN117 revisions)."""

    def effective_targets(self) -> tuple[GammaRouteTargetSettings, ...]:
        """Return the normalized per-target policies to evaluate."""
        if self.targets:
            return self.targets
        label = (
            "everyframe"
            if self.target_netuid == EVERYFRAME_NETUID
            else "cathedral"
            if self.target_netuid == CATHEDRAL_NETUID
            else f"sn{self.target_netuid}"
        )
        return (
            GammaRouteTargetSettings(
                target_netuid=self.target_netuid,
                label=label,
                mode=self.mode,
                service_hotkey=self.service_hotkey,
                balance_url=self.balance_url,
                reserve_hotkeys=self.reserve_hotkeys,
                low_watermark_usd=self.low_watermark_usd,
                high_watermark_usd=self.high_watermark_usd,
                horizon_hours=self.horizon_hours,
                cap_bps=self.cap_bps,
                step_bps=self.step_bps,
                min_change_blocks=self.min_change_blocks,
                conversion_efficiency=self.conversion_efficiency,
                emergency_stop=self.emergency_stop,
            ),
        )

    @model_validator(mode="after")
    def _coherent(self) -> GammaRouteSettings:
        if self.low_watermark_usd >= self.high_watermark_usd:
            raise ValueError("low_watermark_usd must be below high_watermark_usd")
        if self.cap_bps % self.step_bps:
            raise ValueError("step_bps must divide cap_bps")
        if self.targets:
            seen: set[int] = set()
            for target in self.targets:
                if target.target_netuid in seen:
                    raise ValueError(
                        f"duplicate target_netuid {target.target_netuid} in targets"
                    )
                seen.add(target.target_netuid)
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
    target_netuid: int | None = None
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
