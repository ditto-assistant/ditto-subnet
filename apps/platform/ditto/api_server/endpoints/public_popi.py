"""Public read-only API endpoints for SN118 Proof of Product Improvement (PoPI).

Exposes:
- ``GET /public/popi/leaderboard``: time-tapered lifetime PoPI/PoBI + gate slice
  weights so miners and stakers can audit every emission share.
- ``GET /public/popi/capabilities``: Public Shipped-Capabilities Catalog so
  miners know what is already live in HeyDitto / DittoBench.
- ``GET /public/popi/receipts``: verifiable PoPI/PoBI receipt ledger (public
  blog post URL, miner source SHA-256, opaque private merge attestation SHA,
  sanitized council rubric votes — zero private backend internals).
- ``GET /public/popi/evaluations/{submission_id}``: structured public rejection
  reason / council verdict for a miner's submission.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query
from fastapi.responses import PlainTextResponse
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ditto.api_models.popi import (
    PopiCapabilityPage,
    PopiEvaluationPage,
    PopiPublicLeaderboardResponse,
    PopiPublicTracksResponse,
    PopiReceiptPage,
    PopiSecurityTrackPolicy,
    PopiTrack,
    build_security_track_policy,
)
from ditto.api_server import popi as lane
from ditto.api_server.dependencies import get_session
from ditto.db.models import PopiCapability, PopiEvaluation, PopiReceipt

router = APIRouter(prefix="/public/popi", tags=["public"])
SessionDep = Annotated[AsyncSession, Depends(get_session)]
LimitQuery = Annotated[int, Query(ge=1, le=200)]
OffsetQuery = Annotated[int, Query(ge=0, le=100_000)]


@router.get("/leaderboard", response_model=PopiPublicLeaderboardResponse)
async def public_popi_leaderboard(
    session: SessionDep,
    limit: LimitQuery = 100,
) -> PopiPublicLeaderboardResponse:
    now = datetime.now(UTC)
    values, _ = await lane.load_settings(session)
    active_receipts = (
        await session.scalars(
            select(PopiReceipt).where(PopiReceipt.revoked_at.is_(None))
        )
    ).all()
    window_start = now - timedelta(days=values.gate_window_days)
    gate_evals = (
        await session.scalars(
            select(PopiEvaluation).where(
                PopiEvaluation.gate_slice_eligible.is_(True),
                PopiEvaluation.evaluated_at >= window_start,
                PopiEvaluation.superseded_at.is_(None),
            )
        )
    ).all()
    computed = lane.compute_popi_weights(
        receipts=active_receipts,
        gate_evaluations=gate_evals,
        settings=values,
        as_of=now,
    )
    cap_count = int(
        await session.scalar(select(func.count()).select_from(PopiCapability)) or 0
    )
    return PopiPublicLeaderboardResponse(
        mode=values.mode,
        as_of=now,
        taper_curve=values.taper_curve,
        taper_tau_days=values.taper_tau_days,
        taper_power_p=values.taper_power_p,
        taper_half_life_days=values.taper_half_life_days,
        bucket_shares_bps={
            "agent_popi": values.agent_popi_share_bps,
            "generator_pobi": values.generator_pobi_share_bps,
            "security_popi": values.security_popi_share_bps,
            "gate_slice": values.gate_slice_share_bps,
        },
        burn_fraction=computed.burn_fraction,
        effective_burn_bps=computed.effective_burn_bps,
        bucket_utilization=computed.bucket_utilization,
        tier_credits={str(k): v for k, v in values.tier_credits.items()},
        entries=computed.rows[:limit],
        total_active_receipts=len(active_receipts),
        total_capabilities=cap_count,
        security_track_policy=build_security_track_policy(values),
        track_instructions=values.track_instructions,
    )


@router.get("/capabilities", response_model=PopiCapabilityPage)
async def public_popi_capabilities(
    session: SessionDep,
    track: PopiTrack | None = None,
    limit: LimitQuery = 100,
    offset: OffsetQuery = 0,
) -> PopiCapabilityPage:
    stmt = select(PopiCapability)
    count_stmt = select(func.count()).select_from(PopiCapability)
    if track is not None:
        stmt = stmt.where(PopiCapability.track == track)
        count_stmt = count_stmt.where(PopiCapability.track == track)
    rows = (
        await session.scalars(
            stmt.order_by(PopiCapability.shipped_at.desc(), PopiCapability.slug.asc())
            .limit(limit)
            .offset(offset)
        )
    ).all()
    count = int(await session.scalar(count_stmt) or 0)
    return PopiCapabilityPage(
        items=[lane.capability_to_row(c) for c in rows],
        count=count,
        limit=limit,
        offset=offset,
    )


@router.get("/receipts", response_model=PopiReceiptPage)
async def public_popi_receipts(
    session: SessionDep,
    track: PopiTrack | None = None,
    miner_coldkey: Annotated[str | None, Query(max_length=128)] = None,
    limit: LimitQuery = 100,
    offset: OffsetQuery = 0,
) -> PopiReceiptPage:
    stmt = select(PopiReceipt).where(PopiReceipt.revoked_at.is_(None))
    count_stmt = (
        select(func.count())
        .select_from(PopiReceipt)
        .where(PopiReceipt.revoked_at.is_(None))
    )
    if track is not None:
        stmt = stmt.where(PopiReceipt.track == track)
        count_stmt = count_stmt.where(PopiReceipt.track == track)
    if miner_coldkey is not None:
        stmt = stmt.where(PopiReceipt.miner_coldkey == miner_coldkey)
        count_stmt = count_stmt.where(PopiReceipt.miner_coldkey == miner_coldkey)
    rows = (
        await session.scalars(
            stmt.order_by(PopiReceipt.shipped_at.desc(), PopiReceipt.receipt_id.desc())
            .limit(limit)
            .offset(offset)
        )
    ).all()
    count = int(await session.scalar(count_stmt) or 0)
    values, _ = await lane.load_settings(session)
    now = datetime.now(UTC)
    impact = await lane.load_current_impact(session, rows)
    return PopiReceiptPage(
        items=[
            lane.receipt_to_row(r, settings=values, as_of=now, impact=impact)
            for r in rows
        ],
        count=count,
        limit=limit,
        offset=offset,
    )


@router.get("/evaluations/{submission_id}", response_model=PopiEvaluationPage)
async def public_popi_submission_evaluations(
    session: SessionDep,
    submission_id: Annotated[str, Path(min_length=1, max_length=128)],
    limit: LimitQuery = 50,
    offset: OffsetQuery = 0,
) -> PopiEvaluationPage:
    stmt = select(PopiEvaluation).where(
        PopiEvaluation.submission_id == submission_id,
        PopiEvaluation.superseded_at.is_(None),
    )
    count_stmt = (
        select(func.count())
        .select_from(PopiEvaluation)
        .where(
            PopiEvaluation.submission_id == submission_id,
            PopiEvaluation.superseded_at.is_(None),
        )
    )
    rows = (
        await session.scalars(
            stmt.order_by(
                PopiEvaluation.evaluated_at.desc(), PopiEvaluation.evaluation_id.desc()
            )
            .limit(limit)
            .offset(offset)
        )
    ).all()
    count = int(await session.scalar(count_stmt) or 0)
    impact = (await lane.load_current_impact(session, rows)).values()
    return PopiEvaluationPage(
        items=[
            lane.evaluation_to_row(e, public_view=True, impact=impact) for e in rows
        ],
        count=count,
        limit=limit,
        offset=offset,
    )


@router.get("/security-policy", response_model=PopiSecurityTrackPolicy)
async def public_popi_security_policy(
    session: SessionDep,
) -> PopiSecurityTrackPolicy:
    values, _ = await lane.load_settings(session)
    return build_security_track_policy(values)


@router.get("/tracks", response_model=PopiPublicTracksResponse)
async def public_popi_tracks(
    session: SessionDep,
) -> PopiPublicTracksResponse:
    return await lane.build_public_tracks(session)


@router.get(
    "/tracks/{track}/SKILL.md",
    response_class=PlainTextResponse,
    responses={
        200: {
            "content": {"text/markdown; charset=utf-8": {}},
            "description": "Live agent- and human-friendly SKILL.md for a PoPI track.",
        }
    },
)
async def public_popi_track_skill(
    session: SessionDep,
    track: PopiTrack,
) -> PlainTextResponse:
    values, _ = await lane.load_settings(session)
    tracks = await lane.build_public_tracks(session, settings=values)
    content = lane.render_track_skill_markdown(tracks, track, settings=values)
    return PlainTextResponse(
        content=content,
        media_type="text/markdown; charset=utf-8",
    )
