"""Admin API endpoints for SN118 Shadow-Mode Mac Compute Sub-IM (v2).

All routes require the Platform admin bearer token (called server-side by
Backroom MCP and Ditto's Compute Router). Settings mutations require CAS
``expected_version``, an operator ``reason`` (>= 8 chars, unbounded above),
``actor``, and the exact confirmation phrase ``APPLY MAC COMPUTE <MODE>``.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from ditto.api_models.mac_compute import (
    MacComputeLeaseOutcomePage,
    MacComputeLeaseOutcomeRequest,
    MacComputeLeaseOutcomeRow,
    MacComputeLeaseOutcomeType,
    MacComputeNodePage,
    MacComputeNodeRow,
    MacComputeNodeSource,
    MacComputeNodeStatus,
    MacComputeProbeReceiptRequest,
    MacComputeProbeReceiptRow,
    MacComputeSettingsUpdate,
    MacComputeSettingsView,
    MacComputeStatusResponse,
)
from ditto.api_server import mac_compute as lane
from ditto.api_server.dependencies import get_session
from ditto.api_server.endpoints.admin_quarantine import require_admin

router = APIRouter(prefix="/admin/mac-compute", tags=["admin"])
SessionDep = Annotated[AsyncSession, Depends(get_session)]
AdminDep = Annotated[None, Depends(require_admin)]
LimitQuery = Annotated[int, Query(ge=1, le=200)]
OffsetQuery = Annotated[int, Query(ge=0, le=100_000)]
HistoryLimitQuery = Annotated[int, Query(ge=0, le=100)]


@router.get("/status", response_model=MacComputeStatusResponse)
async def get_admin_mac_compute_status(
    _admin: AdminDep,
    session: SessionDep,
) -> MacComputeStatusResponse:
    return await lane.build_status(session)


@router.get("/settings", response_model=MacComputeSettingsView)
async def get_admin_mac_compute_settings(
    _admin: AdminDep,
    session: SessionDep,
    history_limit: HistoryLimitQuery = 20,
) -> MacComputeSettingsView:
    values, row = await lane.load_settings(session)
    history = await lane.load_settings_history(session, limit=history_limit)
    return lane.settings_view(values, row, history=history)


@router.post("/settings", response_model=MacComputeSettingsView)
async def post_admin_mac_compute_settings(
    payload: MacComputeSettingsUpdate,
    _admin: AdminDep,
    session: SessionDep,
) -> MacComputeSettingsView:
    async with session.begin():
        return await lane.apply_settings(session, payload)


@router.get("/nodes", response_model=MacComputeNodePage)
async def list_admin_mac_compute_nodes(
    _admin: AdminDep,
    session: SessionDep,
    owner_hotkey: Annotated[str | None, Query(max_length=128)] = None,
    source: MacComputeNodeSource | None = None,
    status: MacComputeNodeStatus | None = None,
    tier2_only: bool = False,
    limit: LimitQuery = 50,
    offset: OffsetQuery = 0,
) -> MacComputeNodePage:
    return await lane.list_nodes(
        session,
        owner_hotkey=owner_hotkey,
        source=source,
        status=status,
        tier2_only=tier2_only,
        limit=limit,
        offset=offset,
    )


@router.get("/nodes/{node_id}", response_model=MacComputeNodeRow)
async def get_admin_mac_compute_node(
    node_id: str,
    _admin: AdminDep,
    session: SessionDep,
) -> MacComputeNodeRow:
    return await lane.get_node(session, node_id)


@router.post(
    "/probe-receipt", response_model=MacComputeProbeReceiptRow, status_code=201
)
async def post_admin_mac_compute_probe_receipt(
    payload: MacComputeProbeReceiptRequest,
    _admin: AdminDep,
    session: SessionDep,
) -> MacComputeProbeReceiptRow:
    async with session.begin():
        return await lane.record_probe_receipt(session, payload)


@router.post(
    "/lease-outcome", response_model=MacComputeLeaseOutcomeRow, status_code=201
)
async def post_admin_mac_compute_lease_outcome(
    payload: MacComputeLeaseOutcomeRequest,
    _admin: AdminDep,
    session: SessionDep,
) -> MacComputeLeaseOutcomeRow:
    async with session.begin():
        return await lane.record_lease_outcome(session, payload)


@router.get("/lease-outcomes", response_model=MacComputeLeaseOutcomePage)
async def list_admin_mac_compute_lease_outcomes(
    _admin: AdminDep,
    session: SessionDep,
    node_id: Annotated[str | None, Query(max_length=128)] = None,
    outcome: MacComputeLeaseOutcomeType | None = None,
    limit: LimitQuery = 50,
    offset: OffsetQuery = 0,
) -> MacComputeLeaseOutcomePage:
    return await lane.list_lease_outcomes(
        session,
        node_id=node_id,
        outcome=outcome,
        limit=limit,
        offset=offset,
    )
