"""Tempo-step simulation of the reserve controller over synthetic demand.

Each step is one SN118 tempo (360 blocks, 72 minutes). Per step:

1. the share in force accrues gamma at the tempo's epoch;
2. video demand draws on the reserve; demand the reserve cannot cover is a
   *shortfall* (EveryFrame would answer HTTP 402);
3. the controller sees only past spend (no look-ahead) and may ask for a new
   share; a human signs it ``sign_latency_tempos`` later, and the chain rate
   limit is enforced.

It compares the controller against the best static share chosen in hindsight
(the smallest grid share with no shortfall), which is the strongest static
baseline there is.
"""

from __future__ import annotations

import math
import random
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Any

from ditto.chain_gamma_route.controller import (
    ControllerInputs,
    ControllerParams,
    UsageSample,
    decide,
    estimate_spend_usd_per_hour,
)

TEMPO_BLOCKS = 360
TEMPO_HOURS = TEMPO_BLOCKS * 12 / 3600
TEMPOS_PER_DAY = round(24 / TEMPO_HOURS)
_EPOCH = datetime(2026, 12, 1, tzinfo=UTC)
MAX_STATIC_BPS = 1_000


@dataclass(frozen=True)
class SimulationResult:
    name: str
    routed_usd: float
    """Total gamma credited: the SN118 emission the route sold."""
    shortfall_usd: float
    min_reserve_usd: float
    max_reserve_usd: float
    final_reserve_usd: float
    changes: int
    max_bps: int
    shares: tuple[int, ...]
    reserves: tuple[float, ...]
    low_watermark_usd: float = 0.0
    high_watermark_usd: float = math.inf

    @property
    def in_band_fraction(self) -> float:
        inside = sum(
            self.low_watermark_usd <= value <= self.high_watermark_usd
            for value in self.reserves
        )
        return inside / len(self.reserves) if self.reserves else 0.0

    def as_row(self) -> dict:
        return {
            "name": self.name,
            "routed_usd": round(self.routed_usd, 2),
            "shortfall_usd": round(self.shortfall_usd, 2),
            "min_reserve_usd": round(self.min_reserve_usd, 2),
            "max_reserve_usd": round(self.max_reserve_usd, 2),
            "final_reserve_usd": round(self.final_reserve_usd, 2),
            "changes": self.changes,
            "max_bps": self.max_bps,
            "in_band_fraction": round(self.in_band_fraction, 3),
        }


def _run(
    name: str,
    demand: Sequence[float],
    *,
    accrual_per_bps_hour: float,
    initial_reserve_usd: float,
    choose: Callable[[int, float, int, list[UsageSample], int | None], int | None],
    sign_latency_tempos: int,
    initial_bps: int = 0,
) -> SimulationResult:
    reserve = initial_reserve_usd
    share = initial_bps
    pending: tuple[int, int] | None = None  # (apply at step, bps)
    last_change_block: int | None = None
    used = 0.0
    samples: list[UsageSample] = []
    routed = shortfall = 0.0
    changes = 0
    shares: list[int] = []
    reserves: list[float] = []
    lo = hi = reserve
    for step, want in enumerate(demand):
        block = (step + 1) * TEMPO_BLOCKS
        if pending is not None and step >= pending[0]:
            if pending[1] != share:
                share = pending[1]
                changes += 1
                last_change_block = block
            pending = None
        credit = share * accrual_per_bps_hour * TEMPO_HOURS
        reserve += credit
        routed += credit
        spent = min(want, reserve)
        shortfall += want - spent
        reserve -= spent
        used += spent
        samples.append(
            UsageSample(at=_EPOCH + timedelta(hours=step * TEMPO_HOURS), used_usd=used)
        )
        lo, hi = min(lo, reserve), max(hi, reserve)
        shares.append(share)
        reserves.append(reserve)
        if pending is None:
            target = choose(block, reserve, share, samples, last_change_block)
            if target is not None and target != share:
                pending = (step + 1 + sign_latency_tempos, target)
    return SimulationResult(
        name=name,
        routed_usd=routed,
        shortfall_usd=shortfall,
        min_reserve_usd=lo,
        max_reserve_usd=hi,
        final_reserve_usd=reserve,
        changes=changes,
        max_bps=max(shares, default=0),
        shares=tuple(shares),
        reserves=tuple(reserves),
    )


def simulate_controller(
    demand: Sequence[float],
    params: ControllerParams,
    *,
    accrual_per_bps_hour: float,
    initial_reserve_usd: float,
    sign_latency_tempos: int = 6,
    chain_rate_limit_blocks: int = TEMPO_BLOCKS,
    name: str = "dynamic",
) -> SimulationResult:
    def choose(block, reserve, share, samples, last_change_block):
        now = samples[-1].at
        decision = decide(
            params,
            ControllerInputs(
                block=block,
                reserve_usd=reserve,
                spend_usd_per_hour=estimate_spend_usd_per_hour(samples, now=now),
                current_bps=share,
                accrual_usd_per_hour_per_bps=accrual_per_bps_hour,
                last_change_block=last_change_block,
                chain_rate_limit_blocks=chain_rate_limit_blocks,
            ),
        )
        return decision.target_bps if decision.would_change else None

    return _run(
        name,
        demand,
        accrual_per_bps_hour=accrual_per_bps_hour,
        initial_reserve_usd=initial_reserve_usd,
        choose=choose,
        sign_latency_tempos=sign_latency_tempos,
    )


def simulate_static(
    demand: Sequence[float],
    bps: int,
    *,
    accrual_per_bps_hour: float,
    initial_reserve_usd: float,
) -> SimulationResult:
    return _run(
        f"static {bps / 100:.2f}%",
        demand,
        accrual_per_bps_hour=accrual_per_bps_hour,
        initial_reserve_usd=initial_reserve_usd,
        choose=lambda *_: None,
        sign_latency_tempos=0,
        initial_bps=bps,
    )


def best_static(
    demand: Sequence[float],
    *,
    accrual_per_bps_hour: float,
    initial_reserve_usd: float,
    floor_usd: float = 0.0,
    step_bps: int = 25,
    max_bps: int = 1_000,
) -> SimulationResult | None:
    """The smallest static share whose reserve never drops below ``floor_usd``.

    Chosen with perfect hindsight of this one trace, so it is a lower bound on
    what any static share can achieve, not something an operator could pick.
    """
    for bps in range(0, max_bps + 1, step_bps):
        result = simulate_static(
            demand,
            bps,
            accrual_per_bps_hour=accrual_per_bps_hour,
            initial_reserve_usd=initial_reserve_usd,
        )
        if result.shortfall_usd <= 1e-9 and result.min_reserve_usd >= floor_usd:
            return result
    return None


# ---------------------------------------------------------------------------
# Synthetic demand traces: USD of EveryFrame spend per tempo.
# ---------------------------------------------------------------------------


def _per_tempo(usd_per_day: float) -> float:
    return usd_per_day / TEMPOS_PER_DAY


def trace_steady(
    days: int = 60, usd_per_day: float = 40.0, seed: int = 1
) -> list[float]:
    rng = random.Random(seed)
    base = _per_tempo(usd_per_day)
    return [base * rng.uniform(0.5, 1.5) for _ in range(days * TEMPOS_PER_DAY)]


def trace_weekly_campaigns(
    days: int = 60,
    quiet_per_day: float = 15.0,
    campaign_per_day: float = 150.0,
    seed: int = 2,
) -> list[float]:
    """Quiet weeks with a two-day demo-video campaign each week."""
    rng = random.Random(seed)
    out = []
    for step in range(days * TEMPOS_PER_DAY):
        day = step // TEMPOS_PER_DAY
        rate = campaign_per_day if day % 7 in (2, 3) else quiet_per_day
        out.append(_per_tempo(rate) * rng.uniform(0.5, 1.5))
    return out


def trace_growth(
    days: int = 60,
    start_per_day: float = 10.0,
    end_per_day: float = 120.0,
    seed: int = 3,
) -> list[float]:
    rng = random.Random(seed)
    total = days * TEMPOS_PER_DAY
    return [
        _per_tempo(start_per_day + (end_per_day - start_per_day) * step / total)
        * rng.uniform(0.5, 1.5)
        for step in range(total)
    ]


def trace_idle_then_spike(
    days: int = 60, spike_day: int = 30, spike_per_day: float = 200.0, seed: int = 4
) -> list[float]:
    """Near-idle, one heavy day, then a modest tail: worst case for a static share."""
    rng = random.Random(seed)
    out = []
    for step in range(days * TEMPOS_PER_DAY):
        day = step // TEMPOS_PER_DAY
        if day == spike_day:
            rate = spike_per_day
        elif day > spike_day:
            rate = 20.0
        else:
            rate = 2.0
        out.append(_per_tempo(rate) * rng.uniform(0.5, 1.5))
    return out


def trace_diurnal(
    days: int = 60, usd_per_day: float = 60.0, seed: int = 5
) -> list[float]:
    """Work-hours demand: most spend in an eight-hour window."""
    rng = random.Random(seed)
    out = []
    for step in range(days * TEMPOS_PER_DAY):
        hour = (step * TEMPO_HOURS) % 24
        weight = 2.6 if 14 <= hour < 22 else 0.2
        out.append(_per_tempo(usd_per_day) * weight * rng.uniform(0.7, 1.3))
    return out


TRACES: dict[str, Callable[[], list[float]]] = {
    "steady": trace_steady,
    "weekly_campaigns": trace_weekly_campaigns,
    "growth": trace_growth,
    "idle_then_spike": trace_idle_then_spike,
    "diurnal": trace_diurnal,
}


def compare_all(
    params: ControllerParams,
    *,
    accrual_per_bps_hour: float,
    initial_reserve_usd: float | None = None,
    sign_latency_tempos: int = 6,
) -> dict:
    """Controller vs static shares on every trace, at the same safety floor.

    * ``static_hindsight``: per trace, the smallest share that keeps the
      reserve at or above the low watermark, chosen knowing the whole trace.
    * ``static_robust``: one share that does that for *every* trace, which is
      what an operator must pick when demand is not known in advance.
    """
    start = (
        params.mid_watermark_usd if initial_reserve_usd is None else initial_reserve_usd
    )
    demands = {name: make() for name, make in TRACES.items()}
    kwargs: dict[str, Any] = {
        "accrual_per_bps_hour": accrual_per_bps_hour,
        "initial_reserve_usd": start,
    }
    hindsight = {
        name: best_static(
            demand,
            floor_usd=params.low_watermark_usd,
            step_bps=params.step_bps,
            **kwargs,
        )
        for name, demand in demands.items()
    }
    robust_bps = max(
        (result.max_bps if result else MAX_STATIC_BPS) for result in hindsight.values()
    )
    band: dict[str, Any] = {
        "low_watermark_usd": params.low_watermark_usd,
        "high_watermark_usd": params.high_watermark_usd,
    }
    rows = []
    for name, demand in demands.items():
        dynamic = simulate_controller(
            demand, params, sign_latency_tempos=sign_latency_tempos, **kwargs
        )
        robust = simulate_static(demand, robust_bps, **kwargs)
        best = hindsight[name]
        rows.append(
            {
                "trace": name,
                "demand_usd": round(math.fsum(demand), 2),
                "dynamic": replace(dynamic, **band).as_row(),
                "static_hindsight": replace(best, **band).as_row() if best else None,
                "static_robust": replace(robust, **band).as_row(),
            }
        )
    return {"robust_static_bps": robust_bps, "rows": rows}


def with_params(params: ControllerParams, **changes) -> ControllerParams:
    return replace(params, **changes)
