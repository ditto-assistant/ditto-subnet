"""Reads and mutations for miner hotkey/coldkey ↔ Ditto links and attempts."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import TYPE_CHECKING
from uuid import UUID, uuid4

from sqlalchemy import select, text, update
from sqlalchemy.dialects.postgresql import insert

from ditto.db.models import (
    ColdkeyDittoLink,
    ColdkeyDittoLinkNonce,
    MinerDittoLink,
    MinerDittoLinkAttempt,
)

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

# Coldkey signatures are accepted up to 24h old + 5m future skew. Keep consumed
# nonces beyond that full replay window (25h 5m) so pruning can never drop a
# nonce while its signature would still verify.
COLDKEY_NONCE_RETENTION = timedelta(hours=25, minutes=5)
COLDKEY_NONCE_PRUNE_BATCH_SIZE = 100


async def get_link(session: AsyncSession, *, hotkey: str) -> MinerDittoLink | None:
    """The link row for ``hotkey`` whether or not it is revoked."""
    return await session.get(MinerDittoLink, hotkey)


async def get_active_link(
    session: AsyncSession, *, hotkey: str
) -> MinerDittoLink | None:
    row = await get_link(session, hotkey=hotkey)
    if row is None or row.revoked_at is not None:
        return None
    return row


async def get_coldkey_link(
    session: AsyncSession, *, coldkey: str
) -> ColdkeyDittoLink | None:
    """The link row for ``coldkey`` whether or not it is revoked."""
    return await session.get(ColdkeyDittoLink, coldkey)


async def get_active_coldkey_link(
    session: AsyncSession, *, coldkey: str
) -> ColdkeyDittoLink | None:
    row = await get_coldkey_link(session, coldkey=coldkey)
    if row is None or row.revoked_at is not None:
        return None
    return row


async def list_links_for_user(
    session: AsyncSession, *, ditto_user_id: str
) -> list[MinerDittoLink]:
    """Every hotkey currently linked to one Ditto account (multi-hotkey view)."""
    stmt = (
        select(MinerDittoLink)
        .where(
            MinerDittoLink.ditto_user_id == ditto_user_id,
            MinerDittoLink.revoked_at.is_(None),
        )
        .order_by(MinerDittoLink.created_at)
    )
    return list((await session.execute(stmt)).scalars().all())


async def list_coldkey_links_for_user(
    session: AsyncSession, *, ditto_user_id: str
) -> list[ColdkeyDittoLink]:
    """Every coldkey currently linked to one Ditto account."""
    stmt = (
        select(ColdkeyDittoLink)
        .where(
            ColdkeyDittoLink.ditto_user_id == ditto_user_id,
            ColdkeyDittoLink.revoked_at.is_(None),
        )
        .order_by(ColdkeyDittoLink.created_at)
    )
    return list((await session.execute(stmt)).scalars().all())


async def upsert_link(
    session: AsyncSession,
    *,
    hotkey: str,
    ditto_user_id: str,
    ditto_email: str | None,
    miner_coldkey: str | None,
    linked_via: str,
    session_id: UUID | None,
    now: datetime,
    granted_scopes: str = "openid email",
    credits_spend_enabled: bool = False,
) -> MinerDittoLink:
    """Bind ``hotkey`` to ``ditto_user_id``, replacing any previous or revoked link."""
    insert_stmt = insert(MinerDittoLink).values(
        miner_hotkey=hotkey,
        ditto_user_id=ditto_user_id,
        ditto_email=ditto_email,
        miner_coldkey=miner_coldkey,
        granted_scopes=granted_scopes,
        credits_spend_enabled=credits_spend_enabled,
        linked_via=linked_via,
        session_id=session_id,
        created_at=now,
        updated_at=now,
        revoked_at=None,
    )
    upsert_stmt = insert_stmt.on_conflict_do_update(
        index_elements=[MinerDittoLink.miner_hotkey],
        set_={
            "ditto_user_id": insert_stmt.excluded.ditto_user_id,
            "ditto_email": insert_stmt.excluded.ditto_email,
            "miner_coldkey": insert_stmt.excluded.miner_coldkey,
            "granted_scopes": insert_stmt.excluded.granted_scopes,
            "credits_spend_enabled": insert_stmt.excluded.credits_spend_enabled,
            "linked_via": insert_stmt.excluded.linked_via,
            "session_id": insert_stmt.excluded.session_id,
            "updated_at": insert_stmt.excluded.updated_at,
            "revoked_at": None,
        },
    ).returning(MinerDittoLink)
    return (await session.execute(upsert_stmt)).scalar_one()


async def upsert_coldkey_link(
    session: AsyncSession,
    *,
    coldkey: str,
    ditto_user_id: str,
    ditto_email: str | None,
    linked_via: str,
    now: datetime,
    granted_scopes: str = "openid email",
    credits_spend_enabled: bool = False,
) -> ColdkeyDittoLink:
    """Bind ``coldkey`` to ``ditto_user_id``, replacing any previous or revoked link."""
    insert_stmt = insert(ColdkeyDittoLink).values(
        miner_coldkey=coldkey,
        ditto_user_id=ditto_user_id,
        ditto_email=ditto_email,
        granted_scopes=granted_scopes,
        credits_spend_enabled=credits_spend_enabled,
        linked_via=linked_via,
        created_at=now,
        updated_at=now,
        revoked_at=None,
    )
    upsert_stmt = insert_stmt.on_conflict_do_update(
        index_elements=[ColdkeyDittoLink.miner_coldkey],
        set_={
            "ditto_user_id": insert_stmt.excluded.ditto_user_id,
            "ditto_email": insert_stmt.excluded.ditto_email,
            "granted_scopes": insert_stmt.excluded.granted_scopes,
            "credits_spend_enabled": insert_stmt.excluded.credits_spend_enabled,
            "linked_via": insert_stmt.excluded.linked_via,
            "updated_at": insert_stmt.excluded.updated_at,
            "revoked_at": None,
        },
    ).returning(ColdkeyDittoLink)
    return (await session.execute(upsert_stmt)).scalar_one()


async def revoke_link(session: AsyncSession, *, hotkey: str, now: datetime) -> bool:
    stmt = (
        update(MinerDittoLink)
        .where(
            MinerDittoLink.miner_hotkey == hotkey,
            MinerDittoLink.revoked_at.is_(None),
        )
        .values(revoked_at=now, updated_at=now)
        .returning(MinerDittoLink.miner_hotkey)
    )
    return (await session.execute(stmt)).first() is not None


async def revoke_coldkey_link(
    session: AsyncSession, *, coldkey: str, now: datetime
) -> bool:
    stmt = (
        update(ColdkeyDittoLink)
        .where(
            ColdkeyDittoLink.miner_coldkey == coldkey,
            ColdkeyDittoLink.revoked_at.is_(None),
        )
        .values(revoked_at=now, updated_at=now)
        .returning(ColdkeyDittoLink.miner_coldkey)
    )
    return (await session.execute(stmt)).first() is not None


async def prune_expired_coldkey_link_nonces(
    session: AsyncSession,
    *,
    now: datetime,
    retention: timedelta = COLDKEY_NONCE_RETENTION,
    limit: int = COLDKEY_NONCE_PRUNE_BATCH_SIZE,
) -> int:
    """Delete one bounded batch of expired coldkey replay nonces."""
    if retention <= timedelta(0):
        raise ValueError("retention must be positive")
    if limit <= 0:
        raise ValueError("limit must be positive")
    cutoff = now - retention
    result = await session.execute(
        text(
            """
            WITH expired AS (
                SELECT nonce
                FROM coldkey_ditto_link_nonces
                WHERE used_at < :cutoff
                ORDER BY used_at, nonce
                LIMIT :limit
                FOR UPDATE SKIP LOCKED
            )
            DELETE FROM coldkey_ditto_link_nonces AS nonces
            USING expired
            WHERE nonces.nonce = expired.nonce
            RETURNING nonces.nonce
            """
        ),
        {"cutoff": cutoff, "limit": limit},
    )
    return len(result.all())


async def record_coldkey_link_nonce(
    session: AsyncSession,
    *,
    nonce: UUID,
    coldkey: str,
    action: str,
    now: datetime,
    retention: timedelta = COLDKEY_NONCE_RETENTION,
) -> bool:
    """Atomically claim ``nonce`` and prune one bounded batch of expired nonces."""
    stmt = (
        insert(ColdkeyDittoLinkNonce)
        .values(nonce=nonce, miner_coldkey=coldkey, action=action, used_at=now)
        .on_conflict_do_nothing(index_elements=[ColdkeyDittoLinkNonce.nonce])
        .returning(ColdkeyDittoLinkNonce.nonce)
    )
    claimed = (await session.execute(stmt)).first() is not None
    if claimed:
        await prune_expired_coldkey_link_nonces(session, now=now, retention=retention)
    return claimed


async def create_attempt(
    session: AsyncSession,
    *,
    miner_hotkey: str | None = None,
    miner_coldkey: str | None = None,
    subject_kind: str = "hotkey",
    session_id: UUID | None = None,
    state_hash: str,
    nonce: str,
    code_verifier: str,
    client: str,
    return_to: str | None,
    requested_scopes: str = "openid email",
    confirm_token_hash: str | None = None,
    now: datetime,
    expires_at: datetime,
) -> MinerDittoLinkAttempt:
    row = MinerDittoLinkAttempt(
        attempt_id=uuid4(),
        subject_kind=subject_kind,
        miner_hotkey=miner_hotkey,
        miner_coldkey=miner_coldkey,
        session_id=session_id,
        state_hash=state_hash,
        nonce=nonce,
        code_verifier=code_verifier,
        client=client,
        return_to=return_to,
        requested_scopes=requested_scopes,
        status="pending",
        confirm_token_hash=confirm_token_hash,
        created_at=now,
        expires_at=expires_at,
    )
    session.add(row)
    await session.flush()
    return row


async def get_attempt(
    session: AsyncSession, *, attempt_id: UUID, lock: bool = False
) -> MinerDittoLinkAttempt | None:
    return await session.get(MinerDittoLinkAttempt, attempt_id, with_for_update=lock)


async def get_attempt_by_state(
    session: AsyncSession, *, state_hash: str, lock: bool = False
) -> MinerDittoLinkAttempt | None:
    stmt = select(MinerDittoLinkAttempt).where(
        MinerDittoLinkAttempt.state_hash == state_hash
    )
    if lock:
        stmt = stmt.with_for_update()
    return (await session.execute(stmt)).scalar_one_or_none()


async def expire_stale_attempt(
    session: AsyncSession, *, attempt: MinerDittoLinkAttempt, now: datetime
) -> MinerDittoLinkAttempt:
    if attempt.status == "pending" and attempt.expires_at <= now:
        attempt.status = "expired"
        attempt.completed_at = now
        await session.flush()
    elif (
        attempt.status == "identity_verified"
        and attempt.accept_expires_at is not None
        and attempt.accept_expires_at <= now
    ):
        attempt.status = "expired"
        attempt.error = "the Ditto account holder did not accept in time"
        attempt.accept_token_hash = None
        attempt.completed_at = now
        await session.flush()
    return attempt
