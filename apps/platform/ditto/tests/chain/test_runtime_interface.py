"""Runtime upgrades admitted by consumed interface, not by WASM artifact."""

from unittest.mock import AsyncMock

import pytest

from ditto.chain import audited_runtime_interfaces, source_emission_verifier
from ditto.chain.errors import ChainConnectionError
from ditto.chain.runtime_interface import (
    metadata_at,
    runtime_interface,
)
from ditto.chain.source_emission_verifier import (
    admit_runtime,
)
from ditto.tests.chain.runtime_metadata import (
    clone,
    entry,
    metadata,
)

UPGRADE = "0x" + "ab" * 32
# Captured before the autouse fixture swaps in the synthetic pin.
PINNED = audited_runtime_interfaces.AUDITED_RUNTIME_INTERFACES


@pytest.fixture(autouse=True)
def audited(monkeypatch: pytest.MonkeyPatch) -> None:
    """Pin the synthetic interface as the only audited one, for every test."""
    interface = runtime_interface(metadata())
    monkeypatch.setattr(
        audited_runtime_interfaces,
        "AUDITED_RUNTIME_INTERFACES",
        {interface.digest: ("vTest", interface)},
    )
    monkeypatch.setattr(source_emission_verifier, "_INTERFACE_ADMISSIONS", {})


async def test_missing_metadata_is_a_connection_fault() -> None:
    substrate = AsyncMock()
    substrate.get_block_metadata.return_value = None
    with pytest.raises(ChainConnectionError, match="no runtime metadata"):
        await metadata_at(substrate, "h1")


async def test_changed_interface_is_refused_and_not_cached() -> None:
    changed = clone(metadata())
    entry(changed, "SubtensorModule", "Active").update(modifier="Optional")
    substrate = AsyncMock()
    substrate.get_block_metadata.return_value = changed
    for _ in range(2):
        with pytest.raises(
            ValueError,
            match=f"not audited: {UPGRADE} .*storage:SubtensorModule.Active",
        ):
            await admit_runtime(substrate, code_hash=UPGRADE, at="h1")
    assert substrate.get_block_metadata.await_count == 2


async def test_unavailable_metadata_retries_as_a_connection_fault() -> None:
    substrate = AsyncMock()
    substrate.get_block_metadata.side_effect = OSError("archive dropped")
    with pytest.raises(ChainConnectionError):
        await admit_runtime(substrate, code_hash=UPGRADE, at="h1")
    assert source_emission_verifier._INTERFACE_ADMISSIONS == {}


@pytest.mark.parametrize("code_hash", [None, "", "abc", 7])
async def test_malformed_fingerprint_is_refused(code_hash) -> None:
    with pytest.raises(ValueError, match="not audited"):
        await admit_runtime(AsyncMock(), code_hash=code_hash, at="h1")
