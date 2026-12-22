"""Backroom read of reproduce-under-transform audit telemetry (issue #453).

Surfaces the append-only ``transform_audit`` entries recorded at score
finalization alongside the effective Platform and Go-scorer posture.
Read-only: it changes no setting, score, hold, or row.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from ditto.api_models.transform_audit import (
    AdminTransformAuditResponse,
    TransformAuditEntryView,
    TransformAuditPostureView,
)
from ditto.api_server.dependencies import get_session
from ditto.api_server.endpoints import validator as validator_endpoints
from ditto.api_server.endpoints.admin_quarantine import require_admin
from ditto.db.queries.transform_audit import (
    TransformAuditEntry,
    load_transform_audit_summary,
)

router = APIRouter(tags=["admin"])
SessionDep = Annotated[AsyncSession, Depends(get_session)]
AdminDep = Annotated[None, Depends(require_admin)]

DEFAULT_LIMIT = 20
MAX_LIMIT = 100

# Scorer contract metadata (services/dittobench-api/internal/scorer/v7.go):
# bench_version >= 7 unconditionally enforces the transform-audit penalty in
# compositeGateV7 up to a 40% multiplicative reduction; Platform never opens
# an automatic ATH hold from transform_audit.
SCORER_ENFORCED_MIN_BENCH_VERSION = 7
SCORER_MAX_PENALTY = 0.40


def _entry_view(entry: TransformAuditEntry) -> TransformAuditEntryView:
    return TransformAuditEntryView(
        seq=entry.seq,
        agent_id=entry.agent_id,
        bench_version=entry.bench_version,
        created_at=entry.created_at,
        both_correct=entry.both_correct,
        base_only=entry.base_only,
        transform_only=entry.transform_only,
        both_wrong=entry.both_wrong,
        discordant=entry.discordant,
        pvalue=entry.pvalue,
        failed=entry.failed,
        enforced=entry.enforced,
    )


@router.get(
    "/admin/transform-audit",
    response_model=AdminTransformAuditResponse,
)
async def get_transform_audit(
    _admin: AdminDep,
    session: SessionDep,
    limit: Annotated[int, Query(ge=1, le=MAX_LIMIT)] = DEFAULT_LIMIT,
    failed_only: Annotated[bool, Query()] = False,
    bench_version: Annotated[int | None, Query(ge=1)] = None,
) -> AdminTransformAuditResponse:
    """Transform-audit posture, summary counts, and bounded recent events."""
    now = datetime.now(UTC)
    summary = await load_transform_audit_summary(
        session,
        limit=limit,
        failed_only=failed_only,
        bench_version=bench_version,
    )
    return AdminTransformAuditResponse(
        generated_at=now,
        posture=TransformAuditPostureView(
            audit_bps=validator_endpoints.AUDIT_BPS,
            audit_alpha=validator_endpoints.AUDIT_ALPHA,
            min_discordant=validator_endpoints.AUDIT_MIN_DISCORDANT,
            platform_hold_enforced=False,
            scorer_enforced_min_bench_version=SCORER_ENFORCED_MIN_BENCH_VERSION,
            scorer_max_penalty=SCORER_MAX_PENALTY,
        ),
        total_events=summary.total_events,
        failed_count=summary.failed_count,
        enforced_count=summary.enforced_count,
        latest_created_at=summary.latest_created_at,
        bench_version=bench_version,
        failed_only=failed_only,
        limit=limit,
        events=[_entry_view(entry) for entry in summary.events],
        truncated=summary.truncated,
    )
