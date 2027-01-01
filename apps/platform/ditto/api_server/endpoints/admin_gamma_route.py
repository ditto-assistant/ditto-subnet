"""Audited control and visibility for the SN118 -> SN117 gamma-route controller.

``GET`` returns the policy, its revision history, the loop state and recent
decisions (each ``would_set`` with its unsigned signing request). ``POST``
appends one settings revision under the usual expected-revision guard and
typed confirmation. No route here signs or submits a transaction: the only
modes are ``off`` and ``dry_run``.
"""

from __future__ import annotations

import hashlib
import json
import logging
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from ditto.api_models.gamma_route import (
    GAMMA_ROUTE_CONFIRMATION,
    AdminGammaRouteResponse,
    AdminGammaRouteSettingsRequest,
    GammaRouteDecisionRecord,
    GammaRouteLoopStatus,
    GammaRouteSettings,
    GammaRouteSettingsRevision,
)
from ditto.api_server.dependencies import get_session
from ditto.api_server.endpoints.admin_quarantine import require_admin
from ditto.api_server.gamma_route import DEFAULT_SETTINGS, settings_from_row
from ditto.db.models import GammaRouteDecision
from ditto.db.models import GammaRouteSettingsRevision as RevisionRow
from ditto.db.queries.gamma_route import (
    insert_gamma_route_settings_revision,
    latest_gamma_route_settings_revision,
    list_gamma_route_decisions,
    list_gamma_route_settings_revisions,
)

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/admin/gamma-route", tags=["admin"])
SessionDep = Annotated[AsyncSession, Depends(get_session)]
AdminDep = Annotated[None, Depends(require_admin)]


def _checksum(settings: GammaRouteSettings) -> str:
    encoded = json.dumps(
        settings.model_dump(mode="json"), sort_keys=True, separators=(",", ":")
    ).encode()
    return hashlib.sha256(encoded).hexdigest()


def _revision(row: RevisionRow) -> GammaRouteSettingsRevision:
    return GammaRouteSettingsRevision(
        revision=row.revision,
        parent_revision=row.parent_revision,
        settings=settings_from_row(row),
        reason=row.reason,
        actor=row.actor,
        created_at=row.created_at,
        checksum=row.checksum,
    )


def _decision(row: GammaRouteDecision) -> GammaRouteDecisionRecord:
    evidence = row.evidence or {}
    raw_target = evidence.get("target_netuid") if isinstance(evidence, dict) else None
    return GammaRouteDecisionRecord(
        id=row.id,
        created_at=row.created_at,
        settings_revision=row.settings_revision,
        target_netuid=int(raw_target) if isinstance(raw_target, int) else None,
        mode=row.mode,  # type: ignore[arg-type]
        action=row.action,  # type: ignore[arg-type]
        block_number=row.block_number,
        block_hash=row.block_hash,
        spec_version=row.spec_version,
        current_bps=row.current_bps,
        target_bps=row.target_bps,
        desired_bps=row.desired_bps,
        reasons=list(row.reasons or []),
        reserve_usd=row.reserve_usd,
        chain_reserve_usd=row.chain_reserve_usd,
        everyframe_remaining_usd=row.everyframe_remaining_usd,
        everyframe_used_usd=row.everyframe_used_usd,
        spend_usd_per_hour=row.spend_usd_per_hour,
        accrual_usd_per_hour_per_bps=row.accrual_usd_per_hour_per_bps,
        forecast_usd=row.forecast_usd,
        earliest_change_block=row.earliest_change_block,
        signing_request=row.signing_request,
        evidence=row.evidence or {},
        error=row.error,
    )


def _loop_status(request: Request) -> GammaRouteLoopStatus:
    loop = getattr(request.app.state, "gamma_route_loop", None)
    if loop is None:
        return GammaRouteLoopStatus(
            running=False, state="not_started", last_run_at=None, last_error=None
        )
    return GammaRouteLoopStatus(
        running=loop._task is not None,
        state=loop.status,
        last_run_at=loop.last_run_at,
        last_error=loop.last_error,
    )


@router.get("", response_model=AdminGammaRouteResponse)
async def get_gamma_route(
    request: Request,
    _admin: AdminDep,
    session: SessionDep,
    decision_limit: Annotated[int, Query(ge=0, le=200)] = 20,
) -> AdminGammaRouteResponse:
    latest = await latest_gamma_route_settings_revision(session)
    history = await list_gamma_route_settings_revisions(session)
    decisions = (
        await list_gamma_route_decisions(session, limit=decision_limit)
        if decision_limit
        else []
    )
    return AdminGammaRouteResponse(
        current=[_revision(latest)] if latest is not None else [],
        history=[_revision(row) for row in history],
        default=DEFAULT_SETTINGS,
        effective=settings_from_row(latest),
        source="revision" if latest is not None else "default",
        loop=_loop_status(request),
        decisions=[_decision(row) for row in decisions],
    )


@router.post("", response_model=GammaRouteSettingsRevision)
async def create_gamma_route_settings_revision(
    payload: AdminGammaRouteSettingsRequest,
    _admin: AdminDep,
    session: SessionDep,
) -> GammaRouteSettingsRevision:
    if payload.confirmation != GAMMA_ROUTE_CONFIRMATION:
        raise HTTPException(
            status_code=409,
            detail=f"confirmation must be exactly {GAMMA_ROUTE_CONFIRMATION}",
        )
    if len(payload.reason.strip()) < 8:
        raise HTTPException(
            status_code=422, detail="reason must be at least 8 characters"
        )
    latest = await latest_gamma_route_settings_revision(session)
    actual = latest.revision if latest is not None else 0
    if payload.expected_revision != actual:
        raise HTTPException(
            status_code=409,
            detail=(
                "gamma route settings changed; refresh before applying "
                f"(expected {payload.expected_revision}, current {actual})"
            ),
        )
    settings = payload.settings
    try:
        row = await insert_gamma_route_settings_revision(
            session,
            parent_revision=actual,
            settings=settings.model_dump(mode="json"),
            checksum=_checksum(settings),
            reason=payload.reason.strip(),
            actor=payload.actor.strip(),
        )
        await session.commit()
    except IntegrityError as error:
        await session.rollback()
        raise HTTPException(
            status_code=409,
            detail="gamma route settings changed concurrently; refresh and retry",
        ) from error
    await session.refresh(row)
    logger.warning(
        "gamma route settings revision %d by %s: mode=%s emergency_stop=%s (%s)",
        row.revision,
        row.actor,
        settings.mode,
        settings.emergency_stop,
        row.reason,
    )
    return _revision(row)
