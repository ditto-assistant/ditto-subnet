"""Cathedral eval offload: worker, validator and public endpoints.

Worker (``Authorization: Bearer $DITTO_CATHEDRAL_EVAL_WORKER_TOKEN``, the
service-token pattern of the legacy screener bearer and the generator
scorer; unset → 503):

- ``POST /api/v1/cathedral-eval/lease`` → 204 or one lease;
- ``POST /api/v1/cathedral-eval/leases/{lease_id}/result`` → verdict;
- ``POST /api/v1/cathedral-eval/leases/{lease_id}/failure`` → infra park.

Room (``Authorization: Bearer <lease-scoped token>`` from the room input):

- ``POST /api/v1/cathedral-eval/leases/{lease_id}/inference/exchange``.

Validator (the scoring-ledger read proof: ``X-Validator-Hotkey`` plus
``X-Validator-Ledger-Nonce`` / ``-Requested-At`` / ``-Signature``, permit, and
a one-time nonce), matching the validator client in #3820:

- ``GET /api/v1/validator/cathedral-eval/attestations?after=&limit=``;
- ``POST /api/v1/validator/cathedral-eval/verdicts`` with a bare JSON array
  of ``{bundle_sha256, verdict, code}``.

Public (``/api/v1/public/…``: SN-531 admission gate, cached 30 s):

- ``GET /api/v1/public/cathedral-eval/status``;
- ``GET /api/v1/public/cathedral-eval/agents/{agent_id}``.
"""

from __future__ import annotations

import base64
import logging
import secrets
from datetime import UTC, datetime
from typing import Annotated, Any
from uuid import UUID

from fastapi import (
    APIRouter,
    Body,
    Depends,
    Header,
    HTTPException,
    Path,
    Query,
    Request,
    Response,
)
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from ditto.api_models.benchmark_contract import benchmark_contract
from ditto.api_models.cathedral_eval import (
    FEED_MAX_LIMIT,
    RESULT_MAX_BYTES,
    VERDICTS_MAX_BYTES,
    VERDICTS_MAX_ITEMS,
    CathedralAttestationFeed,
    CathedralAttestationFeedItem,
    CathedralExchangeRequest,
    CathedralFailureRequest,
    CathedralFailureResponse,
    CathedralLeaseRequest,
    CathedralLeaseResponse,
    CathedralPublicAgentStatus,
    CathedralPublicStatus,
    CathedralResultRequest,
    CathedralResultResponse,
    CathedralVerdictReport,
    CathedralVerdictsResponse,
)
from ditto.api_models.inference import InferenceExchangeResponse
from ditto.api_models.validator import JobResponse
from ditto.api_server import cathedral_eval as lane
from ditto.api_server.dependencies import get_session, get_storage_client
from ditto.api_server.dueling_seasons import agent_owner_key
from ditto.api_server.endpoints.inference import exchange_response
from ditto.api_server.endpoints.scoring import _authorize_ledger_request
from ditto.api_server.endpoints.validator import ChainDep, _inference_grant_offer
from ditto.api_server.inference_concurrency_settings import resolved_proxy_config
from ditto.api_server.storage import S3StorageClient
from ditto.db.models import (
    Agent,
    CathedralEvalAttestation,
    CathedralEvalLease,
    ValidatorHeartbeat,
)
from ditto.db.models import (
    CathedralEvalValidatorVerdict as VerdictRow,
)
from ditto.db.queries.inference import activate_inference_grant
from ditto.db.queries.validator_auth import (
    ValidatorRequestReplayError,
    consume_validator_nonce,
    nonce_expires_at,
)
from ditto_cathedral_attestation import canonical_json
from ditto_screening_protocol.dueling import DUELING_SLICE_MODE

logger = logging.getLogger(__name__)
SessionDep = Annotated[AsyncSession, Depends(get_session)]
StorageDep = Annotated[S3StorageClient, Depends(get_storage_client)]
LeaseIdPath = Annotated[str, Path(pattern=r"^cel_[0-9a-f]{32}$")]

RESULT_BODY_MAX_BYTES = RESULT_MAX_BYTES + 64 * 1024
PUBLIC_CACHE = "public, max-age=30"

worker_router = APIRouter(prefix="/cathedral-eval", tags=["cathedral-eval"])
validator_router = APIRouter(
    prefix="/validator/cathedral-eval", tags=["validator", "cathedral-eval"]
)
public_router = APIRouter(prefix="/public/cathedral-eval", tags=["public"])


async def require_cathedral_worker(
    request: Request, authorization: Annotated[str | None, Header()] = None
) -> None:
    expected = request.app.state.config.cathedral_eval_worker_token
    if expected is None:
        raise HTTPException(503, "Cathedral eval worker is not configured")
    prefix = "Bearer "
    if authorization is None or not authorization.startswith(prefix):
        raise HTTPException(401, "missing Cathedral worker bearer token")
    if not secrets.compare_digest(authorization[len(prefix) :], expected):
        raise HTTPException(401, "invalid Cathedral worker bearer token")


WorkerDep = Annotated[None, Depends(require_cathedral_worker)]


# ─── Worker ──────────────────────────────────────────────────────────────────


class _NoLease(Exception):
    """Roll the issuing transaction back and answer 204."""


def _no_lease() -> Response:
    return Response(status_code=204, headers={"Cache-Control": "no-store"})


@worker_router.post(
    "/lease",
    response_model=CathedralLeaseResponse,
    responses={
        204: {"description": "Lane off, at capacity, or nothing eligible."},
        503: {"description": "Cathedral eval worker token is not configured."},
    },
)
async def lease(
    payload: CathedralLeaseRequest,
    request: Request,
    response: Response,
    _worker: WorkerDep,
    session: SessionDep,
    storage: StorageDep,
) -> CathedralLeaseResponse | Response:
    """Issue one Cathedral eval lease, or 204.

    The lease is ``LeasePublic.to_json()`` with a fresh single-use nonce
    (``secrets.token_bytes(32)``). Its inference capability is minted exactly
    as a validator lease mints one, on a ``cathedral_eval`` ticket held by the
    lease's Platform-owned runner identity; the room binds it to its own
    broker key through ``.../inference/exchange`` with the lease-scoped token
    in ``room_input_b64``. A lease the relay cannot serve is never issued.
    """
    response.headers["Cache-Control"] = "no-store"
    now = lane.cathedral_now(request)
    values, _ = await lane.load_settings(session)
    from ditto.api_server import popi as popi_lane

    popi_settings, _ = await popi_lane.load_settings(session)
    policy = None
    if values.mode != "off":
        policy = lane.parse_policy(values.runner_policy)
    candidate = None
    if policy is not None:
        candidate = await lane.select_candidate(
            session,
            values,
            now,
            disable_dueling_seasons=popi_settings.disable_dueling_seasons,
            replicates_needed=lane.effective_replicates(values, popi_settings.mode),
        )
    await session.rollback()
    if policy is None or candidate is None:
        return _no_lease()
    resolved = await lane.resolve_slice(
        getattr(request.app.state, "session_maker", None),
        candidate,
        now,
        disable_dueling_seasons=popi_settings.disable_dueling_seasons,
        storage=getattr(request.app.state, "storage", None),
    )
    if resolved is None:
        return _no_lease()
    # Resolved on their own sessions, before the issuing transaction opens.
    inference_config = await resolved_proxy_config(
        request.app.state, request.app.state.config.inference_proxy
    )
    concurrency = getattr(request.app.state, "inference_concurrency_settings", None)
    inference_settings = (
        await concurrency.resolve(getattr(request.app.state, "session_maker", None))
        if concurrency is not None
        else None
    )
    token = secrets.token_urlsafe(32)
    try:
        async with session.begin():
            row = await lane.issue_lease(
                session,
                candidate=candidate,
                resolved=resolved,
                policy=policy,
                worker_id=payload.worker_id,
                now=now,
            )
            if row is None:
                raise _NoLease
            grant = await lane.mint_runner_grant(
                session, lease=row, inference_config=inference_config, now=now
            )
            if grant is None:
                logger.warning(
                    "cathedral lease refused: no inference grant agent=%s v%d",
                    row.agent_id,
                    row.bench_version,
                )
                raise _NoLease
            row.grant_id = grant.grant_id
            row.exchange_token_digest = lane.token_digest(token)
            agent = await session.get(Agent, row.agent_id)
            assert agent is not None
            lease_public = lane.lease_public(row)
            contract = benchmark_contract(row.bench_version)
            dueling: dict[str, Any] = {}
            if resolved.slice_sha256 is not None:
                dueling = {
                    "dueling_slice_mode": DUELING_SLICE_MODE,
                    "dueling_slice_bytes": lane.slice_b64(resolved),
                    "expected_slice_sha256": resolved.slice_sha256,
                    "dueling_owner_key": await agent_owner_key(session, agent),
                    "dueling_season_id": row.dueling_season_id,
                }
            offer = _inference_grant_offer(
                request=request, grant=grant, bench_version=row.bench_version
            )
            job = JobResponse(
                **dueling,
                agent_id=row.agent_id,
                slot_id="slot-0",
                miner_hotkey=row.miner_hotkey,
                sha256=agent.sha256,
                deadline=datetime.fromtimestamp(row.deadline, UTC),
                seed=row.seed,
                seed_scope="agent",
                dataset_sha256=row.dataset_sha256,
                run_size=agent.dataset_run_size,
                bench_version=row.bench_version,
                minimum_screening_policy_version=(
                    contract.minimum_screening_policy_version
                ),
                requires_screened_image=contract.requires_screened_image,
                benchmark_runtime=(
                    inference_settings.benchmark_runtime
                    if inference_settings is not None and row.bench_version >= 10
                    else None
                ),
                inference=offer,
            )
            artifact = {
                "screened_image_sha256": agent.screened_image_sha256,
                "screened_image_size_bytes": agent.screened_image_size_bytes,
                "screened_image_id": agent.screened_image_id,
                "screened_image_ref": agent.screened_image_ref,
                "tarball_sha256": agent.sha256,
                "tarball_url": None,
            }
            runner_policy = dict(row.runner_policy)
            lease_id = row.lease_id
    except _NoLease:
        return _no_lease()
    artifact["screened_image_url"] = await storage.presigned_get_url(
        key=(
            f"{candidate.agent_id}/screened-images/"
            f"{candidate.screened_image_upload_id}.tar"
        ),
        expires_in=int(lane.IMAGE_URL_TTL.total_seconds()),
    )
    public_base = request.app.state.config.inference_proxy.public_base_url
    room_input: dict[str, Any] = {
        **lease_public.to_json(),
        "room_input_schema": lane.ROOM_INPUT_SCHEMA,
        "runner_policy": runner_policy,
        "job": job.model_dump(mode="json"),
        "artifact": artifact,
        "inference_exchange": {
            "url": (
                f"{public_base}/api/v1/cathedral-eval/leases/{lease_id}"
                "/inference/exchange"
            ),
            "token": token,
        },
    }
    if offer.proxy_url.startswith("https://"):
        room_input["scorer"] = {"inference_transport_url": offer.proxy_url}
    return CathedralLeaseResponse(
        lease=lease_public.to_json(),
        runner_policy=runner_policy,
        room_input_b64=base64.b64encode(canonical_json(room_input)).decode("ascii"),
    )


@worker_router.post(
    "/leases/{lease_id}/inference/exchange",
    response_model=InferenceExchangeResponse,
)
async def room_inference_exchange(
    lease_id: LeaseIdPath,
    payload: CathedralExchangeRequest,
    request: Request,
    response: Response,
    session: SessionDep,
    authorization: Annotated[str | None, Header()] = None,
) -> InferenceExchangeResponse:
    """Bind the lease's ticket-scoped grant to the room's broker key.

    Authenticated by the lease-scoped bearer Platform put in the room input:
    valid for this one lease, until its deadline, and revoked when the lease
    takes a result or a failure. The grant activation is the validator
    exchange's own (``activate_inference_grant``) under the lease's runner
    identity, so the answer and every later relay admission are unchanged.
    """
    config = request.app.state.config.inference_proxy
    if not config.enabled:
        raise HTTPException(404, "inference proxy is disabled")
    prefix = "Bearer "
    if authorization is None or not authorization.startswith(prefix):
        raise HTTPException(401, "missing lease exchange token")
    presented = lane.token_digest(authorization[len(prefix) :])
    if payload.lease_id != lease_id:
        raise HTTPException(401, "invalid lease exchange token")
    now = lane.cathedral_now(request)
    if abs(now - payload.requested_at.astimezone(UTC)) > lane.EXCHANGE_MAX_AGE:
        raise HTTPException(409, "inference exchange is stale")
    async with session.begin():
        row = await session.scalar(
            select(CathedralEvalLease)
            .where(CathedralEvalLease.lease_id == lease_id)
            .with_for_update()
        )
        if (
            row is None
            or row.exchange_token_digest is None
            or not secrets.compare_digest(presented, row.exchange_token_digest)
        ):
            raise HTTPException(401, "invalid lease exchange token")
        if row.status not in lane.ACTIVE_STATUSES or row.deadline <= int(
            now.timestamp()
        ):
            raise HTTPException(409, "lease is not live")
        if row.grant_id != payload.grant_id:
            raise HTTPException(409, "grant is not this lease's grant")
        try:
            await consume_validator_nonce(
                session,
                nonce=payload.nonce,
                validator_hotkey=row.runner_hotkey,
                now=now,
                expires_at=nonce_expires_at(
                    now=now,
                    requested_at=payload.requested_at,
                    max_age=lane.EXCHANGE_MAX_AGE,
                ),
            )
        except ValidatorRequestReplayError as error:
            raise HTTPException(
                409, "inference exchange nonce was already used"
            ) from error
        activated = await activate_inference_grant(
            session,
            grant_id=payload.grant_id,
            validator_hotkey=row.runner_hotkey,
            broker_public_key=payload.broker_public_key,
            now=now,
            config=config,
        )
        if activated is not None:
            row.status = "running"
            row.updated_at = now
    if activated is None:
        raise HTTPException(409, "inference grant is not live")
    grant, bearer = activated
    return exchange_response(grant, bearer, config=config, response=response)


@worker_router.post(
    "/leases/{lease_id}/result",
    response_model=CathedralResultResponse,
    responses={
        409: {"description": "Lease already has a result, is inactive, or expired."}
    },
)
async def submit_result(
    lease_id: LeaseIdPath,
    payload: CathedralResultRequest,
    request: Request,
    response: Response,
    _worker: WorkerDep,
    session: SessionDep,
) -> CathedralResultResponse:
    """Verify the bundle on ingest and store it, verified or rejected.

    A lease takes exactly one result: a second one is 409. A rejected bundle
    is stored with its code (the quarantine audit) and the lease is
    ``rejected``; nothing retries it.
    """
    response.headers["Cache-Control"] = "no-store"
    if len(await request.body()) > RESULT_BODY_MAX_BYTES:
        raise HTTPException(413, "result bundle too large")
    async with session.begin():
        outcome = await lane.ingest_result(
            session,
            lease_id=lease_id,
            bundle=payload.bundle,
            now=lane.cathedral_now(request),
        )
        row = outcome.attestation
        return CathedralResultResponse(
            lease_id=row.lease_id,
            bundle_sha256=row.bundle_sha256,
            platform_verdict=row.platform_verdict,  # type: ignore[arg-type]
            rejection_code=row.rejection_code,
            detail=row.detail,
            lease_status=outcome.lease_status,  # type: ignore[arg-type]
        )


@worker_router.post(
    "/leases/{lease_id}/failure", response_model=CathedralFailureResponse
)
async def report_failure(
    lease_id: LeaseIdPath,
    payload: CathedralFailureRequest,
    request: Request,
    response: Response,
    _worker: WorkerDep,
    session: SessionDep,
) -> CathedralFailureResponse:
    """Record an infrastructure failure: never a miner fault, never retried."""
    response.headers["Cache-Control"] = "no-store"
    async with session.begin():
        row = await lane.record_failure(
            session,
            lease_id=lease_id,
            code=payload.code,
            detail=payload.detail,
            now=lane.cathedral_now(request),
        )
        return CathedralFailureResponse(
            lease_id=row.lease_id,
            lease_status=row.status,  # type: ignore[arg-type]
        )


# ─── Validator ───────────────────────────────────────────────────────────────


async def require_ledger_proof(
    request: Request,
    chain: ChainDep,
    session: SessionDep,
    x_validator_hotkey: Annotated[str | None, Header()] = None,
    x_validator_ledger_nonce: Annotated[UUID | None, Header()] = None,
    x_validator_ledger_requested_at: Annotated[datetime | None, Header()] = None,
    x_validator_ledger_signature: Annotated[str | None, Header()] = None,
) -> str:
    """The scoring-ledger read proof (signed headers, permit, one-time nonce)."""
    await _authorize_ledger_request(
        request,
        chain,
        session,
        x_validator_hotkey=x_validator_hotkey,
        x_validator_ledger_nonce=x_validator_ledger_nonce,
        x_validator_ledger_requested_at=x_validator_ledger_requested_at,
        x_validator_ledger_signature=x_validator_ledger_signature,
    )
    assert x_validator_hotkey is not None
    return x_validator_hotkey


LedgerProofDep = Annotated[str, Depends(require_ledger_proof)]


@validator_router.get("/attestations", response_model=CathedralAttestationFeed)
async def attestation_feed(
    _validator: LedgerProofDep,
    session: SessionDep,
    response: Response,
    after: Annotated[str | None, Query(max_length=20, pattern=r"^[0-9]+$")] = None,
    limit: Annotated[int, Query(ge=1, le=FEED_MAX_LIMIT)] = 20,
) -> CathedralAttestationFeed:
    """Every stored bundle after ``after``, oldest first, with its lease.

    Validators verify each bundle against ``lease`` and ``runner_policy`` as
    Platform recorded them, never against the statement's own copy. The
    cursor is opaque; paging ends on a short page or a null ``next_cursor``.
    """
    response.headers["Cache-Control"] = "no-store"
    rows = (
        await session.execute(
            select(
                CathedralEvalAttestation.id,
                CathedralEvalAttestation.bundle,
                CathedralEvalAttestation.bundle_sha256,
                CathedralEvalAttestation.platform_verdict,
                CathedralEvalLease,
            )
            .join(
                CathedralEvalLease,
                CathedralEvalLease.lease_id == CathedralEvalAttestation.lease_id,
            )
            .where(CathedralEvalAttestation.id > int(after or 0))
            .order_by(CathedralEvalAttestation.id)
            .limit(limit + 1)
        )
    ).all()
    more = len(rows) > limit
    items = [
        CathedralAttestationFeedItem(
            cursor=str(row.id),
            lease=lane.lease_public(row.CathedralEvalLease).to_json(),
            runner_policy=row.CathedralEvalLease.runner_policy,
            bundle=row.bundle,
            bundle_sha256=row.bundle_sha256,
            platform_verdict=row.platform_verdict,
        )
        for row in rows[:limit]
    ]
    return CathedralAttestationFeed(
        items=items, next_cursor=items[-1].cursor if more and items else None
    )


@validator_router.post("/verdicts", response_model=CathedralVerdictsResponse)
async def report_verdicts(
    request: Request,
    verdicts: Annotated[
        list[CathedralVerdictReport], Body(min_length=1, max_length=VERDICTS_MAX_ITEMS)
    ],
    validator_hotkey: LedgerProofDep,
    session: SessionDep,
    response: Response,
) -> CathedralVerdictsResponse:
    """Store a validator's offline verdicts (upsert per bundle and hotkey).

    Advisory: Platform compares them with its ingest verdict. The reporting
    validator's heartbeat protocol is recorded beside each verdict.
    """
    response.headers["Cache-Control"] = "no-store"
    if len(await request.body()) > VERDICTS_MAX_BYTES:
        raise HTTPException(413, "verdict report too large")
    for item in verdicts:
        if (item.verdict == "rejected") != (item.code is not None):
            raise HTTPException(422, "a rejected verdict carries a code; verified none")
    now = lane.cathedral_now(request)
    shas = sorted({item.bundle_sha256 for item in verdicts})
    latest = {item.bundle_sha256: item for item in verdicts}
    async with session.begin():
        protocol = await session.scalar(
            select(ValidatorHeartbeat.protocol_version).where(
                ValidatorHeartbeat.validator_hotkey == validator_hotkey
            )
        )
        known = set(
            (
                await session.scalars(
                    select(CathedralEvalAttestation.bundle_sha256).where(
                        CathedralEvalAttestation.bundle_sha256.in_(shas)
                    )
                )
            ).all()
        )
        rows = [
            {
                "bundle_sha256": sha,
                "validator_hotkey": validator_hotkey,
                "verdict": latest[sha].verdict,
                "code": latest[sha].code,
                "protocol": protocol,
                "reported_at": now,
            }
            for sha in shas
            if sha in known
        ]
        if rows:
            stmt = pg_insert(VerdictRow).values(rows)
            await session.execute(
                stmt.on_conflict_do_update(
                    constraint="cathedral_eval_validator_verdicts_pkey",
                    set_={
                        "verdict": stmt.excluded.verdict,
                        "code": stmt.excluded.code,
                        "protocol": stmt.excluded.protocol,
                        "reported_at": stmt.excluded.reported_at,
                    },
                )
            )
    return CathedralVerdictsResponse(
        accepted=len(rows), unknown_bundles=[sha for sha in shas if sha not in known]
    )


# ─── Public ──────────────────────────────────────────────────────────────────


@public_router.get("/status", response_model=CathedralPublicStatus)
async def public_status(
    request: Request, session: SessionDep, response: Response
) -> CathedralPublicStatus:
    """Mode, verified count, last verified run and shadow agreement.

    Bounded: three aggregate reads plus the shadow pairing, which reads only
    verified shadow attestations' columns. Cached 30 s at the edge.
    """
    response.headers["Cache-Control"] = PUBLIC_CACHE
    mode = await lane.current_mode(session)
    counts = (
        await session.execute(
            select(
                func.count().filter(
                    CathedralEvalAttestation.platform_verdict == "verified"
                ),
                func.count().filter(
                    CathedralEvalAttestation.platform_verdict == "rejected"
                ),
                func.max(CathedralEvalAttestation.created_at).filter(
                    CathedralEvalAttestation.platform_verdict == "verified"
                ),
            )
        )
    ).one()
    values, _ = await lane.load_settings(session)
    diffs = [
        lane.shadow_diff_row(pair, z_limit=values.score_diff_z)
        for pair in await lane.shadow_pairs(session, now=lane.cathedral_now(request))
    ]
    within = sum(1 for row in diffs if row.within)
    return CathedralPublicStatus(
        mode=mode,  # type: ignore[arg-type]
        verified_count=int(counts[0] or 0),
        rejected_count=int(counts[1] or 0),
        last_verified_at=counts[2],
        shadow_agents_compared=len(diffs),
        shadow_agreement_rate=(within / len(diffs) if diffs else None),
    )


@public_router.get("/agents/{agent_id}", response_model=CathedralPublicAgentStatus)
async def public_agent_status(
    agent_id: UUID, session: SessionDep, response: Response
) -> CathedralPublicAgentStatus:
    """One agent's Cathedral attestations: counts and the latest verdict."""
    response.headers["Cache-Control"] = PUBLIC_CACHE
    mode = await lane.current_mode(session)
    counts = (
        await session.execute(
            select(
                func.count().filter(
                    CathedralEvalAttestation.platform_verdict == "verified"
                ),
                func.count().filter(
                    CathedralEvalAttestation.platform_verdict == "rejected"
                ),
            ).where(CathedralEvalAttestation.agent_id == agent_id)
        )
    ).one()
    pending = await session.scalar(
        select(func.count())
        .select_from(CathedralEvalLease)
        .where(
            CathedralEvalLease.agent_id == agent_id,
            CathedralEvalLease.status.in_(lane.ACTIVE_STATUSES),
        )
    )
    latest = (
        await session.execute(
            select(
                CathedralEvalAttestation.bundle_sha256,
                CathedralEvalAttestation.platform_verdict,
                CathedralEvalAttestation.created_at,
            )
            .where(CathedralEvalAttestation.agent_id == agent_id)
            .order_by(CathedralEvalAttestation.id.desc())
            .limit(1)
        )
    ).first()
    latest_at: datetime | None = latest.created_at if latest is not None else None
    return CathedralPublicAgentStatus(
        agent_id=agent_id,
        mode=mode,  # type: ignore[arg-type]
        verified=int(counts[0] or 0),
        rejected=int(counts[1] or 0),
        pending=int(pending or 0),
        latest_bundle_sha256=latest.bundle_sha256 if latest is not None else None,
        latest_verdict=latest.platform_verdict if latest is not None else None,
        latest_at=latest_at,
    )
