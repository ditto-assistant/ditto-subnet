"""Read-only inference demand monitor and owner-share simulation. See docs."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import sys
from dataclasses import asdict
from datetime import UTC, datetime, timedelta

from .controller import ControllerInputs, ControllerParams, decide
from .ephemeris import HOURS, WEEK, Forecast, Predict, forecast, parse, payload
from .split import EmissionSplit, bps_to_parts, parts_to_bps, route_split


def amount(value: float) -> float:
    if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
        raise ValueError("expected a finite nonnegative amount")
    return float(value)


def integer(value: int) -> int:
    if type(value) is not int or value < 0:
        raise ValueError("expected a nonnegative integer")
    return value


def baseline(history: list[float], _cutoff: str) -> Forecast:
    days = sorted(sum(history[i : i + HOURS]) for i in range(0, WEEK, HOURS))
    return Forecast("trailing_week", days[3], days[-1])


def simulate(
    data: dict,
    predict: Predict = baseline,
    *,
    replay: bool = False,
    now: datetime | None = None,
) -> dict:
    """One current observation or a walk-forward daily replay from day eight."""
    start = datetime.fromisoformat(data["start_utc"])
    if start.tzinfo != UTC or start.minute or start.second or start.microsecond:
        raise ValueError("start must be a UTC hour")
    if not isinstance(data["hourly_usd"], list):
        raise ValueError("expected dense hourly values")
    history = [amount(x) for x in data["hourly_usd"]]
    end = start + timedelta(hours=len(history))
    clock = (now or datetime.now(UTC)).replace(minute=0, second=0, microsecond=0)
    if len(history) < WEEK or end > clock or (not replay and end != clock):
        raise ValueError("need 168+ completed hours through the current UTC hour")
    if replay and (len(history) <= WEEK or len(history) % HOURS):
        raise ValueError("replay needs at least eight complete days")

    split = EmissionSplit.from_chain(
        [integer(x) for x in data["weights"]],
        [(integer(k), integer(v)) for k, v in data["gamma"]],
    )
    split.validate()
    floor = bps_to_parts(integer(data["owner_floor_bps"]))
    routes = data["routes"]
    if not routes or set(routes) - {"28", "53"}:
        raise ValueError("expected SN28 or SN53")
    if sum(integer(r["traffic_bps"]) for r in routes.values()) != 10000:
        raise ValueError("apportion demand exactly once")
    reserves = {}
    room = split.owner - floor
    for key, r in routes.items():
        if r["eligible"] is not True:
            raise ValueError("route eligibility not confirmed")
        cap = integer(r["cap_bps"])
        if cap > 1000 or amount(r["usd_per_bps_day"]) <= 0:
            raise ValueError("invalid route cap or conversion")
        if amount(r["usd_per_gamma"]) <= 0:
            raise ValueError("invalid credit multiplier")
        room += split.gamma_parts(int(key)) - bps_to_parts(cap)
        reserves[key] = (
            amount(r["credit_usd"]) + amount(r["gamma"]) * r["usd_per_gamma"]
        )
    if room < 0 or split.owner < floor:
        raise ValueError("combined route caps would breach owner floor")

    rows = []
    offsets = range(WEEK, len(history), HOURS) if replay else [len(history)]
    for i in offsets:
        past = history[i - WEEK : i]
        cutoff = (start + timedelta(hours=i)).isoformat()
        prediction = predict(past, cutoff)
        actual = sum(history[i : i + HOURS]) if replay else None
        naive = baseline(past, cutoff)
        detail: dict[str, dict] = {}
        for key, r in routes.items():
            share = r["traffic_bps"] / 10000
            demand = prediction.median_usd * share
            current = parts_to_bps(split.gamma_parts(int(key)))
            rate = r["usd_per_bps_day"]
            # Replenish toward three days over the next day. The high
            # watermark also turns an idle route off once it holds credit.
            signal = max(demand, 0.01)
            decision = decide(
                ControllerParams(
                    low_watermark_usd=2 * signal,
                    high_watermark_usd=4 * signal,
                    cap_bps=r["cap_bps"],
                    step_bps=1,
                    horizon_hours=HOURS,
                    emergency_stop=demand == 0,
                ),
                ControllerInputs(
                    block=i * 300,
                    reserve_usd=reserves[key],
                    spend_usd_per_hour=demand / HOURS,
                    current_bps=current,
                    accrual_usd_per_hour_per_bps=rate / HOURS,
                ),
            )
            target = decision.target_bps
            available = reserves[key] + target * rate
            detail[key] = {
                "current_bps": current,
                "target_bps": target,
                "reserve_usd": reserves[key],
                "reserve_hours": reserves[key] * HOURS / demand if demand else None,
                "forecast_gap_usd": max(0.0, demand - available),
                "reasons": decision.reasons,
                "cap_insufficient": decision.cap_insufficient,
                "stress_gap_usd": max(0.0, prediction.stress_usd * share - available),
                "estimated_daily_credit_usd": target * rate,
            }
        # Release surplus before adding to any other route.
        for key in sorted(
            routes, key=lambda k: detail[k]["target_bps"] - detail[k]["current_bps"]
        ):
            target = detail[key]["target_bps"]
            if target != detail[key]["current_bps"] or (
                target == 0 and split.gamma_parts(int(key))
            ):
                split = route_split(split, target=int(key), share_bps=target)
            if split.owner < floor:
                raise ValueError("owner floor breached")
            if actual is not None:
                # Replay only AFTER forecasting. Credit accrues at hour end.
                fallback = 0.0
                for usage in history[i : i + HOURS]:
                    balance = reserves[key] - usage * routes[key]["traffic_bps"] / 10000
                    fallback += max(0.0, -balance)
                    reserves[key] = (
                        max(0.0, balance)
                        + target * routes[key]["usd_per_bps_day"] / HOURS
                    )
                detail[key].update(fallback_usd=fallback, end_usd=reserves[key])
        rows.append(
            {
                "cutoff": cutoff,
                "last_day_usd": sum(past[-HOURS:]),
                "forecast": asdict(prediction),
                "baseline_usd": naive.median_usd,
                "actual_usd": actual,
                "routes": detail,
                "owner_bps": parts_to_bps(split.owner),
            }
        )
    return {"simulation_only": True, "days": rows}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--replay", action="store_true")
    auth = parser.add_mutually_exclusive_group()
    auth.add_argument("--sn91", action="store_true", help="paid API key forecast")
    auth.add_argument("--gamma-signer", help="paid SN91 forecast via signer executable")
    auth.add_argument(
        "--recorded", action="store_true", help="replay saved SN91 responses"
    )
    args = parser.parse_args()
    if args.replay and (args.sn91 or args.gamma_signer):
        parser.error("paid requests are limited to one current forecast")

    recordings: dict = {}

    def predict(history: list[float], cutoff: str) -> Forecast:
        if args.recorded:
            entry = data["recordings"][cutoff]
            if entry["sha256"] != hashlib.sha256(payload(history)).hexdigest():
                raise ValueError("forecast history mismatch")
            return parse(entry["response"])
        return forecast(
            history, cutoff=cutoff, signer=args.gamma_signer, recordings=recordings
        )

    try:
        data = json.load(sys.stdin)
        result = simulate(
            data,
            predict if args.sn91 or args.gamma_signer or args.recorded else baseline,
            replay=args.replay,
        )
        if recordings:
            result["recordings"] = recordings
        print(json.dumps(result, allow_nan=False))
    except Exception as exc:
        # Do not echo credentials, input, signer output or a remote response.
        sys.exit(
            f"No allocation proposed ({type(exc).__name__}). Check data and provider."
        )


if __name__ == "__main__":
    main()
