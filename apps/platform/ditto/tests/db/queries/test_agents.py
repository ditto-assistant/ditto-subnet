"""Unit tests for :mod:`ditto.db.queries.agents`.

Exercises the real ORM + SQLite-in-memory engine so the
``session.add`` -> ``session.flush`` -> constraint-trip path is real,
not mocked. SQLite enforces UNIQUE + NOT NULL the same way Postgres
does, which is all this module's dispatch needs.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from ditto.db import IntegrityError as DbIntegrityError
from ditto.db.models import Agent, AgentStatus, EvaluationPayment
from ditto.db.queries.agents import (
    SubmissionCooldownError,
    enforce_submission_cooldown,
    get_latest_agent_by_hotkey,
    insert_agent,
    resolve_review,
)


def _make_kwargs(**overrides: object) -> dict[str, object]:
    base: dict[str, object] = {
        "agent_id": uuid4(),
        "miner_hotkey": "5HKAlphaHotkey",
        "name": "alpha-agent",
        "sha256": "deadbeef" * 8,
        "size_bytes": 524288,
    }
    base.update(overrides)
    return base


async def _seed_agent(
    session: AsyncSession,
    *,
    agent_id: UUID | None = None,
    miner_hotkey: str = "5HKAlphaHotkey",
    name: str = "alpha-agent",
    sha256: str = "deadbeef" * 8,
    status: AgentStatus = AgentStatus.UPLOADED,
    created_at: datetime | None = None,
) -> Agent:
    """Insert one ``agents`` row and return it.

    Overrides ``created_at`` explicitly when the test needs to control
    ordering, otherwise lets the schema default fire.
    """
    row = Agent(
        agent_id=agent_id or uuid4(),
        miner_hotkey=miner_hotkey,
        name=name,
        sha256=sha256,
        status=status,
    )
    if created_at is not None:
        row.created_at = created_at
    async with session.begin():
        session.add(row)
    return row


async def _seed_payment_owner(
    session: AsyncSession,
    *,
    agent: Agent,
    miner_coldkey: str = "5CKOwner",
) -> None:
    async with session.begin():
        session.add(
            EvaluationPayment(
                block_hash="0x" + agent.agent_id.hex,
                extrinsic_index=0,
                agent_id=agent.agent_id,
                miner_hotkey=agent.miner_hotkey,
                miner_coldkey=miner_coldkey,
                amount_rao=1,
                dest_address="5Destination",
                timestamp=datetime.now(UTC),
            )
        )


class TestSubmissionCooldown:
    async def test_rejects_until_one_hour_after_latest_submission(
        self, session: AsyncSession
    ) -> None:
        now = datetime.now(UTC)
        agent = await _seed_agent(session, created_at=now - timedelta(minutes=15))
        await _seed_payment_owner(session, agent=agent)

        with pytest.raises(SubmissionCooldownError) as info:
            async with session.begin():
                await enforce_submission_cooldown(
                    session,
                    miner_coldkey="5CKOwner",
                    cooldown=timedelta(hours=1),
                )

        assert info.value.retry_at >= now + timedelta(minutes=44)

    async def test_allows_after_one_hour(self, session: AsyncSession) -> None:
        agent = await _seed_agent(
            session,
            created_at=datetime.now(UTC) - timedelta(hours=1, seconds=1),
        )
        await _seed_payment_owner(session, agent=agent)

        async with session.begin():
            await enforce_submission_cooldown(
                session,
                miner_coldkey="5CKOwner",
                cooldown=timedelta(hours=1),
            )


class TestInsertAgentConstraintViolations:
    async def test_duplicate_agent_id_rejected(self, session: AsyncSession):
        agent_id = uuid4()
        async with session.begin():
            await insert_agent(session, **_make_kwargs(agent_id=agent_id))  # type: ignore[arg-type]

        with pytest.raises(DbIntegrityError):
            async with session.begin():
                await insert_agent(session, **_make_kwargs(agent_id=agent_id))  # type: ignore[arg-type]


class TestGetLatestAgentByHotkey:
    async def test_returns_none_when_no_match(self, session: AsyncSession):
        result = await get_latest_agent_by_hotkey(
            session, miner_hotkey="5HKHotkeyWithNoAgents"
        )
        assert result is None


async def _seed_held(session: AsyncSession, *, dup_of: UUID) -> Agent:
    agent = await _seed_agent(session, status=AgentStatus.ATH_PENDING_REVIEW)
    async with session.begin():
        agent.duplicate_of = dup_of
        agent.review_reason = "exact sha256 match"
    return agent


class TestResolveReview:
    async def test_clear_returns_to_scored_and_wipes_record(
        self, session: AsyncSession
    ):
        original = await _seed_agent(session)
        held = await _seed_held(session, dup_of=original.agent_id)
        async with session.begin():
            updated = await resolve_review(
                session, agent_id=held.agent_id, decision=AgentStatus.SCORED
            )
        assert updated is not None
        assert updated.status == AgentStatus.SCORED
        assert updated.duplicate_of is None
        assert updated.review_reason is None

    async def test_unknown_agent_returns_none(self, session: AsyncSession):
        async with session.begin():
            result = await resolve_review(
                session, agent_id=uuid4(), decision=AgentStatus.SCORED
            )
        assert result is None

    async def test_not_held_agent_raises(self, session: AsyncSession):
        agent = await _seed_agent(session, status=AgentStatus.SCORED)
        with pytest.raises(ValueError, match="not ath_pending_review"):
            async with session.begin():
                await resolve_review(
                    session, agent_id=agent.agent_id, decision=AgentStatus.SCORED
                )

    async def test_invalid_decision_raises(self, session: AsyncSession):
        original = await _seed_agent(session)
        held = await _seed_held(session, dup_of=original.agent_id)
        with pytest.raises(ValueError, match="scored or banned"):
            async with session.begin():
                await resolve_review(
                    session, agent_id=held.agent_id, decision=AgentStatus.LIVE
                )
