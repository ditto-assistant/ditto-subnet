"""Operator reads and the one settings write for the Cathedral eval offload.

All routes take the admin bearer (Backroom server-side). The settings write
needs ``expected_version`` (optimistic concurrency), an operator reason of at
least 8 characters, the signed-in actor, and the exact confirmation phrase
``APPLY CATHEDRAL EVAL <MODE>``; Backroom exposes it only to write-scope
operators. Every write lands in ``cathedral_eval_settings_audit``.
"""

from __future__ import annotations

import base64
import binascii
import json
from datetime import UTC
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request, Response
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ditto.api_models.cathedral_eval import (
    CATHEDRAL_VERIFIER_PROTOCOL,
    CathedralAttestationDetail,
    CathedralAttestationPage,
    CathedralEvalSettingsAuditPage,
    CathedralEvalSettingsAuditRow,
    CathedralEvalSettingsUpdate,
    CathedralEvalSettingsView,
    CathedralLeasePage,
    CathedralLeaseRequeueRequest,
    CathedralLeaseRequeueResponse,
    CathedralLeaseRow,
    CathedralShadowDiffs,
    CathedralValidatorVerdictRow,
    CathedralVerifierFleet,
    CathedralVerifierFleetRow,
)
from ditto.api_server import cathedral_eval as lane
from ditto.api_server.dependencies import get_session
from ditto.api_server.endpoints.admin_quarantine import require_admin
from ditto.db.models import (
    CathedralEvalAttestation,
    CathedralEvalLease,
    CathedralEvalSettingsAudit,
    CathedralEvalValidatorVerdict,
    ValidatorHeartbeat,
)

router = APIRouter(prefix="/admin/cathedral-eval", tags=["admin"])
SessionDep = Annotated[AsyncSession, Depends(get_session)]
AdminDep = Annotated[None, Depends(require_admin)]
LeaseIdPath = Annotated[str, Path(pattern=r"^cel_[0-9a-f]{32}$")]
LimitQuery = Annotated[int, Query(ge=1, le=200)]
OffsetQuery = Annotated[int, Query(ge=0, le=100_000)]


@router.get("/settings", response_model=CathedralEvalSettingsView)
async def get_settings(
    _admin: AdminDep, session: SessionDep
) -> CathedralEvalSettingsView:
    values, row = await lane.load_settings(session)
    return lane.settings_view(values, row)


@router.put("/settings", response_model=CathedralEvalSettingsView)
async def put_settings(
    payload: CathedralEvalSettingsUpdate,
    request: Request,
    _admin: AdminDep,
    session: SessionDep,
) -> CathedralEvalSettingsView:
    async with session.begin():
        return await lane.apply_settings(
            session, payload, now=lane.cathedral_now(request)
        )


@router.get("/settings/audit", response_model=CathedralEvalSettingsAuditPage)
async def settings_audit(
    _admin: AdminDep,
    session: SessionDep,
    limit: LimitQuery = 50,
    offset: OffsetQuery = 0,
) -> CathedralEvalSettingsAuditPage:
    rows = (
        await session.scalars(
            select(CathedralEvalSettingsAudit)
            .order_by(CathedralEvalSettingsAudit.id.desc())
            .limit(limit)
            .offset(offset)
        )
    ).all()
    count = await session.scalar(
        select(func.count()).select_from(CathedralEvalSettingsAudit)
    )
    return CathedralEvalSettingsAuditPage(
        items=[
            CathedralEvalSettingsAuditRow(
                id=row.id,
                version=row.version,
                actor=row.actor,
                reason=row.reason,
                before=row.before,
                after=row.after,
                created_at=row.created_at,
            )
            for row in rows
        ],
        count=int(count or 0),
        limit=limit,
        offset=offset,
    )


@router.get("/attestations", response_model=CathedralAttestationPage)
async def list_attestations(
    _admin: AdminDep,
    session: SessionDep,
    status: Literal["verified", "rejected"] | None = None,
    code: Annotated[str | None, Query(pattern=r"^[a-z][a-z0-9_]{0,63}$")] = None,
    agent_id: UUID | None = None,
    limit: LimitQuery = 50,
    offset: OffsetQuery = 0,
) -> CathedralAttestationPage:
    filters = []
    if status is not None:
        filters.append(CathedralEvalAttestation.platform_verdict == status)
    if code is not None:
        filters.append(CathedralEvalAttestation.rejection_code == code)
    if agent_id is not None:
        filters.append(CathedralEvalAttestation.agent_id == agent_id)
    rows = (
        await session.execute(
            select(*lane.ATTESTATION_SUMMARY_COLUMNS)
            .where(*filters)
            .order_by(CathedralEvalAttestation.id.desc())
            .limit(limit)
            .offset(offset)
        )
    ).all()
    count = await session.scalar(
        select(func.count()).select_from(CathedralEvalAttestation).where(*filters)
    )
    counts = await lane.verdict_counts(session, [row.bundle_sha256 for row in rows])
    return CathedralAttestationPage(
        items=[
            lane.attestation_row(
                row,
                verified_by=counts.get(row.bundle_sha256, (0, 0))[0],
                rejected_by=counts.get(row.bundle_sha256, (0, 0))[1],
            )
            for row in rows
        ],
        count=int(count or 0),
        limit=limit,
        offset=offset,
    )


@router.get("/attestations/{bundle_sha256}", response_model=CathedralAttestationDetail)
async def get_attestation(
    bundle_sha256: Annotated[str, Path(pattern=r"^[0-9a-f]{64}$")],
    _admin: AdminDep,
    session: SessionDep,
) -> CathedralAttestationDetail:
    row = (
        await session.execute(
            select(
                *lane.ATTESTATION_SUMMARY_COLUMNS,
                CathedralEvalAttestation.bundle,
                CathedralEvalLease,
            )
            .join(
                CathedralEvalLease,
                CathedralEvalLease.lease_id == CathedralEvalAttestation.lease_id,
            )
            .where(CathedralEvalAttestation.bundle_sha256 == bundle_sha256)
        )
    ).first()
    if row is None:
        raise HTTPException(404, "unknown bundle")
    verdicts = (
        await session.scalars(
            select(CathedralEvalValidatorVerdict)
            .where(CathedralEvalValidatorVerdict.bundle_sha256 == bundle_sha256)
            .order_by(CathedralEvalValidatorVerdict.validator_hotkey)
        )
    ).all()
    verified = sum(1 for v in verdicts if v.verdict == "verified")
    statement = None
    try:
        raw = base64.b64decode(row.bundle.get("statement_b64", ""), validate=True)
        parsed = json.loads(raw)
        statement = parsed if isinstance(parsed, dict) else None
    except (ValueError, binascii.Error, TypeError, AttributeError):
        statement = None
    return CathedralAttestationDetail(
        attestation=lane.attestation_row(
            row, verified_by=verified, rejected_by=len(verdicts) - verified
        ),
        lease=lane.lease_public(row.CathedralEvalLease).to_json(),
        runner_policy=row.CathedralEvalLease.runner_policy,
        statement=statement,
        validator_verdicts=[
            CathedralValidatorVerdictRow(
                validator_hotkey=v.validator_hotkey,
                verdict=v.verdict,  # type: ignore[arg-type]
                code=v.code,
                protocol=v.protocol,
                reported_at=v.reported_at,
            )
            for v in verdicts
        ],
        bundle_bytes=len(json.dumps(row.bundle, separators=(",", ":"))),
    )


@router.get("/shadow-diffs", response_model=CathedralShadowDiffs)
async def shadow_diffs(
    request: Request,
    _admin: AdminDep,
    session: SessionDep,
    limit: LimitQuery = 100,
    offset: OffsetQuery = 0,
) -> CathedralShadowDiffs:
    """Per-agent Cathedral vs validator-median composites, and the summary."""
    values, _ = await lane.load_settings(session)
    rows = [
        lane.shadow_diff_row(pair, z_limit=values.score_diff_z)
        for pair in await lane.shadow_pairs(session, now=lane.cathedral_now(request))
    ]
    return CathedralShadowDiffs(
        summary=lane.shadow_summary(
            rows,
            disagreements=await lane.count_disagreements(session),
            z_limit=values.score_diff_z,
        ),
        rows=rows[offset : offset + limit],
        count=len(rows),
        limit=limit,
        offset=offset,
    )


@router.get("/verifier-fleet", response_model=CathedralVerifierFleet)
async def verifier_fleet(
    request: Request, _admin: AdminDep, session: SessionDep
) -> CathedralVerifierFleet:
    """Per-validator verdict counts, last report and protocol-38 adoption."""
    now = lane.cathedral_now(request)
    reports = (
        await session.execute(
            select(
                CathedralEvalValidatorVerdict.validator_hotkey,
                func.count().filter(
                    CathedralEvalValidatorVerdict.verdict == "verified"
                ),
                func.count().filter(
                    CathedralEvalValidatorVerdict.verdict == "rejected"
                ),
                func.count().filter(
                    CathedralEvalValidatorVerdict.verdict
                    != CathedralEvalAttestation.platform_verdict
                ),
                func.max(CathedralEvalValidatorVerdict.reported_at),
                func.max(CathedralEvalValidatorVerdict.protocol),
            )
            .join(
                CathedralEvalAttestation,
                CathedralEvalAttestation.bundle_sha256
                == CathedralEvalValidatorVerdict.bundle_sha256,
            )
            .group_by(CathedralEvalValidatorVerdict.validator_hotkey)
        )
    ).all()
    heartbeats = {
        hotkey: (protocol, seen_at, mode)
        for hotkey, protocol, seen_at, mode in (
            await session.execute(
                select(
                    ValidatorHeartbeat.validator_hotkey,
                    ValidatorHeartbeat.protocol_version,
                    ValidatorHeartbeat.seen_at,
                    ValidatorHeartbeat.cathedral_verifier["mode"].as_string(),
                )
            )
        ).tuples()
    }

    def _ready(protocol: int | None, mode: str | None) -> bool:
        return (protocol or 0) >= CATHEDRAL_VERIFIER_PROTOCOL and mode == "enforce"

    by_hotkey: dict[str, CathedralVerifierFleetRow] = {}
    for hotkey, verified, rejected, disagreements, last_at, last_protocol in reports:
        protocol, seen_at, mode = heartbeats.get(hotkey, (None, None, None))
        by_hotkey[hotkey] = CathedralVerifierFleetRow(
            validator_hotkey=hotkey,
            verified=int(verified),
            rejected=int(rejected),
            disagreements=int(disagreements),
            last_reported_at=last_at,
            last_report_protocol=last_protocol,
            heartbeat_protocol=protocol,
            heartbeat_seen_at=seen_at,
            verifier_mode=mode,
            supports_verifier=(protocol or 0) >= CATHEDRAL_VERIFIER_PROTOCOL,
            cutover_ready=_ready(protocol, mode),
        )
    live, live_enforcing, fleet_ready = await lane.verifier_fleet_readiness(
        session, now
    )
    live_supporting = 0
    for hotkey, (protocol, seen_at, mode) in heartbeats.items():
        aware = seen_at if seen_at.tzinfo is not None else seen_at.replace(tzinfo=UTC)
        if aware < now - lane.HEARTBEAT_FRESHNESS:
            continue
        live_supporting += int(protocol >= CATHEDRAL_VERIFIER_PROTOCOL)
        by_hotkey.setdefault(
            hotkey,
            CathedralVerifierFleetRow(
                validator_hotkey=hotkey,
                verified=0,
                rejected=0,
                disagreements=0,
                heartbeat_protocol=protocol,
                heartbeat_seen_at=seen_at,
                verifier_mode=mode,
                supports_verifier=protocol >= CATHEDRAL_VERIFIER_PROTOCOL,
                cutover_ready=_ready(protocol, mode),
            ),
        )
    return CathedralVerifierFleet(
        required_protocol=CATHEDRAL_VERIFIER_PROTOCOL,
        live_validators=live,
        live_supporting=live_supporting,
        live_enforcing=live_enforcing,
        fleet_ready=fleet_ready,
        rows=sorted(by_hotkey.values(), key=lambda r: r.validator_hotkey),
    )


@router.get("/leases", response_model=CathedralLeasePage)
async def list_leases(
    response: Response,
    _admin: AdminDep,
    session: SessionDep,
    status: Literal[
        "issued",
        "running",
        "submitted",
        "verified",
        "rejected",
        "infra_failed",
        "expired",
        "requeued",
    ]
    | None = None,
    agent_id: UUID | None = None,
    limit: LimitQuery = 50,
    offset: OffsetQuery = 0,
) -> CathedralLeasePage:
    response.headers["Cache-Control"] = "no-store"
    filters = []
    if status is not None:
        filters.append(CathedralEvalLease.status == status)
    if agent_id is not None:
        filters.append(CathedralEvalLease.agent_id == agent_id)
    # Columns only: the policy snapshot stays out of the listing.
    rows = (
        await session.execute(
            select(
                CathedralEvalLease.lease_id,
                CathedralEvalLease.agent_id,
                CathedralEvalLease.miner_hotkey,
                CathedralEvalLease.bench_version,
                CathedralEvalLease.seed,
                CathedralEvalLease.replicate,
                CathedralEvalLease.purpose,
                CathedralEvalLease.status,
                CathedralEvalLease.weight_eligible,
                CathedralEvalLease.worker_id,
                CathedralEvalLease.dueling_season_id,
                CathedralEvalLease.issued_at,
                CathedralEvalLease.deadline,
                CathedralEvalLease.failure_code,
                CathedralEvalLease.failure_detail,
                CathedralEvalLease.created_at,
                CathedralEvalLease.finished_at,
            )
            .where(*filters)
            .order_by(CathedralEvalLease.created_at.desc())
            .limit(limit)
            .offset(offset)
        )
    ).all()
    count = await session.scalar(
        select(func.count()).select_from(CathedralEvalLease).where(*filters)
    )
    return CathedralLeasePage(
        items=[CathedralLeaseRow.model_validate(row._asdict()) for row in rows],
        count=int(count or 0),
        limit=limit,
        offset=offset,
    )


@router.post(
    "/leases/{lease_id}/requeue",
    response_model=CathedralLeaseRequeueResponse,
    responses={
        404: {"description": "Unknown Cathedral eval lease."},
        409: {"description": "Lease is not requeueable or already has an attestation."},
        422: {"description": "Confirmation phrase mismatch or invalid request."},
    },
)
async def requeue_lease(
    lease_id: LeaseIdPath,
    payload: CathedralLeaseRequeueRequest,
    request: Request,
    response: Response,
    _admin: AdminDep,
    session: SessionDep,
) -> CathedralLeaseRequeueResponse:
    """Manually release an ``infra_failed`` or ``expired`` lease slot."""
    response.headers["Cache-Control"] = "no-store"
    async with session.begin():
        return await lane.requeue_lease(
            session,
            lease_id=lease_id,
            payload=payload,
            now=lane.cathedral_now(request),
        )
