"""Release-policy history and winner-emission proofs, as production writes them."""

from __future__ import annotations

import hashlib
from datetime import datetime
from uuid import UUID

from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession

from ditto.db.models import (
    Agent,
    ArtifactReleaseSettingsRevision,
    SourceEmissionPayout,
    SourceEmissionPayoutResolution,
)
from ditto.db.queries.king_reign import KingEmissionProof, record_emission_confirmed


async def record_collected_proof(
    session: AsyncSession,
    *,
    agent_id: UUID,
    confirmed_at: datetime,
    recorded_at: datetime | None = None,
) -> None:
    """Attribute the payout at ``confirmed_at`` to a crowned agent.

    ``recorded_at`` is when the collector wrote the proof (default: at once).
    The release clock's anchor and the recording time are separate facts.
    """
    agent = await session.get(Agent, agent_id)
    assert agent is not None
    recorded = recorded_at or confirmed_at
    block_hash = "0x" + hashlib.sha256(f"{agent_id}{confirmed_at}".encode()).hexdigest()
    session.add(
        SourceEmissionPayout(
            netuid=118,
            block_hash=block_hash,
            block=100,
            proof={"receipt": {"block_timestamp": confirmed_at.timestamp()}},
            created_at=recorded,
        )
    )
    session.add(
        SourceEmissionPayoutResolution(
            netuid=118,
            block_hash=block_hash,
            agent_id=agent_id,
            artifact_sha256=agent.sha256,
            proof={},
            created_at=recorded,
        )
    )
    await record_emission_confirmed(
        session,
        agent_id=agent_id,
        proof=KingEmissionProof(confirmed_at, 100, block_hash, 1, "digest"),
    )
    await session.flush()


async def set_release_policy_history(
    session: AsyncSession, *revisions: tuple[datetime, str, int]
) -> None:
    """Make ``(created_at, disclosure, embargo_hours)`` the whole history,
    replacing any revision a data migration seeded."""
    await session.execute(delete(ArtifactReleaseSettingsRevision))
    parent = 0
    for created_at, disclosure, embargo_hours in revisions:
        row = ArtifactReleaseSettingsRevision(
            parent_revision=parent,
            disclosure=disclosure,
            embargo_hours=embargo_hours,
            reason="test revision",
            actor="test",
            created_at=created_at,
        )
        session.add(row)
        await session.flush()
        parent = row.revision
