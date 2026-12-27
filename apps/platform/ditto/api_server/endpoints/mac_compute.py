"""Public and miner endpoints for SN118 Shadow-Mode Mac Compute Sub-IM.

Routes (mounted under ``/api/v1``):
- ``POST /api/v1/mac-compute/challenge``: mint a single-use 32-byte hex challenge.
- ``POST /api/v1/mac-compute/register``: consume challenge, verify Secure Enclave
  ``mac-runner`` ``AttestationReport``, and register/update the Apple Silicon node.
- ``POST /api/v1/mac-compute/heartbeat``: update slot availability, pause state,
  uptime, and optional fresh attestation.
- ``POST /api/v1/mac-compute/lease-outcomes``: Ditto's Compute Router reports a
  finished lease with its own token, which grants nothing else.
- ``GET /api/v1/mac-compute/leaderboard``: public shadow leaderboard (always
  ``live_emissions_active: false`` while ``mode`` is ``"off"`` or ``"shadow"``).
- ``GET /api/v1/mac-compute/status``: public shadow summary (mode, active Tier 2
  nodes, VM slots, simulated vs live weight).
"""

from __future__ import annotations

import secrets
from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from ditto.api_models.mac_compute import (
    MacComputeChallengeRequest,
    MacComputeChallengeResponse,
    MacComputeHeartbeatRequest,
    MacComputeLeaderboardResponse,
    MacComputeLeaseOutcomeReport,
    MacComputeLeaseOutcomeRow,
    MacComputeNodeRow,
    MacComputeRegisterRequest,
    MacComputeStatusResponse,
)
from ditto.api_server import mac_compute as lane
from ditto.api_server.dependencies import get_session

router = APIRouter(prefix="/mac-compute", tags=["mac-compute"])
SessionDep = Annotated[AsyncSession, Depends(get_session)]
LimitQuery = Annotated[int, Query(ge=1, le=200)]


@router.post("/challenge", response_model=MacComputeChallengeResponse, status_code=201)
async def create_mac_compute_challenge(
    payload: MacComputeChallengeRequest,
    session: SessionDep,
) -> MacComputeChallengeResponse:
    async with session.begin():
        return await lane.mint_challenge(session, payload)


@router.post("/register", response_model=MacComputeNodeRow, status_code=201)
async def register_mac_compute_node(
    payload: MacComputeRegisterRequest,
    session: SessionDep,
) -> MacComputeNodeRow:
    async with session.begin():
        return await lane.register_node(session, payload)


@router.post("/heartbeat", response_model=MacComputeNodeRow)
async def heartbeat_mac_compute_node(
    payload: MacComputeHeartbeatRequest,
    session: SessionDep,
) -> MacComputeNodeRow:
    async with session.begin():
        return await lane.heartbeat_node(session, payload)


async def require_lease_reporter(
    request: Request, authorization: Annotated[str | None, Header()] = None
) -> None:
    expected = request.app.state.config.mac_compute_reporter_token
    if not expected:
        raise HTTPException(503, "Mac Compute job reporting is not configured")
    scheme, _, supplied = (authorization or "").partition(" ")
    if scheme != "Bearer" or not secrets.compare_digest(
        supplied.encode(), expected.encode()
    ):
        raise HTTPException(401, "invalid Mac Compute reporter token")


@router.post(
    "/lease-outcomes",
    response_model=MacComputeLeaseOutcomeRow,
    status_code=201,
    dependencies=[Depends(require_lease_reporter)],
)
async def report_mac_compute_lease_outcome(
    payload: MacComputeLeaseOutcomeReport,
    session: SessionDep,
) -> MacComputeLeaseOutcomeRow:
    async with session.begin():
        return await lane.report_lease_outcome(session, payload)


@router.get("/leaderboard", response_model=MacComputeLeaderboardResponse)
async def get_mac_compute_leaderboard(
    session: SessionDep,
    limit: LimitQuery = 100,
) -> MacComputeLeaderboardResponse:
    return await lane.build_leaderboard(session, limit=limit)


@router.get("/status", response_model=MacComputeStatusResponse)
async def get_mac_compute_status(
    session: SessionDep,
) -> MacComputeStatusResponse:
    return await lane.build_status(session)


@router.get("/nodes/{node_id}", response_model=MacComputeNodeRow)
async def get_mac_compute_node(
    node_id: str,
    session: SessionDep,
) -> MacComputeNodeRow:
    return await lane.get_node(session, node_id)
