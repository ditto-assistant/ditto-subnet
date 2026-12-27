"""Unit tests for :mod:`ditto.miner_cli.factory`."""

from __future__ import annotations

import argparse

import pytest

from ditto.miner_cli.factory import create_miner_cli_config


def make_ns(**overrides: object) -> argparse.Namespace:
    """Build an :class:`argparse.Namespace` with sensible defaults for tests."""
    base: dict[str, object] = {"network": "finney"}
    base.update(overrides)
    return argparse.Namespace(**base)


class TestCreateMinerCliConfig:
    def test_unknown_network_raises(self) -> None:
        from ditto.miner_cli.errors import NetworkResolutionError

        with pytest.raises(NetworkResolutionError):
            create_miner_cli_config(make_ns(network="bogus"))


class TestChainEndpointOverride:
    """`args.chain_endpoint` must thread into ``MinerCliConfig.chain_endpoint``
    unchanged when set, and normalise to ``None`` when absent or empty."""

    def test_chain_endpoint_threads_through(self) -> None:
        ns = make_ns(network="local", chain_endpoint="ws://example.org:9944")
        config = create_miner_cli_config(ns)
        assert config.chain_endpoint == "ws://example.org:9944"
