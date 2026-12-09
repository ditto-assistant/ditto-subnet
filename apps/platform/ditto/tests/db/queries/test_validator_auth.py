"""Real-Postgres replay-guard and janitor concurrency tests."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ditto.db.queries.validator_auth import (
    VALIDATOR_NONCE_JANITOR_LOCK_KEY,
    ValidatorRequestReplayError,
    consume_validator_nonce,
    delete_expired_validator_nonces,
    nonce_expires_at,
)


def test_non_positive_max_age_is_rejected() -> None:
    now = datetime(2026, 10, 14, 12, tzinfo=UTC)
    with pytest.raises(ValueError, match="positive"):
        nonce_expires_at(now=now, requested_at=now, max_age=timedelta(0))


def test_naive_nonce_time_is_rejected() -> None:
    now = datetime(2026, 10, 14, 12, tzinfo=UTC)
    with pytest.raises(ValueError, match="timezone-aware"):
        nonce_expires_at(
            now=now,
            requested_at=datetime(2026, 10, 14, 12),
            max_age=timedelta(minutes=2),
        )


async def test_expired_guard_still_rejects_replay_until_janitor_deletes_it(
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    nonce = uuid4()
    used_at = datetime.now(UTC) - timedelta(minutes=10)
    async with session_maker() as session, session.begin():
        await consume_validator_nonce(
            session,
            nonce=nonce,
            validator_hotkey="5ReplayGuard",
            now=used_at,
            expires_at=used_at + timedelta(minutes=5),
        )

    async with session_maker() as session, session.begin():
        with pytest.raises(ValidatorRequestReplayError):
            await consume_validator_nonce(
                session,
                nonce=nonce,
                validator_hotkey="5ReplayGuard",
                now=datetime.now(UTC),
                expires_at=datetime.now(UTC) + timedelta(minutes=5),
            )

    async with session_maker() as session, session.begin():
        assert (
            await delete_expired_validator_nonces(
                session, now=datetime.now(UTC), limit=1
            )
            == 1
        )


async def test_busy_janitor_does_not_wait_or_multiply_the_batch(
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    async with session_maker() as holder:
        await holder.begin()
        await holder.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:lock_key, 0))"),
            {"lock_key": VALIDATOR_NONCE_JANITOR_LOCK_KEY},
        )
        async with session_maker() as contender, contender.begin():
            assert (
                await delete_expired_validator_nonces(
                    contender, now=datetime.now(UTC), limit=100
                )
                is None
            )
        await holder.rollback()
