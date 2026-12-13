"""Audited Backroom control & public view for submission-fee buyback-and-burn."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from ditto.api_models.submission_fee_buyback import (
    AdminRecordBuybackReceiptRequest,
    AdminSubmissionFeeBuybackRequest,
    AdminSubmissionFeeBuybackResponse,
    PublicSubmissionFeeBuybackResponse,
    SubmissionFeeBuybackReceiptView,
    SubmissionFeeBuybackSweepPreview,
    record_buyback_receipt_confirmation,
    submission_fee_buyback_confirmation,
)
from ditto.api_server.dependencies import get_session
from ditto.api_server.endpoints.admin_quarantine import require_admin
from ditto.api_server.submission_fee_buyback import (
    append_buyback_receipt,
    append_buyback_revision,
    build_sweep_preview,
    compute_buyback_accounting,
    latest_buyback_revision,
    list_buyback_receipts,
    list_buyback_revisions,
    policy_from_row,
    public_receipt_view,
    receipt_view,
    revision_view,
    verify_buyback_receipt_on_chain,
)

admin_router = APIRouter(prefix="/admin/submission-fee-buyback", tags=["admin"])
public_router = APIRouter(prefix="/public/submission-fee-buyback", tags=["public"])
SessionDep = Annotated[AsyncSession, Depends(get_session)]
AdminDep = Annotated[None, Depends(require_admin)]


async def _admin_state(
    session: AsyncSession,
    *,
    default_deposit_address: str,
    history_limit: int = 20,
    receipt_limit: int = 25,
) -> AdminSubmissionFeeBuybackResponse:
    history = (
        await list_buyback_revisions(session, limit=max(history_limit, 1))
        if history_limit > 0
        else []
    )
    latest = history[0] if history else await latest_buyback_revision(session)
    policy = policy_from_row(latest)
    accounting = await compute_buyback_accounting(
        session,
        policy=policy,
        default_deposit_address=default_deposit_address,
    )
    receipts = (
        await list_buyback_receipts(session, limit=receipt_limit)
        if receipt_limit > 0
        else []
    )
    return AdminSubmissionFeeBuybackResponse(
        current=revision_view(latest),
        history=[revision_view(row) for row in history[:history_limit]],
        accounting=accounting,
        recent_receipts=[receipt_view(row) for row in receipts],
    )


@admin_router.get("", response_model=AdminSubmissionFeeBuybackResponse)
async def get_submission_fee_buyback(
    request: Request,
    _admin: AdminDep,
    session: SessionDep,
    history_limit: Annotated[int, Query(ge=0, le=100)] = 20,
    receipt_limit: Annotated[int, Query(ge=0, le=100)] = 25,
) -> AdminSubmissionFeeBuybackResponse:
    return await _admin_state(
        session,
        default_deposit_address=request.app.state.config.upload_payment_address,
        history_limit=history_limit,
        receipt_limit=receipt_limit,
    )


@admin_router.post(
    "", response_model=AdminSubmissionFeeBuybackResponse, status_code=201
)
async def set_submission_fee_buyback(
    payload: AdminSubmissionFeeBuybackRequest,
    request: Request,
    _admin: AdminDep,
    session: SessionDep,
) -> AdminSubmissionFeeBuybackResponse:
    expected_phrase = submission_fee_buyback_confirmation(
        mode=payload.policy.mode,
        buyback_burn_bps=payload.policy.buyback_burn_bps,
        burn_action=payload.policy.burn_action,
        include_readmissions=payload.policy.include_readmissions,
    )
    if payload.confirmation != expected_phrase:
        raise HTTPException(
            status_code=409,
            detail=f"confirmation must be exactly {expected_phrase!r}",
        )
    if payload.policy.mode == "enforce" and payload.policy.buyback_burn_bps == 0:
        raise HTTPException(
            status_code=422,
            detail=(
                "mode='enforce' requires buyback_burn_bps > 0; "
                "use mode='off' or 'shadow' for 0%"
            ),
        )

    latest = await latest_buyback_revision(session)
    current_rev = latest.revision if latest is not None else 0
    if payload.expected_revision != current_rev:
        raise HTTPException(
            status_code=409,
            detail=(
                "submission-fee buyback policy changed; refresh before applying "
                f"(expected {payload.expected_revision}, current {current_rev})"
            ),
        )

    try:
        await append_buyback_revision(
            session,
            parent_revision=current_rev,
            policy=payload.policy,
            reason=payload.reason,
            actor=payload.actor,
            now=datetime.now(UTC),
        )
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        raise HTTPException(
            status_code=409,
            detail="concurrent submission-fee buyback policy write detected",
        ) from exc

    return await _admin_state(
        session,
        default_deposit_address=request.app.state.config.upload_payment_address,
    )


@admin_router.get("/preview", response_model=SubmissionFeeBuybackSweepPreview)
async def preview_submission_fee_buyback_sweep(
    request: Request,
    _admin: AdminDep,
    session: SessionDep,
) -> SubmissionFeeBuybackSweepPreview:
    latest = await latest_buyback_revision(session)
    policy = policy_from_row(latest)
    accounting = await compute_buyback_accounting(
        session,
        policy=policy,
        default_deposit_address=request.app.state.config.upload_payment_address,
    )
    return build_sweep_preview(
        policy_revision=latest.revision if latest is not None else 0,
        policy=policy,
        accounting=accounting,
    )


@admin_router.post(
    "/receipts", response_model=SubmissionFeeBuybackReceiptView, status_code=201
)
async def record_submission_fee_buyback_receipt(
    payload: AdminRecordBuybackReceiptRequest,
    request: Request,
    _admin: AdminDep,
    session: SessionDep,
) -> SubmissionFeeBuybackReceiptView:
    expected_phrase = record_buyback_receipt_confirmation(
        tao_spent_rao=payload.tao_spent_rao,
        alpha_burned_rao=payload.alpha_burned_rao,
        block_number=payload.block_number,
    )
    if payload.confirmation != expected_phrase:
        raise HTTPException(
            status_code=409,
            detail=f"confirmation must be exactly {expected_phrase!r}",
        )

    if payload.verify_on_chain:
        await verify_buyback_receipt_on_chain(
            getattr(request.app.state, "chain", None),
            payload,
        )

    latest = await latest_buyback_revision(session)
    policy_rev = latest.revision if latest is not None else 0
    try:
        row = await append_buyback_receipt(
            session,
            policy_revision=policy_rev,
            burn_action=payload.burn_action,
            target_netuid=payload.target_netuid,
            tao_spent_rao=payload.tao_spent_rao,
            alpha_burned_rao=payload.alpha_burned_rao,
            block_number=payload.block_number,
            block_hash=payload.block_hash,
            extrinsic_index=payload.extrinsic_index,
            extrinsic_hash=payload.extrinsic_hash,
            executor_coldkey=payload.executor_coldkey,
            note=payload.note,
            actor=payload.actor,
            now=datetime.now(UTC),
        )
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        raise HTTPException(
            status_code=409,
            detail=(
                "a buyback-and-burn receipt is already recorded for "
                f"{payload.block_hash}:{payload.extrinsic_index}"
            ),
        ) from exc

    return receipt_view(row)


@public_router.get("", response_model=PublicSubmissionFeeBuybackResponse)
async def get_public_submission_fee_buyback(
    request: Request,
    response: Response,
    session: SessionDep,
    receipt_limit: Annotated[int, Query(ge=0, le=50)] = 20,
) -> PublicSubmissionFeeBuybackResponse:
    """Public transparency summary of SN118 submission-fee buyback-and-burn."""
    response.headers["Cache-Control"] = "public, max-age=30, stale-while-revalidate=120"
    latest = await latest_buyback_revision(session)
    policy = policy_from_row(latest)
    accounting = await compute_buyback_accounting(
        session,
        policy=policy,
        default_deposit_address=request.app.state.config.upload_payment_address,
    )
    receipts = (
        await list_buyback_receipts(session, limit=receipt_limit)
        if receipt_limit > 0
        else []
    )
    return PublicSubmissionFeeBuybackResponse(
        policy_revision=latest.revision if latest is not None else 0,
        mode=policy.mode,
        buyback_burn_bps=policy.buyback_burn_bps,
        buyback_burn_pct=policy.buyback_burn_pct,
        burn_action=policy.burn_action,
        include_readmissions=policy.include_readmissions,
        target_netuid=policy.target_netuid,
        accounting=accounting,
        recent_receipts=[public_receipt_view(row) for row in receipts],
    )
