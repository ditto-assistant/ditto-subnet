"""Unit tests for ditto.chain.client.ChainClient."""

from __future__ import annotations

import asyncio
import sys
from datetime import UTC, datetime
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from ditto.chain.client import ChainClient
from ditto.chain.errors import (
    ChainAuthError,
    ChainConnectionError,
    ChainTimeoutError,
    ExtrinsicNotFoundError,
)
from ditto.chain.models import (
    BlockInfo,
    ChainConfig,
    ChainRegistration,
    ChainRegistrations,
)
from ditto.tests.chain.conftest import make_event_record


def make_chain_config(**overrides: Any) -> ChainConfig:
    defaults: dict[str, Any] = {
        "pylon_url": "http://pylon:8080",
        "identity_name": "validator",
        "identity_token": "test-pylon-identity-token-at-least-32-chars",
        "netuid": 118,
    }
    defaults.update(overrides)
    return ChainConfig(**defaults)


def make_pylon_neuron(**overrides: Any) -> MagicMock:
    """Build a Pylon ``Neuron``-shaped object (only the fields we read)."""
    defaults: dict[str, Any] = {
        "hotkey": "5HK1",
        "coldkey": "5CK1",
        "uid": 0,
        "stake": 2.5,
        "axon_info": {"ip": "1.2.3.4"},
        "active": True,
        "validator_permit": True,
    }
    defaults.update(overrides)
    return MagicMock(**defaults)


def make_neurons_response(neurons: dict[str, MagicMock]) -> MagicMock:
    """Mirror ``GetNeuronsResponse`` (``.block`` + ``.neurons`` dict)."""
    return MagicMock(
        block=MagicMock(number=1, hash="0xblock"),
        neurons=neurons,
    )


def make_chain_registrations(
    block: int, *entries: tuple[int, str, str]
) -> ChainRegistrations:
    """A chain-storage registration read of ``(uid, hotkey, coldkey)`` rows."""
    return ChainRegistrations(
        netuid=118,
        block=block,
        block_timestamp=None,
        provider="archive.example",
        observed_at=datetime.now(UTC),
        registrations=tuple(
            ChainRegistration(uid=uid, hotkey=hotkey, coldkey=coldkey)
            for uid, hotkey, coldkey in entries
        ),
    )


class AsyncRows:
    """Small async iterator matching ``query_map`` results."""

    def __init__(self, rows: list[tuple[Any, Any]]) -> None:
        self._rows = rows

    def __aiter__(self):
        async def iterate():
            for row in self._rows:
                yield row

        return iterate()


def make_pylon_extrinsic_arg(name: str, value: Any) -> MagicMock:
    """Build a Pylon ``ExtrinsicCallArg``-shaped object.

    ``MagicMock(name=...)`` sets the mock's repr name not the ``.name``
    attribute, so we assign after construction.
    """
    arg = MagicMock()
    arg.name = name
    arg.type = "u64"
    arg.value = value
    return arg


def make_pylon_extrinsic(**overrides: Any) -> MagicMock:
    """Build a Pylon ``Extrinsic``-shaped response."""
    call = MagicMock(
        call_module=overrides.pop("call_module", "Balances"),
        call_function=overrides.pop("call_function", "transfer_keep_alive"),
        call_args=overrides.pop(
            "call_args",
            [
                make_pylon_extrinsic_arg("dest", "5Recipient"),
                make_pylon_extrinsic_arg("value", 1000),
            ],
        ),
    )
    defaults: dict[str, Any] = {
        "block_number": overrides.pop("block_number", 100),
        "extrinsic_index": overrides.pop("extrinsic_index", 7),
        "extrinsic_hash": overrides.pop("extrinsic_hash", "0xext"),
        "address": overrides.pop("address", "5Signer"),
    }
    defaults.update(overrides)
    return MagicMock(call=call, **defaults)


class TestChainClientLifecycle:
    """Tests for ChainClient async context manager and AsyncConfig wiring."""

    async def test_aenter_wraps_failure(self, monkeypatch: pytest.MonkeyPatch):
        artanis = MagicMock()
        artanis.AsyncPylonClient = MagicMock(side_effect=ConnectionError("nope"))
        artanis.AsyncConfig = MagicMock(side_effect=lambda **kw: MagicMock(**kw))
        parent = MagicMock()
        parent.artanis = artanis
        monkeypatch.setitem(sys.modules, "pylon_client", parent)
        monkeypatch.setitem(sys.modules, "pylon_client.artanis", artanis)
        with pytest.raises(ChainConnectionError):
            async with ChainClient(make_chain_config()):
                pass

    async def test_methods_require_async_with(self):
        client = ChainClient(make_chain_config())
        with pytest.raises(RuntimeError):
            await client.get_latest_block()


class TestGetRecentNeurons:
    """Tests for ChainClient.get_recent_neurons."""

    async def test_timeout_error_wrapped(self, install_pylon_module: AsyncMock):
        install_pylon_module.v1.open_access.get_recent_neurons.side_effect = (
            TimeoutError()
        )
        async with ChainClient(make_chain_config()) as client:
            with pytest.raises(ChainTimeoutError):
                await client.get_recent_neurons(118)


class TestGetLatestBlock:
    """Tests for ChainClient.get_latest_block."""

    async def test_returns_block_info(self, install_pylon_module: AsyncMock):
        install_pylon_module.v1.open_access.get_latest_block_info.return_value = (
            MagicMock(number=4242, hash="0xdead", timestamp=1700000000)
        )
        async with ChainClient(make_chain_config()) as client:
            block = await client.get_latest_block()
        assert block.number == 4242
        assert block.hash == "0xdead"
        assert block.timestamp == 1700000000


class TestGetExtrinsic:
    """Tests for ChainClient.get_extrinsic."""

    async def test_returns_extrinsic_info(self, install_pylon_module: AsyncMock):
        install_pylon_module.v1.open_access.get_extrinsic.return_value = (
            make_pylon_extrinsic()
        )
        async with ChainClient(make_chain_config()) as client:
            ext = await client.get_extrinsic(block_number=100, extrinsic_index=7)
        assert ext.block_number == 100
        assert ext.extrinsic_index == 7
        assert ext.extrinsic_hash == "0xext"
        assert ext.call_module == "Balances"
        assert ext.call_function == "transfer_keep_alive"
        assert ext.call_args == {"dest": "5Recipient", "value": 1000}
        assert ext.signer_address == "5Signer"
        # succeeded is intentionally None: Pylon does not expose block_hash,
        # so the caller must invoke check_extrinsic_success separately.
        assert ext.succeeded is None

    async def test_pylon_not_found_raises_typed(self, install_pylon_module: AsyncMock):
        # Pylon raises a typed PylonNotFound; conftest installs a stand-in class.
        import pylon_client.artanis as artanis

        install_pylon_module.v1.open_access.get_extrinsic.side_effect = (
            artanis.PylonNotFound("not here")
        )
        async with ChainClient(make_chain_config()) as client:
            with pytest.raises(ExtrinsicNotFoundError):
                await client.get_extrinsic(block_number=100, extrinsic_index=7)


# Decoded shape of finney block 9446185 extrinsic 12 (SN-455): the
# confirmed 0.1 TAO upload payment Pylon reported as not found.
_SN455_BLOCK_HASH = "0x3481dbf84b248f8c082014637df7733a3b5214c0dc027c989bbe32c9669c3fb3"
_SN455_EXTRINSIC = {
    "extrinsic_hash": (
        "0x1d7d3bb3ea8f21af561a5bd131e41e973e2185d8f175d4e91fd6e738d76b4a3e"
    ),
    "address": "5FezHVXfg3nUYSQCVEDg2SCDwNJqnqLfaZ2f5aXBMNtmpkgg",
    "call": {
        "call_index": "0x0503",
        "call_function": "transfer_keep_alive",
        "call_module": "Balances",
        "call_args": [
            {
                "name": "dest",
                "type": "AccountIdLookupOf",
                "value": "5Ecr5EGwvg2Xue2MdeJeCVSMLYWYuGcFb7y41eo7rQy3mGDN",
            },
            {"name": "value", "type": "Balance", "value": 100_000_000},
        ],
    },
}


@pytest.mark.usefixtures("install_pylon_module")
class TestGetExtrinsicAtBlockHash:
    """Archive read used when Pylon cannot see a payment extrinsic."""

    async def test_index_past_block_end_is_not_found(
        self, install_substrate_module: AsyncMock
    ):
        install_substrate_module.get_block = AsyncMock(
            return_value={"extrinsics": [MagicMock(value=_SN455_EXTRINSIC)]}
        )
        async with ChainClient(make_chain_config()) as client:
            with pytest.raises(ExtrinsicNotFoundError):
                await client.get_extrinsic_at_block_hash(9446185, _SN455_BLOCK_HASH, 12)

    async def test_empty_block_body_falls_through_to_next_archive(
        self, install_substrate_module: AsyncMock
    ):
        install_substrate_module.get_block = AsyncMock(
            side_effect=[
                {"extrinsics": []},
                {"extrinsics": [MagicMock(value=_SN455_EXTRINSIC)]},
            ]
        )
        config = make_chain_config(
            public_archive_rpc_urls=("wss://a.example", "wss://b.example")
        )
        async with ChainClient(config) as client:
            ext = await client.get_extrinsic_at_block_hash(
                9446185, _SN455_BLOCK_HASH, 0
            )

        assert ext.call_function == "transfer_keep_alive"

    async def test_every_archive_failing_is_a_connection_error(
        self, install_substrate_module: AsyncMock
    ):
        install_substrate_module.get_block = AsyncMock(
            side_effect=RuntimeError("Block not found")
        )
        async with ChainClient(make_chain_config()) as client:
            with pytest.raises(ChainConnectionError):
                await client.get_extrinsic_at_block_hash(9446185, _SN455_BLOCK_HASH, 12)

    async def test_every_archive_timing_out_is_a_timeout(
        self, install_substrate_module: AsyncMock
    ):
        install_substrate_module.get_block = AsyncMock(side_effect=TimeoutError())
        async with ChainClient(make_chain_config()) as client:
            with pytest.raises(ChainTimeoutError):
                await client.get_extrinsic_at_block_hash(9446185, _SN455_BLOCK_HASH, 12)


class TestPutWeights:
    """Tests for ChainClient.put_weights."""

    async def test_calls_pylon_identity(self, install_pylon_module: AsyncMock):
        async with ChainClient(make_chain_config()) as client:
            await client.put_weights({"5HK1": 1.0})
        install_pylon_module.v1.identity.put_weights.assert_awaited_once_with(
            {"5HK1": 1.0}
        )

    @pytest.mark.parametrize(
        "pylon_exc_attr",
        [
            "PylonUnauthorized",
        ],
    )
    async def test_pylon_auth_rejection_raises_chain_auth_error(
        self, install_pylon_module: AsyncMock, pylon_exc_attr: str
    ):
        """Pylon returns 401 (bad/missing identity) or 403 (no permit / stake)
        when an identity-mode call is rejected. Both must surface as
        ``ChainAuthError`` so callers can distinguish auth failures from
        transient network issues."""
        import pylon_client.artanis as artanis

        exc_cls = getattr(artanis, pylon_exc_attr)
        install_pylon_module.v1.identity.put_weights.side_effect = exc_cls("denied")
        async with ChainClient(make_chain_config()) as client:
            with pytest.raises(ChainAuthError):
                await client.put_weights({"5HK1": 1.0})


def _storage_reader(values: dict[str, Any]) -> Any:
    """Answer ``substrate.query`` by storage function rather than by call order.

    ``get_weights`` reads the owner hotkey, six tempo hyperparameters and the
    block timestamp through the same ``query``; keying on the storage name keeps
    these tests from re-encoding that call order, which is an implementation
    detail rather than the contract.
    """

    async def _query(**kwargs: Any) -> Any:
        return values.get(str(kwargs.get("storage_function")))

    return _query


# The live SN118 values this was built against (block 8,895,495): tempo 360
# blocks, last epoch tick at 8,895,229, commit-reveal on with a one-epoch
# reveal, and a 100-block per-hotkey submission floor.
_EPOCH_STORAGE = {
    "Tempo": 360,
    "LastMechansimStepBlock": 12_000,
    "BlocksSinceLastStep": 345,
    "CommitRevealWeightsEnabled": True,
    "RevealPeriodEpochs": 1,
    "WeightsSetRateLimit": 100,
    "Now": 1_787_342_712_000,
}


@pytest.mark.usefixtures("install_pylon_module")
class TestGetWeights:
    async def test_reads_block_consistent_revealed_matrix(
        self, install_substrate_module: AsyncMock
    ) -> None:
        validator = "5" + "V" * 47
        miner = "5" + "M" * 47
        install_substrate_module.get_chain_head.return_value = "0x" + "ab" * 32
        install_substrate_module.get_block_header.return_value = {
            "header": {"number": 12345}
        }
        install_substrate_module.query_map.side_effect = [
            AsyncRows([(25, [(169, 14745), (0, 65535)])]),
            AsyncRows([(0, "5" + "B" * 47), (25, validator), (169, miner)]),
        ]
        install_substrate_module.query.side_effect = _storage_reader(
            {"SubnetOwnerHotkey": "5" + "B" * 47, **_EPOCH_STORAGE}
        )

        async with ChainClient(make_chain_config()) as client:
            snapshot = await client.get_weights(118)

        assert snapshot.netuid == 118
        assert snapshot.block == 12345
        assert snapshot.block_hash == "0x" + "ab" * 32
        assert snapshot.owner_hotkey == "5" + "B" * 47
        assert snapshot.registered_hotkeys == frozenset(
            {"5" + "B" * 47, validator, miner}
        )
        assert snapshot.vectors[0].validator_uid == 25
        assert snapshot.vectors[0].validator_hotkey == validator
        assert snapshot.vectors[0].weights[0].uid == 169
        assert snapshot.vectors[0].weights[0].hotkey == miner
        assert snapshot.vectors[0].weights[0].value == 14745
        calls = install_substrate_module.query_map.await_args_list
        assert [call.kwargs["storage_function"] for call in calls] == [
            "Weights",
            "Keys",
        ]
        assert all(call.kwargs["block_hash"] == snapshot.block_hash for call in calls)
        storage_reads = [
            call.kwargs["storage_function"]
            for call in install_substrate_module.query.await_args_list
        ]
        assert "SubnetOwnerHotkey" in storage_reads
        # Every read that feeds the snapshot is pinned to the one block hash, so
        # the countdown a reader sees belongs to the matrix printed beside it
        # rather than to whatever the chain head moved on to mid-read.
        assert all(
            call.kwargs["block_hash"] == snapshot.block_hash
            for call in install_substrate_module.query.await_args_list
        )

    async def test_epoch_read_failure_leaves_the_matrix_intact(
        self, install_substrate_module: AsyncMock
    ) -> None:
        """A failed hyperparameter read degrades the countdown, not the matrix."""
        validator = "5" + "V" * 47
        miner = "5" + "M" * 47
        install_substrate_module.get_chain_head.return_value = "0x" + "ab" * 32
        install_substrate_module.get_block_header.return_value = {
            "header": {"number": 12_345}
        }
        install_substrate_module.query_map.side_effect = [
            AsyncRows([(25, [(169, 14745)])]),
            AsyncRows([(25, validator), (169, miner)]),
        ]

        async def _query(**kwargs: Any) -> Any:
            if kwargs.get("storage_function") == "SubnetOwnerHotkey":
                return None
            raise RuntimeError("storage unavailable")

        install_substrate_module.query.side_effect = _query

        async with ChainClient(make_chain_config()) as client:
            snapshot = await client.get_weights(118)

        assert snapshot.epoch is None
        assert snapshot.block_timestamp is None
        assert snapshot.vectors[0].weights[0].hotkey == miner

    async def test_skips_unknown_uids_and_malformed_weights(
        self, install_substrate_module: AsyncMock
    ) -> None:
        validator = "5" + "V" * 47
        install_substrate_module.get_chain_head.return_value = "0x" + "cd" * 32
        install_substrate_module.get_block_header.return_value = {
            "header": {"number": "0x2a"}
        }
        install_substrate_module.query_map.side_effect = [
            AsyncRows([(7, [(999, 4), (7,), (7, 0)])]),
            AsyncRows([(7, validator)]),
        ]
        install_substrate_module.query.return_value = None

        async with ChainClient(make_chain_config()) as client:
            snapshot = await client.get_weights(118)

        assert snapshot.block == 42
        assert snapshot.owner_hotkey is None
        assert snapshot.vectors == ()

    async def test_timeout_is_wrapped(
        self, install_substrate_module: AsyncMock
    ) -> None:
        install_substrate_module.get_chain_head.side_effect = TimeoutError()
        async with ChainClient(make_chain_config()) as client:
            with pytest.raises(ChainTimeoutError):
                await client.get_weights(118)

    async def test_malformed_header_is_wrapped(
        self, install_substrate_module: AsyncMock
    ) -> None:
        install_substrate_module.get_chain_head.return_value = "0x" + "ef" * 32
        install_substrate_module.get_block_header.return_value = {"header": {}}
        async with ChainClient(make_chain_config()) as client:
            with pytest.raises(ChainConnectionError):
                await client.get_weights(118)


@pytest.mark.usefixtures("install_pylon_module")
class TestGetBlockHash:
    async def test_timeout_is_wrapped(
        self, install_substrate_module: AsyncMock
    ) -> None:
        install_substrate_module.get_block_hash.side_effect = TimeoutError()

        async with ChainClient(make_chain_config()) as client:
            with pytest.raises(ChainTimeoutError):
                await client.get_block_hash(123)

    async def test_unknown_height_on_one_provider_tries_the_next(
        self, install_substrate_module: AsyncMock
    ) -> None:
        install_substrate_module.get_block_hash.side_effect = [None, "0xABCD"]
        config = make_chain_config(public_archive_rpc_urls=("wss://free-one.example",))

        async with ChainClient(config) as client:
            assert await client.get_block_hash(123) == "0xabcd"

    async def test_provider_failure_is_not_reported_as_missing_block(
        self, install_substrate_module: AsyncMock
    ) -> None:
        install_substrate_module.get_block_hash.side_effect = [
            None,
            RuntimeError("server rejected WebSocket connection: HTTP 429"),
        ]
        config = make_chain_config(public_archive_rpc_urls=("wss://free-one.example",))

        async with ChainClient(config) as client:
            with pytest.raises(ChainConnectionError, match="HTTP 429"):
                await client.get_block_hash(123)

    async def test_every_provider_missing_height_raises_not_found(
        self, install_substrate_module: AsyncMock
    ) -> None:
        install_substrate_module.get_block_hash.return_value = None
        config = make_chain_config(public_archive_rpc_urls=("wss://free-one.example",))

        async with ChainClient(config) as client:
            with pytest.raises(ExtrinsicNotFoundError):
                await client.get_block_hash(123)

        assert install_substrate_module.get_block_hash.await_count == 2


@pytest.mark.usefixtures("install_pylon_module")
class TestFinalizedBlocks:
    async def test_returns_finalized_head(
        self, install_substrate_module: AsyncMock
    ) -> None:
        install_substrate_module.get_chain_finalised_head.return_value = "0xABCD"
        install_substrate_module.get_block_number.return_value = 456

        async with ChainClient(make_chain_config()) as client:
            block = await client.get_finalized_block()

        assert block == BlockInfo(number=456, hash="0xabcd")
        install_substrate_module.get_block_number.assert_awaited_once_with("0xABCD")

    async def test_hash_requires_finalized_height(
        self, install_substrate_module: AsyncMock
    ) -> None:
        install_substrate_module.get_chain_finalised_head.return_value = "0xfinal"
        install_substrate_module.get_block_number.return_value = 456
        install_substrate_module.get_block_hash.return_value = "0xABCD"

        async with ChainClient(make_chain_config()) as client:
            assert await client.get_finalized_block_hash(123) == "0xabcd"
            with pytest.raises(ExtrinsicNotFoundError, match="not finalized"):
                await client.get_finalized_block_hash(457)

        install_substrate_module.get_block_hash.assert_awaited_once_with(123)

    async def test_finalized_lookup_failures_are_wrapped(
        self, install_substrate_module: AsyncMock
    ) -> None:
        install_substrate_module.get_chain_finalised_head.side_effect = TimeoutError()
        async with ChainClient(make_chain_config()) as client:
            with pytest.raises(ChainTimeoutError, match="finalized"):
                await client.get_finalized_block()

    async def test_live_reads_fall_back_to_the_entrypoint(
        self, install_substrate_module: AsyncMock
    ) -> None:
        install_substrate_module.get_chain_finalised_head.side_effect = [
            RuntimeError("paid provider down"),
            "0xfinal",
        ]
        install_substrate_module.get_block_number.return_value = 456
        install_substrate_module.get_block_hash.return_value = "0xABCD"
        config = make_chain_config(archive_rpc_url="wss://paid.example/rpc")

        async with ChainClient(config) as client:
            assert await client.get_finalized_block_hash(123) == "0xabcd"

        substrate_module = sys.modules["async_substrate_interface"]
        urls = [
            call.kwargs["url"]
            for call in substrate_module.AsyncSubstrateInterface.call_args_list
        ]
        assert urls == [
            "wss://paid.example/rpc",
            "wss://entrypoint-finney.opentensor.ai:443",
        ]

    async def test_lagging_provider_falls_through_on_not_finalized(
        self, install_substrate_module: AsyncMock
    ) -> None:
        install_substrate_module.get_chain_finalised_head.return_value = "0xfinal"
        install_substrate_module.get_block_number.side_effect = [456, 460]
        install_substrate_module.get_block_hash.return_value = "0xABCD"
        config = make_chain_config(archive_rpc_url="wss://paid.example/rpc")

        async with ChainClient(config) as client:
            assert await client.get_finalized_block_hash(457) == "0xabcd"


@pytest.mark.usefixtures("install_pylon_module")
class TestGetExtrinsicEvents:
    """Tests for ChainClient.get_extrinsic_events (single-read event lookup)."""

    async def test_returns_only_matching_extrinsic_events_in_order(
        self, install_substrate_module: AsyncMock
    ):
        burn_record = {
            "phase": "ApplyExtrinsic",
            "extrinsic_idx": 9,
            "module_id": "SubtensorModule",
            "event_id": "AlphaBurned",
            "event": {
                "module_id": "SubtensorModule",
                "event_id": "AlphaBurned",
                "attributes": [
                    "5HGg1pCvtf7MxzSTRWpkR54rvdxipMJrbBmPbfqA1D6oHKAs",
                    "5HEouuDaDASnWdqDwYtwQATS5z916W9DyDAtK6WyB2jPRReb",
                    37_550_719_533,
                    118,
                ],
            },
        }
        install_substrate_module.query.return_value = MagicMock(
            value=[
                make_event_record(None, phase="Initialization"),
                make_event_record(2, event_id="ExtrinsicSuccess"),
                burn_record,
                make_event_record(9, event_id="ExtrinsicSuccess"),
            ]
        )
        async with ChainClient(make_chain_config()) as client:
            records = await client.get_extrinsic_events("0x12b1", 9)

        assert len(records) == 2
        assert records[0]["event_id"] == "AlphaBurned"
        assert records[0]["event"]["attributes"][2] == 37_550_719_533
        assert records[1]["event_id"] == "ExtrinsicSuccess"

    async def test_accepts_dict_phase_and_returns_failed_extrinsic_events(
        self, install_substrate_module: AsyncMock
    ):
        install_substrate_module.query.return_value = MagicMock(
            value=[
                {
                    "phase": {"ApplyExtrinsic": 4},
                    "event": {
                        "module_id": "System",
                        "event_id": "ExtrinsicFailed",
                        "attributes": {"dispatch_error": "BadOrigin"},
                    },
                }
            ]
        )
        async with ChainClient(make_chain_config()) as client:
            records = await client.get_extrinsic_events("0xhash", 4)

        assert len(records) == 1
        assert records[0]["event"]["event_id"] == "ExtrinsicFailed"

    async def test_fails_closed_without_terminal_system_event(
        self, install_substrate_module: AsyncMock
    ):
        install_substrate_module.query.return_value = MagicMock(
            value=[
                make_event_record(
                    9, module_id="SubtensorModule", event_id="AlphaBurned"
                )
            ]
        )
        async with ChainClient(make_chain_config()) as client:
            with pytest.raises(ExtrinsicNotFoundError):
                await client.get_extrinsic_events("0xhash", 9)

    async def test_wraps_timeout_and_connection_errors(
        self, install_substrate_module: AsyncMock
    ):
        install_substrate_module.query.side_effect = TimeoutError()
        async with ChainClient(make_chain_config()) as client:
            with pytest.raises(ChainTimeoutError):
                await client.get_extrinsic_events("0xhash", 9)

        install_substrate_module.query.side_effect = RuntimeError("archive down")
        async with ChainClient(make_chain_config()) as client:
            with pytest.raises(ChainConnectionError):
                await client.get_extrinsic_events("0xhash", 9)


@pytest.mark.usefixtures("install_pylon_module")
class TestCheckExtrinsicSuccess:
    """Tests for ChainClient.check_extrinsic_success (the Pylon-events gap)."""

    async def test_returns_false_on_failed_event(
        self, install_substrate_module: AsyncMock
    ):
        install_substrate_module.query.return_value = MagicMock(
            value=[make_event_record(3, event_id="ExtrinsicFailed")]
        )
        async with ChainClient(make_chain_config()) as client:
            ok = await client.check_extrinsic_success("0xhash", 3)
        assert ok is False

    async def test_index_mismatch_raises_not_found(
        self, install_substrate_module: AsyncMock
    ):
        install_substrate_module.query.return_value = MagicMock(
            value=[make_event_record(9, event_id="ExtrinsicSuccess")]
        )
        async with ChainClient(make_chain_config()) as client:
            with pytest.raises(ExtrinsicNotFoundError):
                await client.check_extrinsic_success("0xhash", 3)

    async def test_unrelated_event_then_match(
        self, install_substrate_module: AsyncMock
    ):
        install_substrate_module.query.return_value = MagicMock(
            value=[
                make_event_record(3, module_id="Balances", event_id="Transfer"),
                make_event_record(3, event_id="ExtrinsicSuccess"),
            ]
        )
        async with ChainClient(make_chain_config()) as client:
            ok = await client.check_extrinsic_success("0xhash", 3)
        assert ok is True

    async def test_archive_key_is_redacted_from_connection_error(
        self, install_substrate_module: AsyncMock
    ):
        install_substrate_module.query.side_effect = RuntimeError(
            "failed wss://archive.example?authorization=super-secret"
        )
        config = make_chain_config(
            archive_rpc_url="wss://archive.example",
            archive_rpc_api_key="super-secret",
        )

        async with ChainClient(config) as client:
            with pytest.raises(ChainConnectionError) as exc_info:
                await client.check_extrinsic_success("0xhash", 3)

        assert "super-secret" not in str(exc_info.value)
        assert "<redacted>" in str(exc_info.value)

    async def test_provider_timeout_falls_through_to_next_archive(
        self, install_substrate_module: AsyncMock
    ):
        async def slow_then_succeed(**_kwargs: Any):
            if install_substrate_module.query.await_count == 1:
                await asyncio.sleep(1)
            return MagicMock(value=[make_event_record(3, event_id="ExtrinsicSuccess")])

        install_substrate_module.query.side_effect = slow_then_succeed
        config = make_chain_config(
            public_archive_rpc_urls=(
                "wss://slow.example",
                "wss://healthy.example",
            ),
            archive_rpc_timeout_seconds=0.01,
        )

        async with ChainClient(config) as client:
            ok = await client.check_extrinsic_success("0xhash", 3)

        assert ok is True
        assert install_substrate_module.query.await_count == 2

    async def test_path_authenticated_provider_is_supported(
        self, install_substrate_module: AsyncMock
    ):
        install_substrate_module.query.return_value = MagicMock(
            value=[make_event_record(3, event_id="ExtrinsicSuccess")]
        )
        config = make_chain_config(
            archive_rpc_url="wss://api-bittensor-mainnet.n.dwellir.com",
            archive_rpc_api_key="key with spaces",
            archive_rpc_auth_mode="path",
        )

        async with ChainClient(config) as client:
            await client.check_extrinsic_success("0xhash", 3)

        substrate_factory = sys.modules[
            "async_substrate_interface"
        ].AsyncSubstrateInterface
        substrate_factory.assert_called_once_with(
            url="wss://api-bittensor-mainnet.n.dwellir.com/key%20with%20spaces"
        )


@pytest.mark.usefixtures("install_pylon_module")
class TestGetColdkeyForHotkey:
    """Tests for ChainClient.get_coldkey_for_hotkey (Pylon-gap substrate read)."""

    async def test_returns_coldkey_string(self, install_substrate_module: AsyncMock):
        install_substrate_module.query.return_value = MagicMock(value="5Coldkey")
        async with ChainClient(make_chain_config()) as client:
            coldkey = await client.get_coldkey_for_hotkey("5Hotkey", "0xblock")
        assert coldkey == "5Coldkey"

    async def test_empty_result_raises_not_found(
        self, install_substrate_module: AsyncMock
    ):
        install_substrate_module.query.return_value = MagicMock(value=None)
        async with ChainClient(make_chain_config()) as client:
            with pytest.raises(ExtrinsicNotFoundError):
                await client.get_coldkey_for_hotkey("5Hotkey", "0xblock")

    async def test_timeout_wrapped(self, install_substrate_module: AsyncMock):
        install_substrate_module.query.side_effect = TimeoutError()
        async with ChainClient(make_chain_config()) as client:
            with pytest.raises(ChainTimeoutError):
                await client.get_coldkey_for_hotkey("5Hotkey", "0xblock")

    async def test_connection_error_wrapped(self, install_substrate_module: AsyncMock):
        install_substrate_module.query.side_effect = RuntimeError("boom")
        async with ChainClient(make_chain_config()) as client:
            with pytest.raises(ChainConnectionError):
                await client.get_coldkey_for_hotkey("5Hotkey", "0xblock")


@pytest.mark.usefixtures("install_pylon_module")
class TestGetBlockTimestamp:
    """Tests for ChainClient.get_block_timestamp (Pylon-gap substrate read).

    Substrate ``pallet_timestamp.Now`` is a u64 millisecond unix timestamp;
    the method converts to seconds before returning so downstream code
    never sees the ms representation.
    """

    async def test_returns_seconds_from_milliseconds(
        self, install_substrate_module: AsyncMock
    ):
        install_substrate_module.query.return_value = MagicMock(value=1_700_000_000_456)
        async with ChainClient(make_chain_config()) as client:
            ts = await client.get_block_timestamp("0xblock")
        assert ts == 1_700_000_000

    async def test_none_result_raises_not_found(
        self, install_substrate_module: AsyncMock
    ):
        install_substrate_module.query.return_value = None
        async with ChainClient(make_chain_config()) as client:
            with pytest.raises(ExtrinsicNotFoundError):
                await client.get_block_timestamp("0xblock")
