"""The retired-era floor, asserted at the storage layer.

Every test here writes through a real Postgres and checks the DATABASE's
answer, not the API's. That distinction is the point of the change: v2-v5 were
already unreachable through three forward-only application guards, and v6 was
unreachable only because a runtime setting shipped ``False``. Both are
statements about code that the next refactor can move -- and one of them
already had: the source-backfill resume path sat above the very gate that was
supposed to stop it, so v6 leases renewed themselves in production with no
rollout open and no flag set.

So these tests deliberately bypass the API and insert rows directly. If a
future change re-opens a retired era anywhere in the application, the ledger
still refuses to record it.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from sqlalchemy.ext.asyncio import AsyncSession

from ditto.api_models.agent_status import AgentStatus
from ditto.api_models.screener import SCREENING_POLICY_VERSION
from ditto.api_models.ticket_status import TicketPurpose, TicketStatus
from ditto.db.models import Agent, Score, ValidatorTicket

_NOW = datetime(2026, 7, 28, 12, 0, 0, tzinfo=UTC)
_HOTKEY = "5Validator"


async def _seed_agent(session: AsyncSession) -> UUID:
    aid = uuid4()
    async with session.begin():
        session.add(
            Agent(
                agent_id=aid,
                miner_hotkey="5Miner",
                name=f"agent-{aid.hex[:8]}",
                sha256="ab" * 32,
                status=AgentStatus.SCORED,
                screening_policy_version=SCREENING_POLICY_VERSION,
                created_at=_NOW,
            )
        )
    return aid


def _score(agent_id: UUID, bench_version: int, *, hotkey: str = _HOTKEY) -> Score:
    return Score(
        agent_id=agent_id,
        bench_version=bench_version,
        validator_hotkey=hotkey,
        run_id=f"run-{bench_version}-{hotkey}",
        signature="aa",
        seed=8675309,
        composite=0.5,
        tool_mean=0.5,
        memory_mean=0.5,
        median_ms=100,
        n=114,
        details={"bench_version": bench_version},
        generated_at=_NOW,
    )


def _ticket(
    agent_id: UUID, bench_version: int, *, status: TicketStatus = TicketStatus.ISSUED
) -> ValidatorTicket:
    return ValidatorTicket(
        agent_id=agent_id,
        bench_version=bench_version,
        validator_hotkey=_HOTKEY,
        status=status,
        purpose=TicketPurpose.CANONICAL_QUORUM,
        purpose_revision=1,
        issued_at=_NOW,
        deadline=_NOW + timedelta(minutes=90),
        attempt_count=1,
    )
