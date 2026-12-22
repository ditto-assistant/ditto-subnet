"""SDK startup uses the same fresh finalized snapshot as treasury reads."""

import pytest

from ditto.chain.client import ChainClient
from ditto.chain.errors import ChainConnectionError
from ditto.chain.models import ChainConfig


@pytest.mark.asyncio
async def test_epoch_schedule_refuses_failed_finalized_head_without_best_fallback(
    monkeypatch,
):
    import async_substrate_interface

    class SDK:
        def __init__(self, **kwargs):
            pass

        async def __aenter__(self):
            await self.get_chain_head()
            return self

        async def __aexit__(self, *exc):
            pass

        async def get_chain_head(self):
            raise AssertionError("best head fallback must not run")

        async def get_chain_finalised_head(self):
            raise ConnectionError("synthetic finalized head unavailable")

    monkeypatch.setattr(async_substrate_interface, "AsyncSubstrateInterface", SDK)
    client = ChainClient(
        ChainConfig(
            pylon_url="http://unused.invalid",
            netuid=118,
            open_access_token="test-pylon-token-at-least-32-chars",
        )
    )
    with pytest.raises(
        ChainConnectionError, match="synthetic finalized head unavailable"
    ):
        await client.read_epoch_schedule(118)
