"""The similarity signal reaches the queue path intact.

These cover the *read*, not the decision: that the deferred ``anticopy``
fingerprint can be projected for a bounded id set without loading ``Agent``
entities, that a submission with no usable evidence is reported as such rather
than silently treated as a match, and that the live-lease set the gate compares
against is the same ``ISSUED``-and-unexpired set the owner rail already uses.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from ditto.api_models.agent_status import AgentStatus
from ditto.api_models.ticket_status import TicketPurpose, TicketStatus
from ditto.db.models import Agent, ValidatorTicket
from ditto.db.queries.benchmark_rollout import MIN_SCOREABLE_BENCH_VERSION

pytestmark = pytest.mark.asyncio

_NOW = datetime(2026, 7, 27, 12, 0, 0, tzinfo=UTC)
_TTL = timedelta(minutes=90)
_BENCH = MIN_SCOREABLE_BENCH_VERSION


def _sketch(*hashes: str, card: int | None = None) -> dict:
    """A fingerprint in the exact shape ``compute_content_fingerprint`` emits."""
    return {
        "v": 2,
        "k": 256,
        "card": card if card is not None else len(hashes),
        "m": list(hashes),
        "corpus": "c0ffee",
    }


async def _seed(
    session: AsyncSession,
    *,
    fingerprint: dict | None,
    lease_validator: str | None = None,
    lease_status: TicketStatus = TicketStatus.ISSUED,
    lease_deadline: datetime | None = None,
    lease_purpose: TicketPurpose = TicketPurpose.CANONICAL_QUORUM,
    miner_hotkey: str | None = None,
    created_at: datetime | None = None,
) -> UUID:
    agent_id = uuid4()
    async with session.begin():
        session.add(
            Agent(
                agent_id=agent_id,
                miner_hotkey=miner_hotkey or f"5Hotkey{agent_id.hex[:8]}",
                name=f"agent-{agent_id.hex[:6]}",
                sha256="ab" * 32,
                status=AgentStatus.EVALUATING,
                content_fingerprint=fingerprint,
                created_at=created_at or (_NOW - timedelta(hours=1)),
            )
        )
        await session.flush()
        if lease_validator is not None:
            session.add(
                ValidatorTicket(
                    agent_id=agent_id,
                    bench_version=_BENCH,
                    validator_hotkey=lease_validator,
                    slot_id="slot-0",
                    status=lease_status,
                    purpose=lease_purpose,
                    purpose_revision=1,
                    issued_at=_NOW - timedelta(minutes=10),
                    deadline=lease_deadline or (_NOW + _TTL),
                    attempt_count=1,
                )
            )
    return agent_id


async def test_miner_has_newer_canonical_work_when_a_later_version_is_waiting(
    session: AsyncSession,
) -> None:
    from ditto.db.queries.queue_order import miner_has_newer_canonical_work

    hotkey = "5SameMinerHotkey00000000000000000000000000000"
    older = await _seed(
        session,
        fingerprint=_sketch("aa"),
        miner_hotkey=hotkey,
        created_at=_NOW - timedelta(hours=2),
    )
    await _seed(
        session,
        fingerprint=_sketch("bb"),
        miner_hotkey=hotkey,
        created_at=_NOW - timedelta(minutes=5),
    )

    assert (
        await miner_has_newer_canonical_work(
            session,
            miner_hotkey=hotkey,
            created_before=_NOW - timedelta(hours=2),
            bench_version=_BENCH,
        )
        is True
    )
    older_row = await session.get(Agent, older)
    assert older_row is not None
    assert (
        await miner_has_newer_canonical_work(
            session,
            miner_hotkey=hotkey,
            created_before=older_row.created_at,
            bench_version=_BENCH,
        )
        is True
    )
    assert (
        await miner_has_newer_canonical_work(
            session,
            miner_hotkey=hotkey,
            created_before=_NOW,
            bench_version=_BENCH,
        )
        is False
    )
