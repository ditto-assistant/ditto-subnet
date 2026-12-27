"""Operator and public endpoints for merged-contribution PoPI.

Writes need Backroom's operator proof, so the recorded actor is the signed-in
person and not a name in the request.
"""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, Response
from sqlalchemy.ext.asyncio import AsyncSession

from ditto.api_models.http_errors import HttpErrorEnvelope
from ditto.api_models.popi_contributions import (
    PopiContributionDecisionRequest,
    PopiContributionHealth,
    PopiContributionMintRequest,
    PopiContributionPage,
    PopiContributionPreview,
    PopiContributionRegisterRequest,
    PopiContributionTaskCloseRequest,
    PopiContributionTaskPage,
    PopiContributionTaskRequest,
    PopiContributionTaskView,
    PopiContributionView,
)
from ditto.api_server import popi_contribution_recheck as recheck
from ditto.api_server import popi_contribution_rewards as rewards
from ditto.api_server import popi_contributions as contributions
from ditto.api_server.dependencies import get_session
from ditto.api_server.endpoints.admin_quarantine import require_admin
from ditto.api_server.endpoints.public import _current_registration
from ditto.api_server.no_store import no_store
from ditto.api_server.operator_proof import require_operator_proof

router = APIRouter(
    prefix="/admin/popi/contributions",
    tags=["admin"],
    dependencies=[Depends(no_store), Depends(require_admin)],
)
public_router = APIRouter(prefix="/public/popi/contributions", tags=["public"])
PUBLIC_CACHE_CONTROL = "public, max-age=30, stale-while-revalidate=120"
SessionDep = Annotated[AsyncSession, Depends(get_session)]
ActorDep = Annotated[str, Depends(require_operator_proof)]
LimitQuery = Annotated[int, Query(ge=1, le=200)]
OffsetQuery = Annotated[int, Query(ge=0, le=100_000)]


def _errors(*statuses: int) -> dict[int | str, dict[str, object]]:
    return {status: {"model": HttpErrorEnvelope} for status in statuses}


@router.get("", response_model=PopiContributionPage)
async def list_popi_contributions(
    session: SessionDep, limit: LimitQuery = 50, offset: OffsetQuery = 0
) -> PopiContributionPage:
    """Registered pull requests with their latest check, newest first."""
    return await rewards.list_contributions(session, limit=limit, offset=offset)


@router.get("/tasks", response_model=PopiContributionTaskPage)
async def list_popi_contribution_tasks(
    session: SessionDep,
    include_closed: bool = True,
    limit: LimitQuery = 50,
    offset: OffsetQuery = 0,
) -> PopiContributionTaskPage:
    return await contributions.list_tasks(
        session, include_closed=include_closed, limit=limit, offset=offset
    )


@router.post(
    "/tasks",
    response_model=PopiContributionTaskView,
    status_code=201,
    responses=_errors(400, 403, 409, 503),
)
async def publish_popi_contribution_task(
    body: PopiContributionTaskRequest, request: Request, actor: ActorDep
) -> PopiContributionTaskView:
    """Publish a task for an open issue. Its terms can never be edited."""
    state = request.app.state
    return await contributions.publish_task(
        state.session_maker, github=state.github_link, body=body, actor=actor
    )


@router.post(
    "/tasks/{task_id}/close",
    response_model=PopiContributionTaskView,
    responses=_errors(403, 404, 409, 503),
)
async def close_popi_contribution_task(
    task_id: UUID,
    body: PopiContributionTaskCloseRequest,
    actor: ActorDep,
    session: SessionDep,
) -> PopiContributionTaskView:
    async with session.begin():
        return await contributions.close_task(
            session, task_id=task_id, body=body, actor=actor
        )


@router.post(
    "",
    response_model=PopiContributionView,
    status_code=201,
    responses=_errors(403, 404, 409, 503),
)
async def register_popi_contribution(
    body: PopiContributionRegisterRequest, request: Request, actor: ActorDep
) -> PopiContributionView:
    """Name a pull request for a task; its author and dates come from GitHub."""
    state = request.app.state
    contribution_id = await contributions.register_contribution(
        state.session_maker, github=state.github_link, body=body, actor=actor
    )
    async with state.session_maker() as session:
        return await rewards.view(session, contribution_id)


@router.post(
    "/{contribution_id}/check",
    response_model=PopiContributionView,
    responses=_errors(403, 404, 409, 503),
)
async def check_popi_contribution(
    contribution_id: UUID, request: Request, _actor: ActorDep
) -> PopiContributionView:
    """Read GitHub, the author's link and the agreement again, and record it."""
    state = request.app.state
    await contributions.check_contribution(
        state.session_maker,
        github=state.github_link,
        chain=state.chain,
        netuid=state.config.chain.netuid,
        contribution_id=contribution_id,
    )
    async with state.session_maker() as session:
        return await rewards.view(session, contribution_id)


@router.post(
    "/{contribution_id}/decisions",
    response_model=PopiContributionView,
    responses=_errors(403, 404, 409, 503),
)
async def decide_popi_contribution(
    contribution_id: UUID,
    body: PopiContributionDecisionRequest,
    actor: ActorDep,
    session: SessionDep,
) -> PopiContributionView:
    """Propose a tier, approve the proposed tier, or reject the contribution."""
    async with session.begin():
        return await rewards.record_decision(
            session, contribution_id=contribution_id, body=body, actor=actor
        )


@router.post(
    "/{contribution_id}/mint",
    response_model=PopiContributionView,
    status_code=201,
    responses=_errors(400, 403, 404, 409, 503),
)
async def mint_popi_contribution(
    contribution_id: UUID,
    body: PopiContributionMintRequest,
    request: Request,
    actor: ActorDep,
) -> PopiContributionView:
    """Check everything again and mint the approved tier.

    Refused until the owner confirms the policy. The receipt pays nothing while
    the bucket's share is 0.
    """
    state = request.app.state
    return await rewards.mint_contribution_receipt(
        state.session_maker,
        github=state.github_link,
        chain=state.chain,
        netuid=state.config.chain.netuid,
        contribution_id=contribution_id,
        body=body,
        actor=actor,
    )


async def _preview(request: Request, session: AsyncSession) -> PopiContributionPreview:
    registration = await _current_registration(request)
    return await rewards.build_preview(
        session,
        registered_hotkeys=registration.uids_by_hotkey if registration else None,
    )


@router.get("/preview", response_model=PopiContributionPreview)
async def get_popi_contribution_preview(
    request: Request, session: SessionDep
) -> PopiContributionPreview:
    """The public preview without the public cache in front of it."""
    return await _preview(request, session)


@public_router.get("/preview", response_model=PopiContributionPreview)
async def public_popi_contribution_preview(
    request: Request, response: Response, session: SessionDep
) -> PopiContributionPreview:
    """What merged contributions would have received. Nothing here is paid."""
    response.headers["Cache-Control"] = PUBLIC_CACHE_CONTROL
    return await _preview(request, session)


@public_router.get("/health", response_model=PopiContributionHealth)
async def public_popi_contribution_health(
    response: Response, session: SessionDep
) -> PopiContributionHealth:
    """How many contributions need a person, without saying which."""
    response.headers["Cache-Control"] = PUBLIC_CACHE_CONTROL
    return await recheck.health(session)


@public_router.get("/tasks", response_model=PopiContributionTaskPage)
async def public_popi_contribution_tasks(
    response: Response,
    session: SessionDep,
    include_closed: bool = False,
    limit: LimitQuery = 50,
    offset: OffsetQuery = 0,
) -> PopiContributionTaskPage:
    """Published tasks. Work on anything else does not count."""
    response.headers["Cache-Control"] = PUBLIC_CACHE_CONTROL
    return await contributions.list_tasks(
        session, include_closed=include_closed, limit=limit, offset=offset
    )
