"""Admin API endpoints for SN118 Proof of Product Improvement (PoPI / PoBI).

All routes require the Platform admin bearer token (called server-side by Backroom).
Writes also check Backroom's operator proof, and record the signed-in operator instead
of the name in the request when it is valid. Settings updates require optimistic
concurrency (``expected_version``), an operator ``reason`` (>= 8 chars), ``actor``, and
the exact confirmation phrase ``APPLY POPI <MODE>``. Receipt minting requires ``MINT
POPI RECEIPT <slug>``. Agent receipts also need a qualifying impact record
(``popi_impact``) or a public override. The blog post, merge proof and shipped date are
optional at mint and are set later with ``UPDATE POPI RECEIPT <receipt_id>``. Every
receipt change is logged in public.
"""

from __future__ import annotations

import inspect
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, TypeVar
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel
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
    PopiPendingCandidatePage,
    PopiPublicTracksResponse,
    PopiReadyToRewardPage,
    PopiReceiptAuditPage,
    PopiReceiptMintRequest,
    PopiReceiptPage,
    PopiReceiptRevokeRequest,
    PopiReceiptRow,
    PopiReceiptUpdateRequest,
    PopiRewardDecisionRequest,
    PopiSettingsUpdate,
    PopiSettingsView,
    PopiSlaAutoCreditLoopRuntime,
    PopiStatusResponse,
    PopiTrack,
)
from ditto.api_models.popi_economics import (
    PopiEconomicsSnapshot,
    PopiEconomicsWindow,
    Sn118InfraCostScheduleView,
    Sn118InfraCostUpdateRequest,
)
from ditto.api_server import popi as lane
from ditto.api_server import popi_declines, popi_impact
from ditto.api_server import popi_economics as economics
from ditto.api_server.dependencies import get_price_oracle, get_session
from ditto.api_server.endpoints.admin_quarantine import require_admin
from ditto.api_server.operator_proof import OperatorIdentity, observe_operator_proof
from ditto.api_server.popi_council_loop import (
    PendingCandidatesCursorError,
    build_pending_candidates_page,
)
from ditto.api_server.popi_operator_proof import (
    count_recent_alerts,
    popi_write_operator,
)
from ditto.api_server.popi_ready import build_ready_to_reward
from ditto.api_server.pricing import PriceOracle
from ditto.api_server.sla_auto_credit_loop import count_sla_auto_credits_since
from ditto.db.models import PopiCapability, PopiEvaluation, PopiReceipt

router = APIRouter(prefix="/admin/popi", tags=["admin"])
SessionDep = Annotated[AsyncSession, Depends(get_session)]
AdminDep = Annotated[None, Depends(require_admin)]
_Write = TypeVar("_Write", bound=BaseModel)
# Every write takes this. It alerts on, and may refuse, a write that Backroom's
# signed-in operator did not sign.
OperatorDep = Annotated[OperatorIdentity, Depends(popi_write_operator)]
LimitQuery = Annotated[int, Query(ge=1, le=200)]
OffsetQuery = Annotated[int, Query(ge=0, le=100_000)]


def _signed(payload: _Write, operator: OperatorIdentity) -> _Write:
    """Replace the name in the request with the verified operator, if there is one."""
    if operator.actor is None:
        return payload
    return payload.model_copy(update={"actor": operator.actor})


@router.get("/status", response_model=PopiStatusResponse)
async def get_popi_status(
    request: Request,
    _admin: AdminDep,
    operator: Annotated[OperatorIdentity, Depends(observe_operator_proof)],
    session: SessionDep,
) -> PopiStatusResponse:
    now = datetime.now(UTC)
    values, _ = await lane.load_settings(session)
    loop = getattr(request.app.state, "popi_council_loop", None)
    council_runtime = (
        loop.runtime(
            mode=values.mode,
            council_loop_enabled=values.council_loop_enabled,
        )
        if loop is not None
        else None
    )
    granted_last_24h = await count_sla_auto_credits_since(
        session, since=now - timedelta(hours=24)
    )
    sla_loop = getattr(request.app.state, "sla_auto_credit_loop", None)
    sla_runtime = (
        sla_loop.runtime(
            enabled=values.sla_auto_credit_enabled,
            wait_hours=values.sla_auto_credit_wait_hours,
            daily_cap=values.sla_auto_credit_daily_cap,
            granted_last_24h=granted_last_24h,
        )
        if sla_loop is not None
        else PopiSlaAutoCreditLoopRuntime(
            running=False,
            enabled=values.sla_auto_credit_enabled,
            wait_hours=values.sla_auto_credit_wait_hours,
            daily_cap=values.sla_auto_credit_daily_cap,
            granted_last_24h=granted_last_24h,
        )
    )
    status = await lane.build_status(
        session,
        as_of=now,
        council_loop=council_runtime,
        sla_auto_credit_loop=sla_runtime,
    )
    return status.model_copy(
        update={
            "operator_proof": operator.outcome,
            "operator_proof_mode": request.app.state.config.popi_operator_proof_mode,
            "unverified_writes_7d": await count_recent_alerts(session, days=7),
        }
    )


@router.get("/pending-candidates", response_model=PopiPendingCandidatePage)
async def list_popi_pending_candidates(
    _admin: AdminDep,
    session: SessionDep,
    track: PopiTrack | None = None,
    limit: LimitQuery = 50,
    cursor: Annotated[str | None, Query(max_length=512)] = None,
) -> PopiPendingCandidatePage:
    """Read-only feed of Stage-1 gate-passing submissions awaiting council review."""
    try:
        return await build_pending_candidates_page(
            session, track=track, limit=limit, cursor=cursor
        )
    except PendingCandidatesCursorError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


async def _resolve_optional_price_oracle(request: Request) -> PriceOracle | None:
    override = request.app.dependency_overrides.get(get_price_oracle)
    if override is not None:
        raw: Any = override()
        if inspect.isawaitable(raw):
            return await raw
        return raw  # type: ignore[no-any-return]
    return getattr(request.app.state, "price_oracle", None)


@router.get("/economics", response_model=PopiEconomicsSnapshot)
async def get_popi_economics(
    request: Request,
    _admin: AdminDep,
    session: SessionDep,
    window: PopiEconomicsWindow = "since_popi_enforce",
    hours: Annotated[int | None, Query(ge=1, le=744)] = None,
    since: datetime | None = None,
    until: datetime | None = None,
    tao_usd: Annotated[float | None, Query(gt=0.0, le=1_000_000.0)] = None,
) -> PopiEconomicsSnapshot:
    """Unified SN118 & PoPI unit economics, variable costs, and profit metrics."""
    price_oracle = await _resolve_optional_price_oracle(request)
    return await economics.build_popi_economics(
        session,
        window=window,
        hours=hours,
        since=since,
        until=until,
        override_tao_usd=tao_usd,
        price_oracle=price_oracle,
    )


@router.get("/infra-costs", response_model=Sn118InfraCostScheduleView)
async def get_popi_infra_costs(
    _admin: AdminDep,
    session: SessionDep,
) -> Sn118InfraCostScheduleView:
    """Read the CAS-versioned SN118 fixed infrastructure cost schedule."""
    return await economics.load_infra_cost_schedule(session)


@router.put("/infra-costs", response_model=Sn118InfraCostScheduleView)
async def put_popi_infra_costs(
    payload: Sn118InfraCostUpdateRequest,
    _admin: AdminDep,
    operator: OperatorDep,
    session: SessionDep,
) -> Sn118InfraCostScheduleView:
    """Update the SN118 fixed infrastructure cost schedule (CAS + confirmation)."""
    async with session.begin():
        return await economics.apply_infra_cost_schedule(
            session, _signed(payload, operator)
        )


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
    operator: OperatorDep,
    session: SessionDep,
) -> PopiSettingsView:
    async with session.begin():
        return await lane.apply_settings(session, _signed(payload, operator))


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
            stmt.order_by(
                PopiReceipt.taper_started_at.desc(), PopiReceipt.receipt_id.desc()
            )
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
    operator: OperatorDep,
    session: SessionDep,
) -> PopiReceiptRow:
    async with session.begin():
        return await lane.mint_receipt(
            session, _signed(payload, operator), operator_proof=operator.outcome
        )


@router.get(
    "/ready-to-reward",
    response_model=PopiReadyToRewardPage,
    response_model_exclude_none=True,
)
async def list_popi_ready_to_reward(
    _admin: AdminDep,
    session: SessionDep,
    limit: LimitQuery = 50,
    offset: OffsetQuery = 0,
) -> PopiReadyToRewardPage:
    """Accepted evaluations with a qualifying impact record and a mint draft."""
    return await build_ready_to_reward(session, limit=limit, offset=offset)


@router.get("/receipt-audit", response_model=PopiReceiptAuditPage)
async def list_popi_receipt_audit(
    _admin: AdminDep,
    session: SessionDep,
    receipt_id: UUID | None = None,
    limit: LimitQuery = 50,
    offset: OffsetQuery = 0,
) -> PopiReceiptAuditPage:
    """Receipt log newest first, with the operator behind each entry."""
    return await lane.list_receipt_audit(
        session, receipt_id=receipt_id, limit=limit, offset=offset, public_view=False
    )


@router.post("/receipts/{receipt_id}/update", response_model=PopiReceiptRow)
async def update_popi_receipt(
    receipt_id: UUID,
    payload: PopiReceiptUpdateRequest,
    _admin: AdminDep,
    operator: OperatorDep,
    session: SessionDep,
) -> PopiReceiptRow:
    async with session.begin():
        return await lane.update_receipt(
            session,
            receipt_id,
            _signed(payload, operator),
            operator_proof=operator.outcome,
        )


@router.post("/receipts/{receipt_id}/revoke", response_model=PopiReceiptRow)
async def revoke_popi_receipt(
    receipt_id: UUID,
    payload: PopiReceiptRevokeRequest,
    _admin: AdminDep,
    operator: OperatorDep,
    session: SessionDep,
) -> PopiReceiptRow:
    async with session.begin():
        return await lane.revoke_receipt(
            session,
            receipt_id,
            _signed(payload, operator),
            operator_proof=operator.outcome,
        )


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
    operator: OperatorDep,
    session: SessionDep,
) -> PopiImpactRecordRow:
    async with session.begin():
        return await lane.record_impact(session, _signed(payload, operator))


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
    operator: OperatorDep,
    session: SessionDep,
) -> PopiCapabilityRow:
    async with session.begin():
        return await lane.upsert_capability(session, _signed(payload, operator))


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
    decisions = await popi_declines.load(session, {e.submission_id for e in rows})
    return PopiEvaluationPage(
        items=[
            lane.evaluation_to_row(e, impact=impact, decisions=decisions) for e in rows
        ],
        count=count,
        limit=limit,
        offset=offset,
    )


@router.post("/evaluations", response_model=PopiEvaluationRow, status_code=201)
async def record_popi_evaluation(
    payload: PopiEvaluationRecordRequest,
    _admin: AdminDep,
    operator: OperatorDep,
    session: SessionDep,
) -> PopiEvaluationRow:
    effective_payload = _signed(payload, operator)
    if (
        payload.council_votes
        and payload.council_billing_mode is None
        and all(v.billing_mode is None for v in payload.council_votes)
    ):
        effective_payload = effective_payload.model_copy(
            update={"council_billing_mode": "manual_local"}
        )
    async with session.begin():
        return await lane.record_evaluation(session, effective_payload)


@router.post("/evaluations/{evaluation_id}/retry", response_model=PopiEvaluationRow)
async def retry_popi_evaluation(
    evaluation_id: UUID,
    payload: PopiEvaluationRetryRequest,
    request: Request,
    _admin: AdminDep,
    operator: OperatorDep,
    session: SessionDep,
) -> PopiEvaluationRow:
    async with session.begin():
        row = await lane.retry_evaluation(
            session, evaluation_id, _signed(payload, operator)
        )
    loop = getattr(request.app.state, "popi_council_loop", None)
    if loop is not None:
        loop.clear_backoff(row.track, row.submission_id, row.source_sha256)
    return row


@router.post(
    "/evaluations/{evaluation_id}/reward-decision", response_model=PopiEvaluationRow
)
async def decide_popi_reward(
    evaluation_id: UUID,
    payload: PopiRewardDecisionRequest,
    _admin: AdminDep,
    operator: OperatorDep,
    session: SessionDep,
) -> PopiEvaluationRow:
    """Decline the reward for accepted work, or undo that."""
    async with session.begin():
        return await lane.decide_reward(
            session,
            evaluation_id,
            _signed(payload, operator),
            operator_proof=operator.outcome,
        )
