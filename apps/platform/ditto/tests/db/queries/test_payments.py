"""Unit tests for :mod:`ditto.db.queries.payments`.

The happy path runs against SQLite-in-memory so the ORM mapping is
exercised real. The replay-dispatch branches need an asyncpg-specific
``UniqueViolationError`` wrapped in :class:`SAIntegrityError`; SQLite
cannot reproduce that shape, so those branches use a mocked session
that raises the synthetic exception directly. Both layers together
cover the dispatch + the actual row write.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from asyncpg.exceptions import (
    ForeignKeyViolationError,
    UniqueViolationError,
)
from sqlalchemy.exc import IntegrityError as SAIntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from ditto.api_server.payment_verifier import PaymentReplayedError, VerifiedPayment
from ditto.db import IntegrityError as DbIntegrityError
from ditto.db.models import Agent
from ditto.db.queries.agents import insert_agent
from ditto.db.queries.payments import (
    _PAYMENT_REPLAY_CONSTRAINT,
    get_same_owner_agent_by_sha,
    insert_evaluation_payment,
)


def _make_verified(**overrides: Any) -> VerifiedPayment:
    base: dict[str, Any] = {
        "block_hash": "0xblock",
        "extrinsic_index": 3,
        "miner_hotkey": "5HKAlphaHotkey",
        "miner_coldkey": "5CKAlphaColdkey",
        "amount_rao": 5_000_000_000,
        "tao_usd_rate": Decimal("400"),
        "dest_address": "5DestAddress",
        "block_timestamp": datetime(2026, 5, 19, 12, 0, tzinfo=UTC),
    }
    base.update(overrides)
    return VerifiedPayment(**base)


def _make_unique_violation(
    *, constraint_name: str | None = _PAYMENT_REPLAY_CONSTRAINT
) -> UniqueViolationError:
    err = UniqueViolationError("duplicate key value")
    # asyncpg populates ``constraint_name`` from the wire protocol; set
    # it directly here so the dispatch sees the expected shape.
    err.constraint_name = constraint_name  # type: ignore[assignment]
    return err


def _wrap_in_sa(asyncpg_err: Exception) -> SAIntegrityError:
    """Mimic SA's asyncpg dialect: ``e.orig`` is SA's own wrapper, the
    asyncpg exception lives on ``e.orig.__cause__``. The dispatch under
    test reads ``e.orig.__cause__`` so the synthetic must match.
    """

    class _SAWrappedIntegrity(Exception):
        pass

    wrapper = _SAWrappedIntegrity("wrapped")
    wrapper.__cause__ = asyncpg_err
    return SAIntegrityError(statement="...", params=(), orig=wrapper)


def _mock_session(flush_side_effect: BaseException | None = None) -> MagicMock:
    """A MagicMock standing in for AsyncSession.

    Configured so ``session.add(...)`` accepts anything (the ORM row),
    ``await session.flush()`` raises whatever the test passed in.
    """
    session = MagicMock(spec=AsyncSession)
    session.add = MagicMock(return_value=None)
    # The cross-lane proof lock and the generator-lane lookup (no row).
    session.execute = AsyncMock(return_value=None)
    session.scalar = AsyncMock(return_value=None)
    if flush_side_effect is not None:
        session.flush = AsyncMock(side_effect=flush_side_effect)
    else:
        session.flush = AsyncMock(return_value=None)
    return session


async def test_owner_sha_lookup_crosses_hotkeys_without_crossing_owners(
    session: AsyncSession,
) -> None:
    owner = "5CKAlphaColdkey"
    other_owner = "5CKBetaColdkey"
    agent_ids = [uuid4() for _ in range(3)]
    sha256 = "ab" * 32
    async with session.begin():
        for index, coldkey in enumerate((other_owner, owner, owner)):
            verified = _make_verified(
                block_hash=f"0x{index + 1:064x}",
                miner_hotkey=f"5HKHashScope{index}",
                miner_coldkey=coldkey,
            )
            await insert_agent(
                session,
                agent_id=agent_ids[index],
                miner_hotkey=verified.miner_hotkey,
                name=f"sha-scope-{index}",
                sha256=sha256,
                size_bytes=10,
            )
            agent = await session.get(Agent, agent_ids[index])
            assert agent is not None
            agent.created_at = datetime(2026, 9, 28, 12, tzinfo=UTC) + timedelta(
                minutes=index
            )
            await insert_evaluation_payment(
                session, verified=verified, agent_id=agent_ids[index]
            )

    duplicate = await get_same_owner_agent_by_sha(
        session, miner_coldkey=owner, sha256=sha256
    )
    assert duplicate is not None
    assert duplicate.agent_id == agent_ids[1]
    assert (
        await get_same_owner_agent_by_sha(
            session, miner_coldkey="5CKUnrelatedColdkey", sha256=sha256
        )
        is None
    )
    assert (
        await get_same_owner_agent_by_sha(
            session, miner_coldkey=owner, sha256="cd" * 32
        )
        is None
    )


class TestInsertEvaluationPaymentReplayDispatch:
    async def test_pk_collision_raises_payment_replayed(self):
        session = _mock_session(flush_side_effect=_wrap_in_sa(_make_unique_violation()))
        verified = _make_verified()

        with pytest.raises(PaymentReplayedError, match="block_hash=0xblock"):
            await insert_evaluation_payment(
                session, verified=verified, agent_id=uuid4()
            )


class TestInsertEvaluationPaymentOtherConstraints:
    async def test_unique_violation_with_none_constraint_name_falls_through(self):
        """``constraint_name`` can be ``None`` on edge driver paths; the
        ``getattr(..., "") or ""`` guard treats it as 'not the replay
        constraint' so we re-raise as a generic integrity error rather
        than crash on ``None == "..."``."""
        session = _mock_session(
            flush_side_effect=_wrap_in_sa(_make_unique_violation(constraint_name=None))
        )

        with pytest.raises(DbIntegrityError):
            await insert_evaluation_payment(
                session, verified=_make_verified(), agent_id=uuid4()
            )

    async def test_foreign_key_violation_falls_through(self):
        """FK violation indicates the agent insert never landed; that is a
        programmer bug in this codebase, not a miner-facing event."""
        fk_err = ForeignKeyViolationError("fk violation")
        session = _mock_session(flush_side_effect=_wrap_in_sa(fk_err))

        with pytest.raises(DbIntegrityError):
            await insert_evaluation_payment(
                session, verified=_make_verified(), agent_id=uuid4()
            )
