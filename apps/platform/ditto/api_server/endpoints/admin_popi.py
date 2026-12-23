"""Admin API endpoints for SN118 Proof of Product Improvement (PoPI / PoBI).

All routes require the Platform admin bearer token (called server-side by
Backroom). Settings updates require optimistic concurrency (``expected_version``),
an operator ``reason`` (>= 8 chars), ``actor``, and the exact confirmation phrase
``APPLY POPI <MODE>``. Receipt minting requires ``MINT POPI RECEIPT <slug>`` and
automatically upserts the Public Shipped-Capabilities Catalog. Agent receipts also
need a qualifying impact record (``popi_impact``) or a public override.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ditto.api_models.popi import (
    PopiCapabilityPage,
    PopiCapabilityRow,
    PopiCapabilityUpsertRequest,
    PopiCouncilStatus,
    PopiEvaluationPage,
    PopiEvaluationRecordRequest,
    PopiEvaluationRetryRequest,
    PopiEvaluationRow,
    PopiImpactRecordPage,
    PopiImpactRecordRequest,
    PopiImpactRecordRow,
    PopiPublicTracksResponse,
    PopiReceiptMintRequest,
    PopiReceiptPage,
    PopiReceiptRevokeRequest,
    PopiReceiptRow,
    PopiSettingsUpdate,
    PopiSettingsView,
    PopiStatusResponse,
    PopiTrack,
)
from ditto.api_server import popi as lane
from ditto.api_server import popi_impact
from ditto.api_server.dependencies import get_session
from ditto.api_server.endpoints.admin_quarantine import require_admin
from ditto.db.models import PopiCapability, PopiEvaluation, PopiReceipt

router = APIRouter(prefix="/admin/popi", tags=["admin"])
SessionDep = Annotated[AsyncSession, Depends(get_session)]
AdminDep = Annotated[None, Depends(require_admin)]
LimitQuery = Annotated[int, Query(ge=1, le=200)]
OffsetQuery = Annotated[int, Query(ge=0, le=100_000)]


@router.get("/status", response_model=PopiStatusResponse)
async def get_popi_status(
    request: Request,
    _admin: AdminDep,
    session: SessionDep,
) -> PopiStatusResponse:
    loop = getattr(request.app.state, "popi_council_loop", None)
    council_runtime = None
    if loop is not None:
        values, _ = await lane.load_settings(session)
        council_runtime = loop.runtime(mode=values.mode)
    return await lane.build_status(session, council_loop=council_runtime)


@router.get("/tracks", response_model=PopiPublicTracksResponse)
async def get_popi_tracks(
    _admin: AdminDep,
    session: SessionDep,
) -> PopiPublicTracksResponse:
    return await lane.build_public_tracks(session)


@router.get("/settings", response_model=PopiSettingsView)
async def get_popi_settings(
    _admin: AdminDep,
    session: SessionDep,
) -> PopiSettingsView:
    values, row = await lane.load_settings(session)
    return lane.settings_view(values, row)


@router.put("/settings", response_model=PopiSettingsView)
async def put_popi_settings(
    payload: PopiSettingsUpdate,
    _admin: AdminDep,
    session: SessionDep,
) -> PopiSettingsView:
    async with session.begin():
        return await lane.apply_settings(session, payload)


@router.get("/receipts", response_model=PopiReceiptPage)
async def list_popi_receipts(
    _admin: AdminDep,
    session: SessionDep,
    track: PopiTrack | None = None,
    miner_coldkey: Annotated[str | None, Query(max_length=128)] = None,
    include_revoked: bool = False,
    limit: LimitQuery = 50,
    offset: OffsetQuery = 0,
) -> PopiReceiptPage:
    stmt = select(PopiReceipt)
    count_stmt = select(func.count()).select_from(PopiReceipt)
    if track is not None:
        stmt = stmt.where(PopiReceipt.track == track)
        count_stmt = count_stmt.where(PopiReceipt.track == track)
    if miner_coldkey is not None:
        stmt = stmt.where(PopiReceipt.miner_coldkey == miner_coldkey)
        count_stmt = count_stmt.where(PopiReceipt.miner_coldkey == miner_coldkey)
    if not include_revoked:
        stmt = stmt.where(PopiReceipt.revoked_at.is_(None))
        count_stmt = count_stmt.where(PopiReceipt.revoked_at.is_(None))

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


@router.post("/receipts", response_model=PopiReceiptRow, status_code=201)
async def mint_popi_receipt(
    payload: PopiReceiptMintRequest,
    _admin: AdminDep,
    session: SessionDep,
) -> PopiReceiptRow:
    async with session.begin():
        return await lane.mint_receipt(session, payload)


@router.post("/receipts/{receipt_id}/revoke", response_model=PopiReceiptRow)
async def revoke_popi_receipt(
    receipt_id: UUID,
    payload: PopiReceiptRevokeRequest,
    _admin: AdminDep,
    session: SessionDep,
) -> PopiReceiptRow:
    async with session.begin():
        return await lane.revoke_receipt(session, receipt_id, payload)


@router.get("/impact", response_model=PopiImpactRecordPage)
async def list_popi_impact_records(
    _admin: AdminDep,
    session: SessionDep,
    submission_id: Annotated[str | None, Query(max_length=128)] = None,
    feature_slug: Annotated[str | None, Query(max_length=96)] = None,
    include_superseded: bool = True,
    limit: LimitQuery = 50,
    offset: OffsetQuery = 0,
) -> PopiImpactRecordPage:
    """Impact records newest first, including replaced ones by default."""
    return await popi_impact.list_impact_records(
        session,
        submission_id=submission_id,
        feature_slug=feature_slug,
        include_superseded=include_superseded,
        limit=limit,
        offset=offset,
    )


@router.post("/impact", response_model=PopiImpactRecordRow, status_code=201)
async def record_popi_impact(
    payload: PopiImpactRecordRequest,
    _admin: AdminDep,
    session: SessionDep,
) -> PopiImpactRecordRow:
    async with session.begin():
        return await lane.record_impact(session, payload)


@router.get("/capabilities", response_model=PopiCapabilityPage)
async def list_popi_capabilities(
    _admin: AdminDep,
    session: SessionDep,
    track: PopiTrack | None = None,
    limit: LimitQuery = 50,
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


@router.post("/capabilities", response_model=PopiCapabilityRow, status_code=201)
async def upsert_popi_capability(
    payload: PopiCapabilityUpsertRequest,
    _admin: AdminDep,
    session: SessionDep,
) -> PopiCapabilityRow:
    async with session.begin():
        return await lane.upsert_capability(session, payload)


@router.get("/evaluations", response_model=PopiEvaluationPage)
async def list_popi_evaluations(
    _admin: AdminDep,
    session: SessionDep,
    track: PopiTrack | None = None,
    council_status: PopiCouncilStatus | None = None,
    submission_id: Annotated[str | None, Query(max_length=128)] = None,
    miner_coldkey: Annotated[str | None, Query(max_length=128)] = None,
    include_superseded: bool = False,
    limit: LimitQuery = 50,
    offset: OffsetQuery = 0,
) -> PopiEvaluationPage:
    stmt = select(PopiEvaluation)
    count_stmt = select(func.count()).select_from(PopiEvaluation)
    if track is not None:
        stmt = stmt.where(PopiEvaluation.track == track)
        count_stmt = count_stmt.where(PopiEvaluation.track == track)
    if council_status is not None:
        stmt = stmt.where(PopiEvaluation.council_status == council_status)
        count_stmt = count_stmt.where(PopiEvaluation.council_status == council_status)
    if submission_id is not None:
        stmt = stmt.where(PopiEvaluation.submission_id == submission_id)
        count_stmt = count_stmt.where(PopiEvaluation.submission_id == submission_id)
    if miner_coldkey is not None:
        stmt = stmt.where(PopiEvaluation.miner_coldkey == miner_coldkey)
        count_stmt = count_stmt.where(PopiEvaluation.miner_coldkey == miner_coldkey)
    if not include_superseded:
        stmt = stmt.where(PopiEvaluation.superseded_at.is_(None))
        count_stmt = count_stmt.where(PopiEvaluation.superseded_at.is_(None))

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
        items=[lane.evaluation_to_row(e, impact=impact) for e in rows],
        count=count,
        limit=limit,
        offset=offset,
    )


@router.post("/evaluations", response_model=PopiEvaluationRow, status_code=201)
async def record_popi_evaluation(
    payload: PopiEvaluationRecordRequest,
    _admin: AdminDep,
    session: SessionDep,
) -> PopiEvaluationRow:
    async with session.begin():
        return await lane.record_evaluation(session, payload)


@router.post("/evaluations/{evaluation_id}/retry", response_model=PopiEvaluationRow)
async def retry_popi_evaluation(
    evaluation_id: UUID,
    payload: PopiEvaluationRetryRequest,
    request: Request,
    _admin: AdminDep,
    session: SessionDep,
) -> PopiEvaluationRow:
    async with session.begin():
        row = await lane.retry_evaluation(session, evaluation_id, payload)
    loop = getattr(request.app.state, "popi_council_loop", None)
    if loop is not None:
        loop.clear_backoff(row.track, row.submission_id, row.source_sha256)
    return row
