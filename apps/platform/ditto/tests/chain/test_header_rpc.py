"""Exercise real SDK header helpers without its metadata startup task."""

import asyncio
from typing import Any
from unittest.mock import AsyncMock

import async_substrate_interface
import pytest

from ditto.chain.client import ChainClient
from ditto.chain.errors import ChainConnectionError
from ditto.chain.models import ChainConfig


@pytest.mark.parametrize("failure_at", ["connect", "read", "cancel"])
async def test_header_failure_closes_transport(
    monkeypatch: pytest.MonkeyPatch, failure_at: str
) -> None:
    sdk = async_substrate_interface.AsyncSubstrateInterface
    client: Any = sdk(url="ws://127.0.0.1:9944", _mock=True)
    if failure_at == "connect":
        client.ws.connect.side_effect = OSError("private provider detail")
    else:
        client.rpc_request = AsyncMock(
            side_effect=asyncio.CancelledError()
            if failure_at == "cancel"
            else OSError()
        )
    monkeypatch.setattr(
        async_substrate_interface, "AsyncSubstrateInterface", lambda **_kwargs: client
    )
    chain = ChainClient(
        ChainConfig(
            pylon_url="http://pylon",
            netuid=118,
            open_access_token="test-pylon-token-at-least-32-chars",
        )
    )
    expected = (
        asyncio.CancelledError if failure_at == "cancel" else ChainConnectionError
    )
    with pytest.raises(expected):
        await chain.get_finalized_block()
    client.ws.shutdown.assert_awaited_once()
    assert client.startup_runtime_task is None
