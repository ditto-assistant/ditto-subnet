"""Reserve controller: the SN118 -> SN117 gamma share that keeps video paid for.

Pure functions over plain values. No I/O, clock or randomness, so the same
inputs always give the same decision and the simulation in
:mod:`ditto.chain_gamma_route.simulation` exercises exactly this code.

The rule, in USD (1 gamma = 1 USD):

* ``reserve`` is what Ditto can still spend at EveryFrame: unspent SN117 gamma
  in the deposits we read plus EveryFrame's ``remaining_usd`` credit.
* ``forecast = reserve + (accrual(current share) - spend) * horizon``.
* Emergency stop, or a reserve at or above the high watermark: route 0%.
* Forecast below the low watermark: raise the share to the smallest step that
  brings the forecast back to the middle of the band (capped).
* Forecast above the high watermark with a share in force: lower the share to
  the smallest step that still reaches the middle of the band.
* Otherwise hold. The band between the watermarks plus a whole-step
  quantization is the hysteresis; a change also waits for the policy minimum
  interval and the chain's own rate limit.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Literal

from ditto.chain_gamma_route.split import MAX_GAMMA_SHARE_BPS

BLOCK_SECONDS = 12
BLOCKS_PER_HOUR = 3600 // BLOCK_SECONDS

Action = Literal["hold", "set"]


@dataclass(frozen=True)
class ControllerParams:
    """Operator policy. Defaults are deliberately conservative; see the design doc."""

    low_watermark_usd: float = 150.0
    high_watermark_usd: float = 600.0
    horizon_hours: float = 72.0
    cap_bps: int = 500
    """Upper bound on the share. The chain allows at most 1000 (10%)."""
    step_bps: int = 25
    """Share granularity. Shares are multiples of this; smaller moves are noise."""
    min_change_blocks: int = 7_200
    """Policy floor between changes (~1 day). The chain floor is separate."""
    emergency_stop: bool = False

    def __post_init__(self) -> None:
        if not 0 <= self.low_watermark_usd < self.high_watermark_usd:
            raise ValueError("need 0 <= low_watermark_usd < high_watermark_usd")
        if self.horizon_hours <= 0:
            raise ValueError("horizon_hours must be positive")
        if not 0 <= self.cap_bps <= MAX_GAMMA_SHARE_BPS:
            raise ValueError(f"cap_bps must be within 0..{MAX_GAMMA_SHARE_BPS}")
        if self.step_bps <= 0 or self.cap_bps % self.step_bps:
            raise ValueError("step_bps must be positive and divide cap_bps")
        if self.min_change_blocks < 0:
            raise ValueError("min_change_blocks must be non-negative")

    @property
    def mid_watermark_usd(self) -> float:
        return (self.low_watermark_usd + self.high_watermark_usd) / 2


@dataclass(frozen=True)
class ControllerInputs:
    block: int
    reserve_usd: float
    spend_usd_per_hour: float | None
    """``None`` means no usable spend evidence yet (too few samples or a
    counter reset): the controller holds rather than assume zero demand."""
    current_bps: int
    accrual_usd_per_hour_per_bps: float
    """Gamma credited per hour for each basis point of share. Zero or negative
    means the conversion is not observable now (no price), so only reductions
    are possible."""
    last_change_block: int | None = None
    """Block of the owner's last emission-weights change (chain rate limit key)."""
    chain_rate_limit_blocks: int = 360
    """``SubnetEmissionWeightsRateLimit`` read from chain."""


@dataclass(frozen=True)
class Decision:
    action: Action
    current_bps: int
    target_bps: int
    """The share the controller wants now (equals ``current_bps`` on hold)."""
    desired_bps: int
    """The share before the interval gate; differs from target on a deferred change."""
    forecast_usd: float | None
    """Reserve after ``horizon_hours`` at the current share and spend rate;
    ``None`` while spend is unknown."""
    reasons: tuple[str, ...] = field(default_factory=tuple)
    earliest_change_block: int | None = None
    """When a deferred change may first be signed (policy and chain floors)."""
    cap_insufficient: bool = False
    """Even the cap cannot reach the low watermark within the horizon."""

    @property
    def would_change(self) -> bool:
        return self.action == "set" and self.target_bps != self.current_bps


def _round_up(bps: float, step: int) -> int:
    return int(math.ceil(max(bps, 0.0) / step - 1e-9)) * step


def _required_bps(
    params: ControllerParams, inputs: ControllerInputs, spend: float
) -> tuple[int, bool]:
    """Smallest step-aligned share whose forecast reaches the band middle."""
    a = inputs.accrual_usd_per_hour_per_bps
    need_per_hour = (
        params.mid_watermark_usd - inputs.reserve_usd
    ) / params.horizon_hours + spend
    if need_per_hour <= 0:
        return 0, False
    if a <= 0:
        return params.cap_bps, True
    raw = _round_up(need_per_hour / a, params.step_bps)
    return min(raw, params.cap_bps), raw > params.cap_bps


def decide(params: ControllerParams, inputs: ControllerInputs) -> Decision:
    current = inputs.current_bps
    a = max(inputs.accrual_usd_per_hour_per_bps, 0.0)
    spend = inputs.spend_usd_per_hour
    forecast = (
        None
        if spend is None
        else inputs.reserve_usd + (a * current - spend) * params.horizon_hours
    )
    reasons: list[str] = []
    cap_insufficient = False
    urgent = False

    if params.emergency_stop:
        desired = 0
        reasons.append("emergency_stop")
        urgent = True
    elif inputs.reserve_usd >= params.high_watermark_usd:
        desired = 0
        reasons.append("reserve_at_or_above_high_watermark")
    elif spend is None or forecast is None:
        # No evidence of demand is not evidence of zero demand.
        desired = current
        reasons.append("spend_unknown")
    elif forecast < params.low_watermark_usd:
        desired, cap_insufficient = _required_bps(params, inputs, spend)
        desired = max(desired, current) if current <= params.cap_bps else desired
        reasons.append("forecast_below_low_watermark")
        if inputs.reserve_usd < params.low_watermark_usd:
            reasons.append("reserve_below_low_watermark")
            urgent = True
        if cap_insufficient:
            reasons.append("cap_insufficient")
    elif forecast > params.high_watermark_usd and current > 0:
        required, cap_insufficient = _required_bps(params, inputs, spend)
        desired = min(required, current)
        reasons.append("forecast_above_high_watermark")
        if cap_insufficient:
            reasons.append("cap_insufficient")
    else:
        desired = current
        reasons.append("within_band")

    if current > params.cap_bps and not params.emergency_stop:
        # An operator lowered the cap below what is in force.
        desired = min(desired, params.cap_bps)
        reasons.append("above_cap")
        if spend is not None and _required_bps(params, inputs, spend)[1]:
            cap_insufficient = True
            if "cap_insufficient" not in reasons:
                reasons.append("cap_insufficient")

    if abs(desired - current) < params.step_bps and desired != 0:
        desired = current
    if desired == current:
        return Decision(
            action="hold",
            current_bps=current,
            target_bps=current,
            desired_bps=desired,
            forecast_usd=forecast,
            reasons=tuple(reasons),
            cap_insufficient=cap_insufficient,
        )

    # A share above the policy cap, an emergency stop and a starving reserve
    # wait only for the chain; everything else also waits the policy interval.
    floor = inputs.chain_rate_limit_blocks
    if not urgent and "above_cap" not in reasons:
        floor = max(floor, params.min_change_blocks)
    earliest = None
    if inputs.last_change_block is not None and inputs.last_change_block > 0:
        earliest = inputs.last_change_block + floor
    if earliest is not None and inputs.block < earliest:
        reasons.append("waiting_for_change_interval")
        return Decision(
            action="hold",
            current_bps=current,
            target_bps=current,
            desired_bps=desired,
            forecast_usd=forecast,
            reasons=tuple(reasons),
            earliest_change_block=earliest,
            cap_insufficient=cap_insufficient,
        )
    return Decision(
        action="set",
        current_bps=current,
        target_bps=desired,
        desired_bps=desired,
        forecast_usd=forecast,
        reasons=tuple(reasons),
        earliest_change_block=earliest,
        cap_insufficient=cap_insufficient,
    )


@dataclass(frozen=True)
class UsageSample:
    """Cumulative USD spent at EveryFrame (``used_usd``) at a point in time."""

    at: datetime
    used_usd: float


def _window_rate(
    samples: Sequence[UsageSample], now: datetime, hours: float
) -> float | None:
    """Spend rate over the window, or ``None`` without usable evidence.

    A counter that goes backwards (an account reset) starts a new series: only
    samples after the last reset count.
    """
    start = now - timedelta(hours=hours)
    inside = [sample for sample in samples if start <= sample.at <= now]
    for index in range(len(inside) - 1, 0, -1):
        if inside[index].used_usd < inside[index - 1].used_usd:
            inside = inside[index:]
            break
    if len(inside) < 2:
        return None
    first, last = inside[0], inside[-1]
    elapsed = (last.at - first.at).total_seconds() / 3600
    if elapsed <= 0:
        return None
    return (last.used_usd - first.used_usd) / elapsed


def estimate_spend_usd_per_hour(
    samples: Sequence[UsageSample],
    *,
    now: datetime,
    short_hours: float = 24.0,
    long_hours: float = 168.0,
) -> float | None:
    """The larger of the recent and the weekly spend rate.

    Taking the maximum makes the controller react to a burst within a day while
    a quiet day does not erase a week of demand. ``None`` when neither window
    has two samples after the last counter reset.
    """
    ordered = sorted(samples, key=lambda sample: sample.at)
    rates = [
        rate
        for rate in (
            _window_rate(ordered, now, short_hours),
            _window_rate(ordered, now, long_hours),
        )
        if rate is not None
    ]
    return max(rates) if rates else None


def accrual_usd_per_hour_per_bps(
    *,
    alpha_out_per_block: float,
    alpha_price_tao: float,
    tao_usd: float,
    conversion_efficiency: float = 0.95,
) -> float:
    """Gamma (USD) credited per hour for each basis point of gamma share.

    ``alpha_out_per_block`` is ``SubnetAlphaOutEmission`` in alpha, the price
    is SN118's spot TAO per alpha, and ``tao_usd`` the chain's TAO/USD feed.
    The efficiency covers the conversion's two pool trades (each bounded at 2%
    slippage), swap fees, and the target's gamma mark (the lower of SN117's
    gamma price and spot). It is an estimate; the collector also records what
    the chain actually credited so the operator can recalibrate it.
    """
    if min(alpha_out_per_block, alpha_price_tao, tao_usd, conversion_efficiency) <= 0:
        return 0.0
    usd_per_hour = alpha_out_per_block * BLOCKS_PER_HOUR * alpha_price_tao * tao_usd
    return usd_per_hour * conversion_efficiency / 10_000
