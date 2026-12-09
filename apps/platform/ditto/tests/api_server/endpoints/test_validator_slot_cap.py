"""The operator slot cap that bounds concurrent benchmark leases per validator.

Validators advertise the slot capacity their host can offer; how much of that
the fleet actually uses is an operator decision that must be changeable from
backroom without a release. These tests pin the decision boundary itself --
how many concurrent leases are served, and what happens when the inputs are
missing or malformed -- because the failure mode of getting it wrong is
fleet-wide.

They call the endpoint's own :func:`_slot_cap_declines` rather than restating
the rule inline. An inline restatement is what let #454's assertion drift a
whole release behind the code it claimed to cover.
"""

from __future__ import annotations

from collections.abc import Collection
from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock
from uuid import uuid4

from sqlalchemy.ext.asyncio import AsyncSession

from ditto.api_models.screener import SCREENING_POLICY_VERSION
from ditto.api_models.validator_slot_settings import (
    CEILING_DISABLED,
    ValidatorSlotSettings,
)
from ditto.api_server.endpoints.validator import (
    _heartbeat_resource_sample,
    _held_lease_slots,
    _slot_cap_declines,
    _validator_slot_settings,
)
from ditto.api_server.validator_slot_settings import (
    DEFAULT_SETTINGS,
    HostResourceSample,
    allowed_slot_count,
)
from ditto.db.models import Agent, AgentStatus, TicketStatus, ValidatorTicket

_HOTKEY = "5SlotCapValidatorHotkeyAAAAAAAAAAAAAAAAAAAAAAAAAA"
_OTHER_HOTKEY = "5SlotCapOtherValidatorHotkeyBBBBBBBBBBBBBBBBBBBBB"


def _sample(
    *, cpu: int | None = None, memory: int | None = None, disk: int | None = None
) -> HostResourceSample:
    """One heartbeat's host readings, defaulting every unnamed one to unknown."""
    return HostResourceSample(cpu_percent=cpu, memory_percent=memory, disk_percent=disk)


def _serves(
    slot_id: str, *, allowed: int, held: Collection[str] = (), running: bool = False
) -> bool:
    """The endpoint's own decision, inverted for readability."""
    return not _slot_cap_declines(
        slot_id=slot_id,
        slot_running_benchmark=running,
        allowed_slots=allowed,
        held_slots=held,
    )


class TestSlotOrdinal:
    def test_ordinals_outside_the_wire_contract_are_declined(self) -> None:
        """``^slot-[0-7]$`` is the protocol; nothing past it may hold a lease."""
        assert not _serves("slot-8", allowed=8)


class TestDiskCeiling:
    def test_the_breaker_can_only_reduce_never_raise(self) -> None:
        settings = ValidatorSlotSettings(
            max_concurrent_slots=1,
            disk_percent_ceiling=90,
            resource_block_percent_ceiling=CEILING_DISABLED,
        )

        assert (
            allowed_slot_count(settings, advertised_slots=1, sample=_sample(disk=95))
            == 1
        )


class TestHeartbeatResourceSample:
    def test_reads_the_reported_percentage(self) -> None:
        heartbeat = MagicMock(system_metrics={"disk_percent": 80})

        assert _heartbeat_resource_sample(heartbeat).disk_percent == 80


class TestResolverFailsClosed:
    async def test_a_missing_resolver_uses_the_conservative_default(self) -> None:
        """A DB or wiring failure must never uncap the fleet."""
        request = MagicMock()
        request.app.state = MagicMock(spec=[])

        assert await _validator_slot_settings(request) == DEFAULT_SETTINGS


class TestHeldLeaseSlots:
    """What the cap counts against: live leases, read from the ticket ledger.

    The gate runs *upstream* of the overdue sweep, so the query cannot lean on
    ``status`` alone -- an expired lease that no poll has swept yet is free
    capacity, and charging it would leave a validator short a slot for as long
    as the sweep lagged.
    """

    async def _seed(self, session: AsyncSession, *, now: datetime) -> None:
        agents = [uuid4() for _ in range(4)]
        for index, agent_id in enumerate(agents):
            session.add(
                Agent(
                    agent_id=agent_id,
                    miner_hotkey=f"slot-cap-miner-{index}",
                    name=f"slot-cap-agent-{index}",
                    sha256=f"{index}" * 64,
                    status=AgentStatus.EVALUATING,
                    screening_policy_version=SCREENING_POLICY_VERSION,
                )
            )
        session.add_all(
            [
                ValidatorTicket(
                    agent_id=agents[0],
                    bench_version=7,
                    validator_hotkey=_HOTKEY,
                    slot_id="slot-1",
                    status=TicketStatus.ISSUED,
                    issued_at=now - timedelta(minutes=5),
                    deadline=now + timedelta(minutes=60),
                    attempt_count=1,
                ),
                ValidatorTicket(
                    agent_id=agents[1],
                    bench_version=7,
                    validator_hotkey=_HOTKEY,
                    slot_id="slot-2",
                    status=TicketStatus.ISSUED,
                    issued_at=now - timedelta(minutes=5),
                    deadline=now + timedelta(minutes=60),
                    attempt_count=1,
                ),
                # Overdue but unswept: not occupied capacity.
                ValidatorTicket(
                    agent_id=agents[2],
                    bench_version=7,
                    validator_hotkey=_HOTKEY,
                    slot_id="slot-3",
                    status=TicketStatus.ISSUED,
                    issued_at=now - timedelta(hours=3),
                    deadline=now - timedelta(minutes=1),
                    attempt_count=1,
                ),
                # Another validator's lease must not be charged to this one.
                ValidatorTicket(
                    agent_id=agents[3],
                    bench_version=7,
                    validator_hotkey=_OTHER_HOTKEY,
                    slot_id="slot-0",
                    status=TicketStatus.ISSUED,
                    issued_at=now - timedelta(minutes=5),
                    deadline=now + timedelta(minutes=60),
                    attempt_count=1,
                ),
            ]
        )
        await session.flush()

    async def test_counts_only_this_validators_unexpired_leases(
        self, session: AsyncSession
    ) -> None:
        now = datetime.now(UTC)
        await self._seed(session, now=now)

        assert await _held_lease_slots(session, validator_hotkey=_HOTKEY, now=now) == {
            "slot-1",
            "slot-2",
        }
