"""Host memory admission and its inverse, the fix path operators are told."""

from __future__ import annotations

from ditto_screening_protocol.runtime_envelope import (
    required_host_memory_mib,
    runtime_envelope,
)

_RESERVE = 1024
_HEADROOM = 1024


def test_one_slot_floor_needs_less_than_the_reserve_rule() -> None:
    # A host above one cap plus headroom keeps one slot even under the reserve.
    assert (
        required_host_memory_mib(
            1, 8192, reserve_mib=4096, single_slot_headroom_mib=1024
        )
        == 9216
    )
    assert (
        required_host_memory_mib(
            0, 8192, reserve_mib=_RESERVE, single_slot_headroom_mib=_HEADROOM
        )
        == 0
    )


def test_live_hosts_at_the_former_8192_cap() -> None:
    """The SN-488 fleet at the old cap: 12 of 40 slots, and what 8 slots needed."""
    envelope = runtime_envelope()
    assert {
        mib: envelope.memory_admitted_slots(mib, 8192)
        for mib in (7934, 15987, 32099, 64085)
    } == {7934: 0, 15987: 1, 32099: 3, 64085: 7}
    assert envelope.host_memory_required_mib(8, 8192) == 66560
    assert envelope.host_memory_required_mib(1, 8192) == 9216


# SN-488 host memory from get_validator_capacity, Nov 22 11:46 AM ET.
_SN488_HOSTS = {
    "5CFtzzb4": 15987,
    "5Cg3DiRf": 7934,
    "5CqJAjSj": 15990,
    "5HEouuDa": 32099,
    "5HT9U1J8": 64085,
}
_CONFIGURED_SLOTS = 8
