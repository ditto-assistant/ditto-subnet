"""Miner self-service POST /seed billing controls and cost visibility (SN-508)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Annotated, cast

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession

from ditto.api_models.inference_concurrency_settings import (
    InferenceConcurrencySettings,
    SeedBillingMode,
)
from ditto.api_models.miner_seed_billing import (
    MinerSeedBillingResponse,
    MinerSeedBillingRunView,
    MinerSeedBillingUpdateRequest,
    SeedIneligibleReason,
)
from ditto.api_server.dependencies import get_session
from ditto.api_server.endpoints.miner_auth import (
    require_scope,
    resolve_miner_session,
)
from ditto.api_server.inference_concurrency_settings import (
    DEFAULT_SETTINGS,
    InferenceConcurrencySettingsResolver,
)
from ditto.api_server.no_store import no_store
from ditto.db.queries.miner_seed_billing import (
    get_seed_billing_settings,
    latest_miner_seed_balance_exhaustion,
    list_recent_seed_runs,
    lock_miner_seed_billing_user,
    resolve_active_ditto_link_for_hotkey,
    sum_miner_billed_seed_committed,
    sum_miner_billed_seed_spend,
    upsert_seed_billing_settings,
)

router = APIRouter(tags=["miner-seed-billing"], dependencies=[Depends(no_store)])
SessionDep = Annotated[AsyncSession, Depends(get_session)]


async def _resolve_concurrency_settings(
    request: Request,
) -> InferenceConcurrencySettings:
    resolver = getattr(request.app.state, "inference_concurrency_settings", None)
    session_maker = getattr(request.app.state, "session_maker", None)
    if isinstance(resolver, InferenceConcurrencySettingsResolver):
        return await resolver.resolve(session_maker)
    return DEFAULT_SETTINGS


async def _build_response(
    session: AsyncSession,
    *,
    miner_hotkey: str,
    concurrency: InferenceConcurrencySettings,
    now: datetime,
) -> MinerSeedBillingResponse:
    lane = concurrency.seed_lane
    platform_cap = lane.cost_ceiling_microusd
    link = await resolve_active_ditto_link_for_hotkey(session, hotkey=miner_hotkey)

    per_run_cap = platform_cap
    daily_cap: int | None = None
    spent_24h = 0
    committed_24h = 0
    runs_24h = 0
    spent_30d = 0
    runs_30d = 0
    balance_paused = False
    last_exhausted_at: datetime | None = None

    if link is not None:
        saved = await get_seed_billing_settings(
            session, ditto_user_id=link.ditto_user_id
        )
        if saved is not None:
            per_run_cap = min(int(saved.per_run_cap_microusd), platform_cap)
            daily_cap = (
                int(saved.daily_cap_microusd)
                if saved.daily_cap_microusd is not None
                else None
            )
        spent_24h, runs_24h = await sum_miner_billed_seed_spend(
            session,
            ditto_user_id=link.ditto_user_id,
            since=now - timedelta(hours=24),
        )
        committed_24h = await sum_miner_billed_seed_committed(
            session,
            ditto_user_id=link.ditto_user_id,
            since=now - timedelta(hours=24),
            now=now,
        )
        spent_30d, runs_30d = await sum_miner_billed_seed_spend(
            session,
            ditto_user_id=link.ditto_user_id,
            since=now - timedelta(days=30),
        )
        balance_paused, last_exhausted_at = await latest_miner_seed_balance_exhaustion(
            session,
            ditto_user_id=link.ditto_user_id,
            since=now - timedelta(days=30),
        )

    ineligible_reason: SeedIneligibleReason | None = None
    if not lane.enabled or lane.model is None:
        ineligible_reason = "seed_lane_disabled"
    elif lane.billing_mode == "miner_ditto_balance":
        if link is None:
            ineligible_reason = "unlinked"
        elif not link.credits_spend_enabled:
            ineligible_reason = "spend_consent_missing"
        elif per_run_cap <= 0:
            ineligible_reason = "per_run_cap_zero"
        elif daily_cap is not None and committed_24h >= daily_cap:
            ineligible_reason = "daily_cap_reached"

    recent_records = await list_recent_seed_runs(
        session,
        ditto_user_id=link.ditto_user_id if link is not None else None,
        miner_hotkey=miner_hotkey,
        limit=25,
    )
    recent_runs = [
        MinerSeedBillingRunView(
            grant_id=rec.grant_id,
            agent_id=rec.agent_id,
            agent_name=rec.agent_name,
            bench_version=rec.bench_version,
            run_kind=rec.run_kind,
            seed_model=rec.seed_model,
            seed_billing_mode=cast(SeedBillingMode, rec.seed_billing_mode),
            seed_requests=rec.seed_requests,
            seed_prompt_tokens=rec.seed_prompt_tokens,
            seed_completion_tokens=rec.seed_completion_tokens,
            seed_cost_microusd=rec.seed_cost_microusd,
            seed_cost_ceiling_microusd=rec.seed_cost_ceiling_microusd,
            balance_exhausted=rec.balance_exhausted_at is not None,
            balance_exhausted_at=rec.balance_exhausted_at,
            created_at=rec.created_at,
        )
        for rec in recent_records
    ]

    return MinerSeedBillingResponse(
        billing_mode=lane.billing_mode,
        seed_lane_enabled=lane.enabled,
        seed_model=lane.model if lane.enabled else None,
        platform_default_per_run_cap_microusd=platform_cap,
        platform_max_per_run_cap_microusd=platform_cap,
        linked=link is not None,
        link_source=link.source if link is not None else None,
        ditto_user_id=link.ditto_user_id if link is not None else None,
        ditto_email=link.ditto_email if link is not None else None,
        credits_spend_enabled=bool(link and link.credits_spend_enabled),
        paid_seeding_eligible=ineligible_reason is None,
        ineligible_reason=ineligible_reason,
        per_run_cap_microusd=per_run_cap,
        daily_cap_microusd=daily_cap,
        spent_24h_microusd=spent_24h,
        spent_30d_microusd=spent_30d,
        runs_24h=runs_24h,
        runs_30d=runs_30d,
        balance_paused=balance_paused,
        last_balance_exhausted_at=last_exhausted_at,
        recent_runs=recent_runs,
    )


@router.get("/me/seed-billing", response_model=MinerSeedBillingResponse)
async def get_my_seed_billing(
    request: Request, session: SessionDep
) -> MinerSeedBillingResponse:
    """Return this miner's POST /seed billing posture, caps, and recent run costs."""
    concurrency = await _resolve_concurrency_settings(request)
    now = datetime.now(UTC)
    async with session.begin():
        row, _token = await resolve_miner_session(request, session)
        require_scope(row, "read")
        return await _build_response(
            session,
            miner_hotkey=row.miner_hotkey,
            concurrency=concurrency,
            now=now,
        )


@router.put("/me/seed-billing", response_model=MinerSeedBillingResponse)
async def update_my_seed_billing(
    body: MinerSeedBillingUpdateRequest,
    request: Request,
    session: SessionDep,
) -> MinerSeedBillingResponse:
    """Update per-run and optional rolling 24h POST /seed caps for the Ditto link."""
    concurrency = await _resolve_concurrency_settings(request)
    platform_cap = concurrency.seed_lane.cost_ceiling_microusd
    update_per_run = "per_run_cap_microusd" in body.model_fields_set
    update_daily = "daily_cap_microusd" in body.model_fields_set
    if (
        update_per_run
        and body.per_run_cap_microusd is not None
        and body.per_run_cap_microusd > platform_cap
    ):
        raise HTTPException(
            status_code=422,
            detail=(
                f"per_run_cap_microusd ({body.per_run_cap_microusd}) cannot exceed "
                f"the platform ceiling ({platform_cap})"
            ),
        )
    now = datetime.now(UTC)
    async with session.begin():
        row, _token = await resolve_miner_session(request, session)
        require_scope(row, "profile")
        link = await resolve_active_ditto_link_for_hotkey(
            session, hotkey=row.miner_hotkey
        )
        if link is None:
            raise HTTPException(
                status_code=409,
                detail="link a Ditto account before configuring POST /seed spend caps",
            )
        await lock_miner_seed_billing_user(session, ditto_user_id=link.ditto_user_id)
        await upsert_seed_billing_settings(
            session,
            ditto_user_id=link.ditto_user_id,
            per_run_cap_microusd=(
                body.per_run_cap_microusd if update_per_run else platform_cap
            ),
            daily_cap_microusd=body.daily_cap_microusd if update_daily else None,
            updated_by_hotkey=row.miner_hotkey,
            now=now,
            update_per_run=update_per_run,
            update_daily=update_daily,
        )
        return await _build_response(
            session,
            miner_hotkey=row.miner_hotkey,
            concurrency=concurrency,
            now=now,
        )
