"""Read a hotkey's EveryFrame (SN117) credit from its public V1.3 balance URL.

``GET /api/v1/gamma/balance?hotkey=<ss58>`` is unauthenticated and returns
``{hotkey, credited_usd, used_usd, remaining_usd}`` as exact decimal strings.
``credited_usd`` is the chain ``GammaSpent`` total EveryFrame has credited,
``used_usd`` what renders consumed and ``remaining_usd`` what is left. Unknown
hotkeys return zeros.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any


class EveryFrameBalanceError(RuntimeError):
    """The balance endpoint answered with something we cannot trust."""


@dataclass(frozen=True)
class EveryFrameBalance:
    hotkey: str
    credited_usd: float
    used_usd: float
    remaining_usd: float


def _usd(body: dict[str, Any], key: str) -> float:
    try:
        value = Decimal(str(body[key]))
    except (KeyError, InvalidOperation) as error:
        raise EveryFrameBalanceError(
            f"balance field {key} missing or not a decimal"
        ) from error
    if not value.is_finite() or value < 0:
        raise EveryFrameBalanceError(f"balance field {key} is negative or not finite")
    return float(value)


def parse_everyframe_balance(body: Any, *, hotkey: str) -> EveryFrameBalance:
    if not isinstance(body, dict):
        raise EveryFrameBalanceError("balance response is not an object")
    if body.get("hotkey") != hotkey:
        raise EveryFrameBalanceError("balance response names a different hotkey")
    return EveryFrameBalance(
        hotkey=hotkey,
        credited_usd=_usd(body, "credited_usd"),
        used_usd=_usd(body, "used_usd"),
        remaining_usd=_usd(body, "remaining_usd"),
    )


async def read_everyframe_balance(
    client: Any, url: str, hotkey: str
) -> EveryFrameBalance:
    """``client`` is an ``httpx.AsyncClient``; no credential is sent."""
    response = await client.get(url, params={"hotkey": hotkey})
    if response.status_code != 200:
        raise EveryFrameBalanceError(
            f"balance endpoint returned HTTP {response.status_code}"
        )
    try:
        body = response.json()
    except ValueError as error:
        raise EveryFrameBalanceError("balance response is not JSON") from error
    return parse_everyframe_balance(body, hotkey=hotkey)
