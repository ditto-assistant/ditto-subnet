"""Reads and mutations for miner hotkey/coldkey ↔ Ditto links and attempts."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Literal
from uuid import UUID, uuid4

from sqlalchemy import and_, desc, func, or_, select, text, update
from sqlalchemy.dialects.postgresql import insert

from ditto.db.models import (
    Agent,
    ColdkeyDittoLink,
    ColdkeyDittoLinkNonce,
    EvaluationPayment,
    MinerDittoLink,
    MinerDittoLinkAttempt,
)
from ditto.db.queries.attestation import get_bound_coldkey_for_hotkey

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


# ---------------------------------------------------------------------------
# Canonical Ditto account resolution (hotkey / coldkey / agent) & coldkey-swap
# fail-closed guards
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ResolvedDittoAccount:
    """Active Ditto account resolved through hotkey or coldkey linking."""

    ditto_user_id: str
    ditto_email: str | None
    credits_spend_enabled: bool
    source: Literal["hotkey", "coldkey"]
    miner_hotkey: str | None = None
    miner_coldkey: str | None = None
    granted_scopes: str = "openid email"


@dataclass(frozen=True)
class AdminDittoLinkCountsData:
    """Aggregate active link and live pending-attempt counts."""

    miner_hotkey_links_active: int
    coldkey_links_active: int
    credits_spend_enabled_count: int
    pending_attempts: int


def is_hotkey_link_coldkey_mismatch(
    link: MinerDittoLink, verified_coldkey: str | None
) -> bool:
    """True when ``link`` has a bound coldkey conflicting with ``verified_coldkey``.

    A hotkey that changed coldkey ownership (coldkey swap) must never keep
    routing payouts, billing, or attribution to the previous owner's Ditto
    account. Legacy hotkey links with ``miner_coldkey IS NULL`` have no bound
    coldkey recorded and are not treated as mismatched.
    """
    return (
        link.miner_coldkey is not None
        and verified_coldkey is not None
        and link.miner_coldkey != verified_coldkey
    )


def _from_hotkey_link(row: MinerDittoLink) -> ResolvedDittoAccount:
    return ResolvedDittoAccount(
        ditto_user_id=row.ditto_user_id,
        ditto_email=row.ditto_email,
        credits_spend_enabled=bool(row.credits_spend_enabled),
        source="hotkey",
        miner_hotkey=row.miner_hotkey,
        miner_coldkey=row.miner_coldkey,
        granted_scopes=row.granted_scopes,
    )


def _from_coldkey_link(row: ColdkeyDittoLink) -> ResolvedDittoAccount:
    return ResolvedDittoAccount(
        ditto_user_id=row.ditto_user_id,
        ditto_email=row.ditto_email,
        credits_spend_enabled=bool(row.credits_spend_enabled),
        source="coldkey",
        miner_hotkey=None,
        miner_coldkey=row.miner_coldkey,
        granted_scopes=row.granted_scopes,
    )


def _pick_hotkey_or_coldkey_link(
    hk_link: MinerDittoLink | None,
    ck_link: ColdkeyDittoLink | None,
    verified_coldkey: str | None,
) -> ResolvedDittoAccount | None:
    if hk_link is not None and not is_hotkey_link_coldkey_mismatch(
        hk_link, verified_coldkey
    ):
        return _from_hotkey_link(hk_link)
    if ck_link is not None:
        return _from_coldkey_link(ck_link)
    return None


async def _get_bound_coldkeys_for_hotkeys(
    session: AsyncSession, *, hotkeys: Iterable[str]
) -> dict[str, str]:
    """Most recent payment-time coldkey per hotkey (batch attestation equivalent)."""
    unique = sorted(set(hotkeys))
    if not unique:
        return {}
    stmt = (
        select(Agent.miner_hotkey, EvaluationPayment.miner_coldkey)
        .distinct(Agent.miner_hotkey)
        .join(Agent, Agent.agent_id == EvaluationPayment.agent_id)
        .where(Agent.miner_hotkey.in_(unique))
        .order_by(Agent.miner_hotkey, desc(EvaluationPayment.timestamp))
    )
    rows = (await session.execute(stmt)).all()
    return {
        str(hotkey): str(coldkey)
        for hotkey, coldkey in rows
        if hotkey is not None and coldkey is not None
    }


async def resolve_ditto_account_for_hotkey(
    session: AsyncSession,
    hotkey: str,
    coldkey: str | None = None,
) -> ResolvedDittoAccount | None:
    """Resolve the active Ditto account for ``hotkey`` with coldkey fallback.

    Precedence matches ``services/model-relay``:
    1. Active ``miner_ditto_links`` row for ``hotkey`` — UNLESS it recorded a
       ``miner_coldkey`` that disagrees with the hotkey's current verified
       coldkey (coldkey swap), in which case the stale hotkey link is rejected
       fail-closed.
    2. Fallback to active ``coldkey_ditto_links`` for ``coldkey`` (or the
       hotkey's most recent verified payment-time coldkey when omitted).
    """
    verified_coldkey = (
        coldkey
        if coldkey is not None
        else await get_bound_coldkey_for_hotkey(session, hotkey=hotkey)
    )
    hk_link = await get_active_link(session, hotkey=hotkey)
    if hk_link is not None and not is_hotkey_link_coldkey_mismatch(
        hk_link, verified_coldkey
    ):
        return _from_hotkey_link(hk_link)
    if verified_coldkey is not None:
        ck_link = await get_active_coldkey_link(session, coldkey=verified_coldkey)
        if ck_link is not None:
            return _from_coldkey_link(ck_link)
    return None


async def resolve_ditto_accounts_for_hotkeys(
    session: AsyncSession,
    hotkeys: Iterable[str],
    *,
    coldkeys: Mapping[str, str | None] | None = None,
) -> dict[str, ResolvedDittoAccount]:
    """Batch canonical resolution for many hotkeys (3 bounded queries, no N+1)."""
    unique = sorted(set(hotkeys))
    if not unique:
        return {}
    provided = coldkeys or {}
    need_coldkey_lookup = [hk for hk in unique if hk not in provided]
    looked_up = await _get_bound_coldkeys_for_hotkeys(
        session, hotkeys=need_coldkey_lookup
    )
    verified_coldkeys: dict[str, str | None] = {
        hk: (provided[hk] if hk in provided else looked_up.get(hk)) for hk in unique
    }

    hk_rows = (
        await session.scalars(
            select(MinerDittoLink).where(
                MinerDittoLink.miner_hotkey.in_(unique),
                MinerDittoLink.revoked_at.is_(None),
            )
        )
    ).all()
    hk_by_hotkey = {row.miner_hotkey: row for row in hk_rows}

    fallback_coldkeys: set[str] = set()
    for hk in unique:
        hk_link = hk_by_hotkey.get(hk)
        verified_ck = verified_coldkeys.get(hk)
        if verified_ck is not None and (
            hk_link is None or is_hotkey_link_coldkey_mismatch(hk_link, verified_ck)
        ):
            fallback_coldkeys.add(verified_ck)

    ck_by_coldkey: dict[str, ColdkeyDittoLink] = {}
    if fallback_coldkeys:
        ck_rows = (
            await session.scalars(
                select(ColdkeyDittoLink).where(
                    ColdkeyDittoLink.miner_coldkey.in_(sorted(fallback_coldkeys)),
                    ColdkeyDittoLink.revoked_at.is_(None),
                )
            )
        ).all()
        ck_by_coldkey = {row.miner_coldkey: row for row in ck_rows}

    resolved: dict[str, ResolvedDittoAccount] = {}
    for hk in unique:
        verified_ck = verified_coldkeys.get(hk)
        picked = _pick_hotkey_or_coldkey_link(
            hk_by_hotkey.get(hk),
            ck_by_coldkey.get(verified_ck) if verified_ck is not None else None,
            verified_ck,
        )
        if picked is not None:
            resolved[hk] = picked
    return resolved


async def resolve_ditto_account_for_agent(
    session: AsyncSession, *, agent_id: UUID
) -> ResolvedDittoAccount | None:
    """Resolve the active Ditto account for a specific agent.

    Uses the agent's own payment-time coldkey (``evaluation_payments.miner_coldkey``)
    so a newer payment by another coldkey on the same hotkey never hijacks
    billing/attribution for an earlier agent, and any hotkey link whose
    recorded ``miner_coldkey`` disagrees with this agent's payment coldkey is
    rejected fail-closed.
    """
    agent_row = (
        await session.execute(
            select(Agent.miner_hotkey).where(Agent.agent_id == agent_id)
        )
    ).first()
    if agent_row is None:
        return None
    miner_hotkey = agent_row[0]
    ep_coldkey = await session.scalar(
        select(EvaluationPayment.miner_coldkey).where(
            EvaluationPayment.agent_id == agent_id
        )
    )
    hk_link = (
        await get_active_link(session, hotkey=miner_hotkey) if miner_hotkey else None
    )
    if hk_link is not None and not is_hotkey_link_coldkey_mismatch(hk_link, ep_coldkey):
        return _from_hotkey_link(hk_link)
    if ep_coldkey:
        ck_link = await get_active_coldkey_link(session, coldkey=ep_coldkey)
        if ck_link is not None:
            return _from_coldkey_link(ck_link)
    return None


async def resolve_ditto_account_for_coldkey(
    session: AsyncSession,
    coldkey: str,
    *,
    verified_hotkeys: Iterable[str] = (),
) -> ResolvedDittoAccount | None:
    """Resolve the active Ditto account for ``coldkey``.

    1. Direct active ``coldkey_ditto_links`` row for ``coldkey`` wins first.
    2. Otherwise, checks active ``miner_ditto_links`` for caller-supplied
       ``verified_hotkeys``:
       - Any hotkey link whose recorded ``miner_coldkey`` disagrees with
         ``coldkey`` is rejected fail-closed.
       - If multiple hotkeys resolve to different ``ditto_user_id`` values,
         fails closed (returns ``None``) rather than picking arbitrarily.
    """
    ck_link = await get_active_coldkey_link(session, coldkey=coldkey)
    if ck_link is not None:
        return _from_coldkey_link(ck_link)
    unique_hotkeys = sorted(set(verified_hotkeys))
    if not unique_hotkeys:
        return None
    hk_rows = (
        await session.scalars(
            select(MinerDittoLink).where(
                MinerDittoLink.miner_hotkey.in_(unique_hotkeys),
                MinerDittoLink.revoked_at.is_(None),
            )
        )
    ).all()
    eligible = [
        row for row in hk_rows if not is_hotkey_link_coldkey_mismatch(row, coldkey)
    ]
    distinct_users = {row.ditto_user_id for row in eligible}
    if len(distinct_users) != 1:
        return None
    # Deterministic selection when several hotkeys share the exact same account.
    eligible.sort(
        key=lambda row: (
            not bool(row.credits_spend_enabled),
            -row.updated_at.timestamp(),
            row.miner_hotkey,
        )
    )
    return _from_hotkey_link(eligible[0])


# ---------------------------------------------------------------------------
# Backroom admin read queries
# ---------------------------------------------------------------------------


async def get_admin_ditto_link_counts(
    session: AsyncSession, *, now: datetime
) -> AdminDittoLinkCountsData:
    """Aggregate active hotkey/coldkey link counts and live pending attempts."""
    hk_active = int(
        await session.scalar(
            select(func.count())
            .select_from(MinerDittoLink)
            .where(MinerDittoLink.revoked_at.is_(None))
        )
        or 0
    )
    ck_active = int(
        await session.scalar(
            select(func.count())
            .select_from(ColdkeyDittoLink)
            .where(ColdkeyDittoLink.revoked_at.is_(None))
        )
        or 0
    )
    hk_spend = int(
        await session.scalar(
            select(func.count())
            .select_from(MinerDittoLink)
            .where(
                MinerDittoLink.revoked_at.is_(None),
                MinerDittoLink.credits_spend_enabled.is_(True),
            )
        )
        or 0
    )
    ck_spend = int(
        await session.scalar(
            select(func.count())
            .select_from(ColdkeyDittoLink)
            .where(
                ColdkeyDittoLink.revoked_at.is_(None),
                ColdkeyDittoLink.credits_spend_enabled.is_(True),
            )
        )
        or 0
    )
    pending_attempts = int(
        await session.scalar(
            select(func.count())
            .select_from(MinerDittoLinkAttempt)
            .where(
                or_(
                    and_(
                        MinerDittoLinkAttempt.status.in_(("pending", "authenticated")),
                        MinerDittoLinkAttempt.expires_at > now,
                    ),
                    and_(
                        MinerDittoLinkAttempt.status == "identity_verified",
                        func.coalesce(
                            MinerDittoLinkAttempt.accept_expires_at,
                            MinerDittoLinkAttempt.expires_at,
                        )
                        > now,
                    ),
                )
            )
        )
        or 0
    )
    return AdminDittoLinkCountsData(
        miner_hotkey_links_active=hk_active,
        coldkey_links_active=ck_active,
        credits_spend_enabled_count=hk_spend + ck_spend,
        pending_attempts=pending_attempts,
    )


async def list_admin_ditto_links(
    session: AsyncSession,
    *,
    hotkey: str | None = None,
    coldkey: str | None = None,
    ditto_user_id: str | None = None,
    limit: int = 25,
) -> tuple[list[MinerDittoLink], bool, list[ColdkeyDittoLink], bool]:
    """Query active hotkey and coldkey links with optional exact filters."""
    hk_stmt = select(MinerDittoLink).where(MinerDittoLink.revoked_at.is_(None))
    if hotkey is not None:
        hk_stmt = hk_stmt.where(MinerDittoLink.miner_hotkey == hotkey)
    if coldkey is not None:
        hk_stmt = hk_stmt.where(MinerDittoLink.miner_coldkey == coldkey)
    if ditto_user_id is not None:
        hk_stmt = hk_stmt.where(MinerDittoLink.ditto_user_id == ditto_user_id)
    hk_stmt = hk_stmt.order_by(
        MinerDittoLink.updated_at.desc(), MinerDittoLink.miner_hotkey.asc()
    ).limit(limit + 1)
    hk_all = list((await session.scalars(hk_stmt)).all())
    hk_truncated = len(hk_all) > limit
    hk_rows = hk_all[:limit]

    ck_target_coldkey = coldkey
    if ck_target_coldkey is None and hotkey is not None:
        bound = await get_bound_coldkey_for_hotkey(session, hotkey=hotkey)
        if bound is not None:
            ck_target_coldkey = bound
        elif hk_rows and hk_rows[0].miner_coldkey is not None:
            ck_target_coldkey = hk_rows[0].miner_coldkey

    if hotkey is not None and ck_target_coldkey is None:
        return hk_rows, hk_truncated, [], False

    ck_stmt = select(ColdkeyDittoLink).where(ColdkeyDittoLink.revoked_at.is_(None))
    if ck_target_coldkey is not None:
        ck_stmt = ck_stmt.where(ColdkeyDittoLink.miner_coldkey == ck_target_coldkey)
    if ditto_user_id is not None:
        ck_stmt = ck_stmt.where(ColdkeyDittoLink.ditto_user_id == ditto_user_id)
    ck_stmt = ck_stmt.order_by(
        ColdkeyDittoLink.updated_at.desc(), ColdkeyDittoLink.miner_coldkey.asc()
    ).limit(limit + 1)
    ck_all = list((await session.scalars(ck_stmt)).all())
    ck_truncated = len(ck_all) > limit
    ck_rows = ck_all[:limit]
    return hk_rows, hk_truncated, ck_rows, ck_truncated
