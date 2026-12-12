"""Read a hotkey's credit from any Gamma Integration Standard V1.3 balance URL.

``GET <balance_url>?hotkey=<ss58>`` is unauthenticated and returns
``{hotkey, credited_usd, used_usd, remaining_usd}`` as exact decimal strings
(EveryFrame SN117, Cathedral SN94, Hippius SN75, etc.). Unknown hotkeys return
zeros. Extra provider fields (e.g. Cathedral's ``chain_synced_at``) are ignored.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any


class GammaServiceBalanceError(RuntimeError):
    """The balance endpoint answered with something we cannot trust."""


@dataclass(frozen=True)
class GammaServiceBalance:
    hotkey: str
    credited_usd: float
    used_usd: float
    remaining_usd: float


def _usd(body: dict[str, Any], key: str) -> float:
    try:
        value = Decimal(str(body[key]))
    except (KeyError, InvalidOperation) as error:
        raise GammaServiceBalanceError(
            f"balance field {key} missing or not a decimal"
        ) from error
    if not value.is_finite() or value < 0:
        raise GammaServiceBalanceError(f"balance field {key} is negative or not finite")
    return float(value)


def parse_gamma_service_balance(body: Any, *, hotkey: str) -> GammaServiceBalance:
    if not isinstance(body, dict):
        raise GammaServiceBalanceError("balance response is not an object")
    if body.get("hotkey") != hotkey:
        raise GammaServiceBalanceError("balance response names a different hotkey")
    return GammaServiceBalance(
        hotkey=hotkey,
        credited_usd=_usd(body, "credited_usd"),
        used_usd=_usd(body, "used_usd"),
        remaining_usd=_usd(body, "remaining_usd"),
    )


async def read_gamma_service_balance(
    client: Any, url: str, hotkey: str
) -> GammaServiceBalance:
    """``client`` is an ``httpx.AsyncClient``; no credential is sent."""
    response = await client.get(
        url,
        params={"hotkey": hotkey},
        headers={"User-Agent": "ditto-gamma-route/1.0"},
    )
    if response.status_code != 200:
        raise GammaServiceBalanceError(
            f"balance endpoint returned HTTP {response.status_code}"
        )
    try:
        body = response.json()
    except ValueError as error:
        raise GammaServiceBalanceError("balance response is not JSON") from error
    return parse_gamma_service_balance(body, hotkey=hotkey)
