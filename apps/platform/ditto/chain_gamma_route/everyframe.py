"""Backwards-compatible aliases for EveryFrame (SN117) on the V1.3 balance reader."""

from __future__ import annotations

from typing import Any

import httpx

from ditto.chain_gamma_route.balance import (
    GammaServiceBalance as EveryFrameBalance,
)
from ditto.chain_gamma_route.balance import (
    GammaServiceBalanceError,
    parse_gamma_service_balance,
    read_gamma_service_balance,
)


class EveryFrameBalanceError(GammaServiceBalanceError):
    """EveryFrame balance endpoint error (subclass of GammaServiceBalanceError)."""


def parse_everyframe_balance(body: Any, *, hotkey: str) -> EveryFrameBalance:
    try:
        return parse_gamma_service_balance(body, hotkey=hotkey)
    except GammaServiceBalanceError as error:
        raise EveryFrameBalanceError(str(error)) from error


async def read_everyframe_balance(
    client: httpx.AsyncClient, url: str, hotkey: str
) -> EveryFrameBalance:
    try:
        return await read_gamma_service_balance(client, url, hotkey)
    except GammaServiceBalanceError as error:
        raise EveryFrameBalanceError(str(error)) from error


__all__ = [
    "EveryFrameBalance",
    "EveryFrameBalanceError",
    "parse_everyframe_balance",
    "read_everyframe_balance",
]
