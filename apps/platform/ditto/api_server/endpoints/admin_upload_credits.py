"""Admin: give the owner of an earlier upload one free upload.

For an upload that paid a fee and never got a fair try. The miner spends the
credit through the normal upload path, which does not compare amounts for a
credit, so it covers whatever the fee is on that day.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Annotated, Final
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from ditto.api_models.upload_credit_grants import (
    UploadCreditGrantList,
    UploadCreditGrantRequest,
    UploadCreditGrantView,
    UploadCreditPreview,
)
from ditto.api_server.dependencies import get_session
from ditto.api_server.endpoints.admin_quarantine import require_admin
from ditto.api_server.operator_proof import observe_operator_proof
from ditto.db.queries.payments import OPERATOR_GRANT_CREDIT_TTL
from ditto.db.queries.upload_credit_grants import (
    GrantRefusal,
    UploadCreditGrantRow,
    UploadCreditRefusedError,
    grant_upload_credit,
    list_upload_credit_grants,
    upload_credit_target,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/admin/upload-credits", tags=["admin"])
SessionDep = Annotated[AsyncSession, Depends(get_session)]
AdminDep = Annotated[None, Depends(require_admin)]

_REFUSALS: Final[dict[GrantRefusal, tuple[int, str]]] = {
    "unknown_upload": (404, "no such upload"),
    "no_recorded_payment": (409, "Platform has no payment for this upload"),
    "already_granted": (409, "this upload already has a credit"),
    "hotkey_banned": (409, "the hotkey of this upload is banned"),
}


def _refused(refusal: GrantRefusal) -> HTTPException:
    status, detail = _REFUSALS[refusal]
    return HTTPException(status, f"{detail}; nothing was changed")


def _confirmation(agent_id: UUID) -> str:
    return f"CREDIT {agent_id}"


def _view(row: UploadCreditGrantRow) -> UploadCreditGrantView:
    grant = row.grant
    return UploadCreditGrantView.model_validate(
        {
            "original_agent_id": grant.original_agent_id,
            "original_agent_name": row.agent_name,
            "miner_hotkey": grant.miner_hotkey,
            "miner_coldkey": grant.miner_coldkey,
            "original_amount_rao": grant.original_amount_rao,
            "reason": grant.reason,
            "granted_by": grant.granted_by,
            "operator_proof": grant.operator_proof,
            "granted_at": grant.granted_at,
            "state": row.state,
            "expires_at": row.expires_at,
            "spent_agent_id": row.spent_agent_id,
            # The CLI needs a block number, but a credit has no block. Platform
            # finds the credit by hash and index and never reads the number.
            "upload_flags": (
                f"--payment-block-hash {grant.block_hash} --payment-block-number 1 "
                f"--payment-extrinsic-index {grant.extrinsic_index}"
            ),
        }
    )


async def _grant_view(
    session: AsyncSession, *, agent_id: UUID, now: datetime
) -> UploadCreditGrantView:
    rows = await list_upload_credit_grants(session, now=now, limit=1, agent_id=agent_id)
    return _view(rows[0])


@router.get("", response_model=UploadCreditGrantList)
async def list_upload_credits(
    _admin: AdminDep,
    session: SessionDep,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0, le=100_000)] = 0,
) -> UploadCreditGrantList:
    """Every granted credit, newest first, and whether it was used."""
    now = datetime.now(UTC)
    rows = await list_upload_credit_grants(session, now=now, limit=limit, offset=offset)
    return UploadCreditGrantList(grants=[_view(row) for row in rows], generated_at=now)


@router.get("/{agent_id}", response_model=UploadCreditPreview)
async def preview_upload_credit(
    agent_id: UUID, _admin: AdminDep, session: SessionDep
) -> UploadCreditPreview:
    """Show whether one upload can get a credit. Changes nothing."""
    now = datetime.now(UTC)
    target = await upload_credit_target(session, agent_id=agent_id)
    if target is None:
        raise HTTPException(404, "no such upload")
    agent, payment = target.agent, target.payment
    return UploadCreditPreview.model_validate(
        {
            "original_agent_id": agent.agent_id,
            "original_agent_name": agent.name,
            "agent_status": agent.status.value,
            "score_count": target.score_count,
            "submitted_at": agent.created_at,
            "artifact_sha256": agent.sha256,
            "miner_hotkey": agent.miner_hotkey,
            "miner_coldkey": payment.miner_coldkey if payment else None,
            "original_amount_rao": payment.amount_rao if payment else None,
            "can_grant": target.refusal is None,
            "refusal": target.refusal,
            "confirmation": _confirmation(agent_id),
            "expires_after_days": OPERATOR_GRANT_CREDIT_TTL.days,
            "grant": (
                await _grant_view(session, agent_id=agent_id, now=now)
                if target.grant is not None
                else None
            ),
            "generated_at": now,
        }
    )


@router.post("/{agent_id}", response_model=UploadCreditGrantView)
async def create_upload_credit(
    agent_id: UUID,
    body: UploadCreditGrantRequest,
    request: Request,
    _admin: AdminDep,
    session: SessionDep,
) -> UploadCreditGrantView:
    """Grant one credit. An upload can get only one, ever."""
    operator = await observe_operator_proof(request)
    if body.confirmation != _confirmation(agent_id):
        raise HTTPException(
            422,
            f"confirmation must be {_confirmation(agent_id)!r}; nothing was changed",
        )
    now = datetime.now(UTC)
    async with session.begin():
        target = await upload_credit_target(session, agent_id=agent_id)
        if target is None:
            raise _refused("unknown_upload")
        if target.agent.sha256 != body.expected_sha256:
            raise HTTPException(
                409, "expected_sha256 is not this upload's; nothing was changed"
            )
        try:
            await grant_upload_credit(
                session,
                agent_id=agent_id,
                reason=body.reason,
                granted_by=operator.actor or body.actor,
                operator_proof=operator.outcome,
                now=now,
            )
        except UploadCreditRefusedError as error:
            raise _refused(error.refusal) from error
        view = await _grant_view(session, agent_id=agent_id, now=now)
    logger.info(
        "upload credit granted agent_id=%s actor=%s operator_proof=%s",
        agent_id,
        view.granted_by,
        view.operator_proof,
    )
    return view
