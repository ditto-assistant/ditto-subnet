"""Queries for miner-billed POST /seed caps, active link lookup, and cost history."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Literal
from uuid import UUID

from sqlalchemy import case, desc, func, or_, select
from sqlalchemy.dialects.postgresql import insert

from ditto.db.models import (
    Agent,
    ColdkeyDittoLink,
    EvaluationPayment,
    InferenceGrant,
    MinerDittoLink,
    MinerSeedBillingSettings,
    ValidatorTicket,
)
from ditto.db.queries.attestation import get_bound_coldkey_for_hotkey
from ditto.db.queries.miner_ditto_links import (
    get_active_coldkey_link,
    get_active_link,
)

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession


@dataclass(frozen=True)
class ActiveDittoLink:
    """Resolved active Ditto link (hotkey link takes precedence over coldkey link)."""

    ditto_user_id: str
    ditto_email: str | None
    credits_spend_enabled: bool
    source: Literal["hotkey", "coldkey"]


@dataclass(frozen=True)
class SeedBillingRunRecord:
    grant_id: UUID
    agent_id: UUID
    agent_name: str | None
    bench_version: int
    run_kind: str
    seed_model: str
    seed_billing_mode: str
    seed_requests: int
    seed_prompt_tokens: int
    seed_completion_tokens: int
    seed_cost_microusd: int
    seed_cost_ceiling_microusd: int
    balance_exhausted_at: datetime | None
    created_at: datetime


async def resolve_active_ditto_link_for_agent(
    session: AsyncSession, *, agent_id: UUID
) -> ActiveDittoLink | None:
    """Resolve the active Ditto link for an agent, matching model-relay SQL precedence.

    1. Active hotkey link in ``miner_ditto_links`` for ``agents.miner_hotkey``.
    2. Fallback to ``evaluation_payments.miner_coldkey`` -> ``coldkey_ditto_links``.
    """
    agent_row = (
        await session.execute(
            select(Agent.miner_hotkey).where(Agent.agent_id == agent_id)
        )
    ).first()
    if agent_row is None:
        return None
    miner_hotkey = agent_row[0]
    if miner_hotkey:
        hk_link = await get_active_link(session, hotkey=miner_hotkey)
        if hk_link is not None:
            return ActiveDittoLink(
                ditto_user_id=hk_link.ditto_user_id,
                ditto_email=hk_link.ditto_email,
                credits_spend_enabled=bool(hk_link.credits_spend_enabled),
                source="hotkey",
            )
    ep_coldkey = await session.scalar(
        select(EvaluationPayment.miner_coldkey).where(
            EvaluationPayment.agent_id == agent_id
        )
    )
    if ep_coldkey:
        ck_link = await get_active_coldkey_link(session, coldkey=ep_coldkey)
        if ck_link is not None:
            return ActiveDittoLink(
                ditto_user_id=ck_link.ditto_user_id,
                ditto_email=ck_link.ditto_email,
                credits_spend_enabled=bool(ck_link.credits_spend_enabled),
                source="coldkey",
            )
    return None


async def resolve_active_ditto_link_for_hotkey(
    session: AsyncSession, *, hotkey: str
) -> ActiveDittoLink | None:
    """Resolve the active Ditto link for a miner hotkey (with coldkey fallback)."""
    hk_link = await get_active_link(session, hotkey=hotkey)
    if hk_link is not None:
        return ActiveDittoLink(
            ditto_user_id=hk_link.ditto_user_id,
            ditto_email=hk_link.ditto_email,
            credits_spend_enabled=bool(hk_link.credits_spend_enabled),
            source="hotkey",
        )
    coldkey = await get_bound_coldkey_for_hotkey(session, hotkey=hotkey)
    if coldkey:
        ck_link = await get_active_coldkey_link(session, coldkey=coldkey)
        if ck_link is not None:
            return ActiveDittoLink(
                ditto_user_id=ck_link.ditto_user_id,
                ditto_email=ck_link.ditto_email,
                credits_spend_enabled=bool(ck_link.credits_spend_enabled),
                source="coldkey",
            )
    return None


async def get_seed_billing_settings(
    session: AsyncSession, *, ditto_user_id: str
) -> MinerSeedBillingSettings | None:
    return await session.get(MinerSeedBillingSettings, ditto_user_id)


async def upsert_seed_billing_settings(
    session: AsyncSession,
    *,
    ditto_user_id: str,
    per_run_cap_microusd: int,
    daily_cap_microusd: int | None,
    updated_by_hotkey: str | None,
    now: datetime,
    update_per_run: bool = True,
    update_daily: bool = True,
) -> MinerSeedBillingSettings:
    """Atomically insert or partially update miner POST /seed caps.

    When ``update_per_run`` or ``update_daily`` is False, an existing row keeps
    its stored value for that column instead of overwriting it from a stale read.
    """
    insert_stmt = insert(MinerSeedBillingSettings).values(
        ditto_user_id=ditto_user_id,
        per_run_cap_microusd=per_run_cap_microusd,
        daily_cap_microusd=daily_cap_microusd,
        updated_at=now,
        updated_by_hotkey=updated_by_hotkey,
    )
    conflict_set: dict[str, object] = {
        "updated_at": insert_stmt.excluded.updated_at,
        "updated_by_hotkey": insert_stmt.excluded.updated_by_hotkey,
    }
    if update_per_run:
        conflict_set["per_run_cap_microusd"] = insert_stmt.excluded.per_run_cap_microusd
    if update_daily:
        conflict_set["daily_cap_microusd"] = insert_stmt.excluded.daily_cap_microusd
    upsert_stmt = insert_stmt.on_conflict_do_update(
        index_elements=[MinerSeedBillingSettings.ditto_user_id],
        set_=conflict_set,
    ).returning(MinerSeedBillingSettings)
    return (await session.execute(upsert_stmt)).scalar_one()


async def lock_miner_seed_billing_user(
    session: AsyncSession, *, ditto_user_id: str
) -> None:
    """Acquire a transaction-scoped advisory lock per payer for daily-cap minting."""
    await session.execute(
        select(
            func.pg_advisory_xact_lock(
                func.hashtextextended(f"seed_billing:{ditto_user_id}", 0)
            )
        )
    )


async def sum_miner_billed_seed_spend(
    session: AsyncSession,
    *,
    ditto_user_id: str,
    since: datetime,
) -> tuple[int, int]:
    """Return ``(spent_microusd, run_count)`` for miner-billed grants since cutoff."""
    row = (
        await session.execute(
            select(
                func.coalesce(func.sum(InferenceGrant.seed_cost_microusd), 0),
                func.count(InferenceGrant.grant_id),
            ).where(
                InferenceGrant.seed_billing_ditto_user_id == ditto_user_id,
                InferenceGrant.created_at >= since,
            )
        )
    ).one()
    return int(row[0] or 0), int(row[1] or 0)


async def sum_miner_billed_seed_committed(
    session: AsyncSession,
    *,
    ditto_user_id: str,
    since: datetime,
    now: datetime,
) -> int:
    """Return committed 24h exposure: settled spend + live grant reservations.

    Live grants (``status IN ('pending', 'active')``, unexpired, not 402-paused,
    with ``seed_model IS NOT NULL``) count at ``GREATEST(seed_cost_microusd,
    seed_cost_ceiling_microusd)`` so concurrent mints cannot double-book the
    same remaining daily cap. Once a grant expires, is revoked, exhausts, or
    hits 402, its unused reservation releases automatically and only settled
    ``seed_cost_microusd`` remains counted.
    """
    is_live_reservation = (
        InferenceGrant.seed_model.is_not(None)
        & InferenceGrant.status.in_(("pending", "active"))
        & (InferenceGrant.expires_at > now)
        & InferenceGrant.seed_balance_exhausted_at.is_(None)
    )
    committed_expr = case(
        (
            is_live_reservation,
            func.greatest(
                InferenceGrant.seed_cost_microusd,
                InferenceGrant.seed_cost_ceiling_microusd,
            ),
        ),
        else_=InferenceGrant.seed_cost_microusd,
    )
    total = await session.scalar(
        select(func.coalesce(func.sum(committed_expr), 0)).where(
            InferenceGrant.seed_billing_ditto_user_id == ditto_user_id,
            InferenceGrant.created_at >= since,
        )
    )
    return int(total or 0)


async def latest_miner_seed_balance_exhaustion(
    session: AsyncSession,
    *,
    ditto_user_id: str,
    since: datetime,
) -> tuple[bool, datetime | None]:
    """Return ``(balance_paused, last_balance_exhausted_at)`` for a Ditto user.

    ``balance_paused`` is True when the most recent miner-billed seed grant
    that actually exercised paid seeding (either hit HTTP 402 or settled
    non-zero paid seed tokens) ended in HTTP 402. Newly minted, still-in-flight
    grants with zero settled tokens never prematurely clear an active 402 banner.
    """
    latest = (
        await session.execute(
            select(InferenceGrant.seed_balance_exhausted_at)
            .where(
                InferenceGrant.seed_billing_ditto_user_id == ditto_user_id,
                InferenceGrant.seed_model.is_not(None),
                InferenceGrant.created_at >= since,
                or_(
                    InferenceGrant.seed_balance_exhausted_at.is_not(None),
                    (
                        InferenceGrant.seed_prompt_tokens
                        + InferenceGrant.seed_completion_tokens
                    )
                    > 0,
                ),
            )
            .order_by(desc(InferenceGrant.created_at))
            .limit(1)
        )
    ).first()
    last_exhausted = await session.scalar(
        select(func.max(InferenceGrant.seed_balance_exhausted_at)).where(
            InferenceGrant.seed_billing_ditto_user_id == ditto_user_id,
            InferenceGrant.seed_balance_exhausted_at.is_not(None),
            InferenceGrant.created_at >= since,
        )
    )
    balance_paused = bool(latest is not None and latest[0] is not None)
    return balance_paused, last_exhausted


async def list_recent_seed_runs(
    session: AsyncSession,
    *,
    ditto_user_id: str | None,
    miner_hotkey: str,
    limit: int = 25,
) -> list[SeedBillingRunRecord]:
    """Return recent POST /seed-enabled grants for this Ditto account or hotkey."""
    ownership_clauses = [Agent.miner_hotkey == miner_hotkey]
    if ditto_user_id:
        ownership_clauses.append(
            InferenceGrant.seed_billing_ditto_user_id == ditto_user_id
        )
    stmt = (
        select(
            InferenceGrant.grant_id,
            InferenceGrant.agent_id,
            Agent.name,
            InferenceGrant.bench_version,
            ValidatorTicket.purpose,
            InferenceGrant.seed_model,
            InferenceGrant.seed_billing_mode,
            InferenceGrant.seed_request_count,
            InferenceGrant.seed_prompt_tokens,
            InferenceGrant.seed_completion_tokens,
            InferenceGrant.seed_cost_microusd,
            InferenceGrant.seed_cost_ceiling_microusd,
            InferenceGrant.seed_balance_exhausted_at,
            InferenceGrant.created_at,
        )
        .join(Agent, Agent.agent_id == InferenceGrant.agent_id)
        .outerjoin(
            ValidatorTicket,
            (ValidatorTicket.agent_id == InferenceGrant.agent_id)
            & (ValidatorTicket.bench_version == InferenceGrant.bench_version)
            & (ValidatorTicket.validator_hotkey == InferenceGrant.validator_hotkey),
        )
        .where(
            InferenceGrant.seed_model.is_not(None),
            or_(*ownership_clauses),
        )
        .order_by(desc(InferenceGrant.created_at))
        .limit(limit)
    )
    rows = (await session.execute(stmt)).all()
    return [
        SeedBillingRunRecord(
            grant_id=row[0],
            agent_id=row[1],
            agent_name=row[2],
            bench_version=int(row[3]),
            run_kind=str(row[4] or "legacy_unclassified"),
            seed_model=str(row[5]),
            seed_billing_mode=str(row[6] or "platform"),
            seed_requests=int(row[7] or 0),
            seed_prompt_tokens=int(row[8] or 0),
            seed_completion_tokens=int(row[9] or 0),
            seed_cost_microusd=int(row[10] or 0),
            seed_cost_ceiling_microusd=int(row[11] or 0),
            balance_exhausted_at=row[12],
            created_at=row[13],
        )
        for row in rows
    ]


__all__ = [
    "ActiveDittoLink",
    "ColdkeyDittoLink",
    "MinerDittoLink",
    "SeedBillingRunRecord",
    "get_seed_billing_settings",
    "latest_miner_seed_balance_exhaustion",
    "list_recent_seed_runs",
    "lock_miner_seed_billing_user",
    "resolve_active_ditto_link_for_agent",
    "resolve_active_ditto_link_for_hotkey",
    "sum_miner_billed_seed_committed",
    "sum_miner_billed_seed_spend",
    "upsert_seed_billing_settings",
]
