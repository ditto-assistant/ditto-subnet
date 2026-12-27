"""Per-proof hash reuse does not cache effects, failures or other proofs."""

from collections import Counter

import pytest

from ditto.chain.treasury_receipts import _FinalizedReceiptSnapshot, finalized_block
from ditto.tests.chain.runtime_metadata import unaudited_treasury_metadata
from ditto_screening_protocol.collector_receipts import (
    AUDITED_COLLECTOR_CODE_HASH,
    FINNEY_GENESIS,
)


class Reads:
    def __init__(self):
        self.calls = Counter()
        self.head = 200
        self.consensus = "Yuma"

    async def get_chain_finalised_head(self):
        self.calls["head"] += 1
        return f"block{self.head}"

    async def get_block_number(self, at):
        self.calls["number", at] += 1
        return int(at.removeprefix("block"))

    async def get_block_hash(self, number):
        self.calls["hash", number] += 1
        return FINNEY_GENESIS if number == 0 else f"block{number}"

    async def rpc_request(self, method, params):
        self.calls[method, tuple(params)] += 1
        return {
            "result": AUDITED_COLLECTOR_CODE_HASH
            if method == "state_getStorageHash"
            else self.calls[method, tuple(params)]
        }

    async def get_block_metadata(self, **_kwargs):
        return unaudited_treasury_metadata()

    async def query(self, *_args, **_kwargs):
        if _kwargs.get("storage_function") == "SubnetEpochConsensus":
            self.calls["consensus", _kwargs["block_hash"]] += 1
            return self.consensus
        self.calls["query"] += 1
        return self.calls["query"]


@pytest.mark.asyncio
async def test_failed_rpc_is_not_cached_and_cached_dict_is_not_mutable_by_caller():
    raw = Reads()
    original = raw.rpc_request
    attempts = 0

    async def fail_once(method, params):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise ConnectionError("unavailable")
        return await original(method, params)

    raw.rpc_request = fail_once
    snapshot = _FinalizedReceiptSnapshot(raw)
    args = ("state_getStorageHash", ["0x3a636f6465", "block100"])
    with pytest.raises(ConnectionError):
        await snapshot.rpc_request(*args)
    result = await snapshot.rpc_request(*args)
    result["result"] = "tampered"
    assert await snapshot.rpc_request(*args) == {"result": AUDITED_COLLECTOR_CODE_HASH}
    assert attempts == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("bad", [None, "unknown", "0x" + "0" * 64])
async def test_unknown_runtime_hash_still_refuses(bad):
    raw = Reads()

    async def unsupported(*_args, **_kwargs):
        return {"result": bad}

    raw.rpc_request = unsupported
    with pytest.raises(ValueError, match="not audited"):
        await finalized_block(_FinalizedReceiptSnapshot(raw), 100, FINNEY_GENESIS)
