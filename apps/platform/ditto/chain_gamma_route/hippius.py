"""Hippius (SN75) Gamma balance reader, btauth/1 signer, and 24h compute runway guard.

Follows Bittensor Gamma Integration Standard V1.3 as published by Hippius
(``docs.hippius.com/use/pay-with-gamma`` and ``docs.hippius.com/use/compute/billing``):

* Target subnet: ``netuid = 75`` (Hippius).
* Service hotkey: ``5G1Qj93Fy22grpiGKq6BEvqqmS2HVRs3jaEdMhq9absQzs6g``.
* Balance URL: ``GET https://api.hippius.com/api/billing/gamma/balance?hotkey=<ss58>``.
* Compute 24h balance rule: Hippius refuses any new VM / database / public IP /
  resize launch if the account balance cannot cover 24 hours of active plus
  pending compute.

Dry-run / config-gated only: this module computes decisions and candidate
:class:`EmissionSplit` proposals without signing or broadcasting Finney
coldkey extrinsics. It composes cleanly with other Gamma targets (e.g., SN117
EveryFrame or SN94 Cathedral) via :func:`ditto.chain_gamma_route.split.route_split`.
"""

from __future__ import annotations

import hashlib
import math
from dataclasses import dataclass, replace
from decimal import Decimal, InvalidOperation
from typing import Any, Literal

from ditto.chain_gamma_route.controller import (
    ControllerInputs,
    ControllerParams,
    Decision,
    decide,
)
from ditto.chain_gamma_route.split import EmissionSplit, SplitError, route_split

HIPPIUS_NETUID = 75
HIPPIUS_SERVICE_HOTKEY = "5G1Qj93Fy22grpiGKq6BEvqqmS2HVRs3jaEdMhq9absQzs6g"
HIPPIUS_GAMMA_BALANCE_URL = "https://api.hippius.com/api/billing/gamma/balance"
HIPPIUS_DEFAULT_CAP_BPS = 100
"""1.0% of SN118 emission (owner-approved ceiling for SN75 Hippius compute)."""

HIPPIUS_RUNWAY_HARD_FLOOR_HOURS = 24.0
"""Hippius refuses new VM/DB launches below 24h of covered compute balance."""

HIPPIUS_RUNWAY_WARN_HOURS = 72.0
RunwayAlertLevel = Literal["unknown", "idle", "ok", "warn_72h", "critical_24h"]


class HippiusGammaError(RuntimeError):
    """The Hippius Gamma balance response or configuration cannot be trusted."""


@dataclass(frozen=True)
class HippiusGammaBalance:
    hotkey: str
    credited_usd: float
    used_usd: float
    remaining_usd: float


@dataclass(frozen=True)
class HippiusRunwayAssessment:
    balance_usd: float
    active_hourly_burn_usd: float | None
    pending_launch_hourly_usd: float
    required_24h_usd: float | None
    runway_hours: float | None
    launch_blocked_24h: bool
    alert_level: RunwayAlertLevel


@dataclass(frozen=True)
class HippiusRouteConfig:
    """Operator-gated policy for routing SN118 owner emission to SN75 Gamma."""

    enabled: bool = False
    dry_run: bool = True
    cap_bps: int = HIPPIUS_DEFAULT_CAP_BPS
    low_watermark_usd: float = 150.0
    high_watermark_usd: float = 600.0
    horizon_hours: float = 72.0
    step_bps: int = 25
    min_change_blocks: int = 7_200
    emergency_stop: bool = False

    def __post_init__(self) -> None:
        if not 0 <= self.cap_bps <= HIPPIUS_DEFAULT_CAP_BPS:
            raise ValueError(
                f"SN75 Hippius cap_bps must be within 0..{HIPPIUS_DEFAULT_CAP_BPS}, "
                f"got {self.cap_bps}"
            )
        # Validate watermark/step invariants via ControllerParams immediately.
        self.to_controller_params()

    def to_controller_params(self) -> ControllerParams:
        return ControllerParams(
            low_watermark_usd=self.low_watermark_usd,
            high_watermark_usd=self.high_watermark_usd,
            horizon_hours=self.horizon_hours,
            cap_bps=self.cap_bps,
            step_bps=self.step_bps,
            min_change_blocks=self.min_change_blocks,
            emergency_stop=self.emergency_stop,
        )


@dataclass(frozen=True)
class HippiusRouteEvaluation:
    target_netuid: int
    enabled: bool
    dry_run: bool
    decision: Decision
    runway: HippiusRunwayAssessment
    proposed_split: EmissionSplit | None
    """Set only when ``enabled`` and the controller recommends a change."""


def _usd(body: dict[str, Any], key: str) -> float:
    try:
        value = Decimal(str(body[key]))
    except (KeyError, InvalidOperation) as error:
        raise HippiusGammaError(
            f"Hippius balance field {key} missing or not a decimal"
        ) from error
    if not value.is_finite() or value < 0:
        raise HippiusGammaError(
            f"Hippius balance field {key} is negative or not finite"
        )
    result = float(value)
    if not math.isfinite(result):
        raise HippiusGammaError(f"Hippius balance field {key} overflows float range")
    return result


def parse_hippius_gamma_balance(body: Any, *, hotkey: str) -> HippiusGammaBalance:
    if not isinstance(body, dict):
        raise HippiusGammaError("Hippius balance response is not an object")
    if body.get("hotkey") != hotkey:
        raise HippiusGammaError("Hippius balance response names a different hotkey")
    return HippiusGammaBalance(
        hotkey=hotkey,
        credited_usd=_usd(body, "credited_usd"),
        used_usd=_usd(body, "used_usd"),
        remaining_usd=_usd(body, "remaining_usd"),
    )


async def read_hippius_gamma_balance(
    client: Any,
    hotkey: str,
    *,
    url: str = HIPPIUS_GAMMA_BALANCE_URL,
    headers: dict[str, str] | None = None,
) -> HippiusGammaBalance:
    """Read a hotkey's Hippius Gamma balance (unsigned or btauth/1-signed)."""
    req_headers = {"User-Agent": "ditto-platform-gamma/1.0"}
    if headers:
        req_headers.update(headers)
    response = await client.get(url, params={"hotkey": hotkey}, headers=req_headers)
    if response.status_code != 200:
        raise HippiusGammaError(
            f"Hippius balance endpoint returned HTTP {response.status_code}"
        )
    try:
        body = response.json()
    except ValueError as error:
        raise HippiusGammaError("Hippius balance response is not JSON") from error
    return parse_hippius_gamma_balance(body, hotkey=hotkey)


def build_btauth_v1_signing_message(
    *,
    method: str,
    target: str,
    body: bytes,
    nonce_ns: str,
    hotkey: str,
    receiver: str = HIPPIUS_SERVICE_HOTKEY,
    crypto: Literal["sr25519", "ed25519"] = "sr25519",
) -> bytes:
    """Build the canonical 8-line UTF-8 signing payload for Bittensor ``btauth/1``.

    Matches ``docs.hippius.com/use/pay-with-gamma`` byte-for-byte.
    """
    if not target.startswith("/"):
        raise HippiusGammaError("btauth/1 target must start with '/'")
    if not (nonce_ns.isascii() and nonce_ns.isdigit()):
        raise HippiusGammaError(
            "btauth/1 nonce must be an ASCII decimal Unix nanosecond string"
        )
    body_sha256 = hashlib.sha256(body).hexdigest()
    return "\n".join(
        [
            "btauth/1",
            crypto,
            method.upper(),
            target,
            body_sha256,
            nonce_ns,
            hotkey,
            receiver,
        ]
    ).encode("utf-8")


def build_btauth_v1_headers(
    *,
    hotkey: str,
    nonce_ns: str,
    signature_hex: str,
    receiver: str = HIPPIUS_SERVICE_HOTKEY,
    crypto: Literal["sr25519", "ed25519"] = "sr25519",
) -> dict[str, str]:
    """Format ``btauth/1`` HTTP headers for a pre-computed hotkey signature."""
    if not (nonce_ns.isascii() and nonce_ns.isdigit()):
        raise HippiusGammaError(
            "btauth/1 nonce must be an ASCII decimal Unix nanosecond string"
        )
    sig = signature_hex.lower()
    if (
        not sig.startswith("0x")
        or len(sig) != 130
        or not all(ch in "0123456789abcdef" for ch in sig[2:])
    ):
        raise HippiusGammaError(
            "btauth/1 signature must be '0x' followed by 128 lowercase hex chars"
        )
    headers = {
        "X-Bittensor-Version": "1",
        "X-Bittensor-Hotkey": hotkey,
        "X-Bittensor-Receiver": receiver,
        "X-Bittensor-Nonce": nonce_ns,
        "X-Bittensor-Signature": sig,
    }
    if crypto == "ed25519":
        headers["X-Bittensor-Crypto"] = "ed25519"
    return headers


def assess_hippius_runway(
    *,
    balance_usd: float,
    active_hourly_burn_usd: float | None,
    pending_launch_hourly_usd: float = 0.0,
) -> HippiusRunwayAssessment:
    """Evaluate Hippius's hard 24h balance launch requirement and alert tier."""
    if (
        not math.isfinite(balance_usd)
        or not math.isfinite(pending_launch_hourly_usd)
        or balance_usd < 0
        or pending_launch_hourly_usd < 0
    ):
        raise ValueError("balance and burn inputs must be finite and non-negative")
    if active_hourly_burn_usd is None:
        return HippiusRunwayAssessment(
            balance_usd=balance_usd,
            active_hourly_burn_usd=None,
            pending_launch_hourly_usd=pending_launch_hourly_usd,
            required_24h_usd=None,
            runway_hours=None,
            launch_blocked_24h=True,
            alert_level="unknown",
        )
    if not math.isfinite(active_hourly_burn_usd) or active_hourly_burn_usd < 0:
        raise ValueError("balance and burn inputs must be finite and non-negative")
    total_hourly = active_hourly_burn_usd + pending_launch_hourly_usd
    required_24h = total_hourly * HIPPIUS_RUNWAY_HARD_FLOOR_HOURS
    if total_hourly == 0.0:
        return HippiusRunwayAssessment(
            balance_usd=balance_usd,
            active_hourly_burn_usd=active_hourly_burn_usd,
            pending_launch_hourly_usd=pending_launch_hourly_usd,
            required_24h_usd=0.0,
            runway_hours=None,
            launch_blocked_24h=False,
            alert_level="idle",
        )
    runway_hours = balance_usd / total_hourly
    launch_blocked = balance_usd < required_24h
    if launch_blocked:
        level: RunwayAlertLevel = "critical_24h"
    elif runway_hours < HIPPIUS_RUNWAY_WARN_HOURS:
        level = "warn_72h"
    else:
        level = "ok"
    return HippiusRunwayAssessment(
        balance_usd=balance_usd,
        active_hourly_burn_usd=active_hourly_burn_usd,
        pending_launch_hourly_usd=pending_launch_hourly_usd,
        required_24h_usd=required_24h,
        runway_hours=runway_hours,
        launch_blocked_24h=launch_blocked,
        alert_level=level,
    )


def evaluate_hippius_route(
    config: HippiusRouteConfig,
    inputs: ControllerInputs,
    *,
    hippius_balance_usd: float,
    active_hourly_burn_usd: float | None,
    pending_launch_hourly_usd: float = 0.0,
    current_split: EmissionSplit | None = None,
) -> HippiusRouteEvaluation:
    """Evaluate SN118 -> SN75 Hippius Gamma routing in dry-run/config-gated mode.

    ``hippius_balance_usd`` (e.g. from :class:`HippiusGammaBalance.remaining_usd`)
    and ``active_hourly_burn_usd`` are passed separately from ``inputs`` and
    override the reserve and spend rate seen by both the 24h runway guard and
    the watermark controller, so EveryFrame/SN117 state can never leak into
    SN75 Hippius decisions.

    When ``config.enabled`` is False, returns a ``hold`` decision with
    ``proposed_split=None`` while still computing the 24h compute runway alert.
    Never signs or submits any chain transaction.
    """
    runway = assess_hippius_runway(
        balance_usd=hippius_balance_usd,
        active_hourly_burn_usd=active_hourly_burn_usd,
        pending_launch_hourly_usd=pending_launch_hourly_usd,
    )
    if not config.enabled:
        return HippiusRouteEvaluation(
            target_netuid=HIPPIUS_NETUID,
            enabled=False,
            dry_run=config.dry_run,
            decision=Decision(
                action="hold",
                current_bps=inputs.current_bps,
                target_bps=inputs.current_bps,
                desired_bps=inputs.current_bps,
                forecast_usd=None,
                reasons=("disabled",),
            ),
            runway=runway,
            proposed_split=None,
        )

    hippius_spend = (
        None
        if active_hourly_burn_usd is None
        else active_hourly_burn_usd + pending_launch_hourly_usd
    )
    hippius_inputs = replace(
        inputs,
        reserve_usd=hippius_balance_usd,
        spend_usd_per_hour=hippius_spend,
    )
    decision = decide(config.to_controller_params(), hippius_inputs)
    proposed_split: EmissionSplit | None = None
    if decision.would_change and current_split is not None:
        try:
            proposed_split = route_split(
                current_split, target=HIPPIUS_NETUID, share_bps=decision.target_bps
            )
        except SplitError as err:
            split_reason = (
                "insufficient_owner_share"
                if "owner slot cannot fund" in str(err)
                else "split_infeasible"
            )
            decision = replace(
                decision,
                action="hold",
                target_bps=inputs.current_bps,
                reasons=(*decision.reasons, split_reason),
            )
            proposed_split = None
    return HippiusRouteEvaluation(
        target_netuid=HIPPIUS_NETUID,
        enabled=True,
        dry_run=config.dry_run,
        decision=decision,
        runway=runway,
        proposed_split=proposed_split,
    )
