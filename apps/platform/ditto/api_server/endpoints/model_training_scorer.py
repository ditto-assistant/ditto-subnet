"""Trusted GPU trainer / scorer endpoints for the ``model_training`` competition.

Authenticates with ``DITTO_MODEL_TRAINING_SCORER_TOKEN`` (constant-time compare;
unset returns 503). Leases queued runs (King/base reference runs first), accepts
verified training+evaluation results, and handles faults with automatic infra
retries and credit refunds.
"""

from __future__ import annotations

import secrets
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response
from sqlalchemy.ext.asyncio import AsyncSession

from ditto.api_models.model_training import (
    ModelTrainingFaultAck,
    ModelTrainingFaultRequest,
    ModelTrainingManifest,
    ModelTrainingReferenceWork,
    ModelTrainingResultRequest,
    ModelTrainingResultResponse,
    ModelTrainingSpotCheckResultRequest,
    ModelTrainingSpotCheckResultResponse,
    ModelTrainingVerificationSpec,
    ModelTrainingWorkItem,
    ModelTrainingWorkSettings,
    ModelTrainingWorkSubmission,
    generate_seed,
)
from ditto.api_server.dependencies import get_session
from ditto.api_server.model_training_competition import (
    ResultRejected,
    current_season,
    lease_next_run,
    load_settings,
    record_fault,
    record_heartbeat,
    record_result,
    record_spot_check,
)

router = APIRouter(prefix="/model-training-scorer", tags=["model_training"])
SessionDep = Annotated[AsyncSession, Depends(get_session)]
_SCORER_ID = r"^[A-Za-z0-9._:-]+$"


async def require_model_training_scorer(
    request: Request, authorization: Annotated[str | None, Header()] = None
) -> None:
    expected = request.app.state.config.model_training_scorer_token
    if expected is None:
        raise HTTPException(
            status_code=503, detail="model_training scorer is not configured"
        )
    prefix = "Bearer "
    if authorization is None or not authorization.startswith(prefix):
        raise HTTPException(status_code=401, detail="missing scorer bearer token")
    if not secrets.compare_digest(authorization[len(prefix) :], expected):
        raise HTTPException(status_code=401, detail="invalid scorer bearer token")


ScorerDep = Annotated[None, Depends(require_model_training_scorer)]


@router.get(
    "/work",
    response_model=ModelTrainingWorkItem,
    responses={204: {"description": "Nothing to train or score."}},
)
async def lease_work(
    _scorer: ScorerDep,
    session: SessionDep,
    scorer_id: Annotated[str, Query(min_length=1, max_length=120, pattern=_SCORER_ID)],
    scorer_version: Annotated[str | None, Query(max_length=64)] = None,
    gpu_sku: Annotated[str | None, Query(max_length=64)] = None,
) -> ModelTrainingWorkItem | Response:
    now = datetime.now(UTC)
    await record_heartbeat(
        session,
        scorer_id=scorer_id,
        scorer_version=scorer_version,
        gpu_sku=gpu_sku,
        poll="work",
        now=now,
    )
    resolved = await load_settings(session)
    lease = await lease_next_run(
        session, resolved=resolved, scorer_id=scorer_id, now=now
    )
    if lease is None:
        await session.commit()
        return Response(status_code=204)

    settings = resolved.settings
    run, season, row = lease.run, lease.season, lease.submission
    base = settings.base(run.base_id)
    if base is None:
        raise RuntimeError(f"leased run {run.run_id} has no allowlisted base")
    assert run.lease_id is not None and run.lease_expires_at is not None

    seeds = [int(s) for s in season.seeds]
    work = ModelTrainingWorkItem(
        run_id=run.run_id,
        lease_id=run.lease_id,
        lease_expires_at=run.lease_expires_at,
        kind=run.kind,  # type: ignore[arg-type]
        work_kind=run.work_kind,  # type: ignore[arg-type]
        season=season.season,
        training_score_version=season.training_score_version,
        seeds=seeds,
        seed_strings=[str(s) for s in seeds],
        generate_seeds=[generate_seed(s) for s in seeds],
        base=base,
        king_submission_id=season.king_submission_id,
        submission=(
            ModelTrainingWorkSubmission(
                submission_id=row.submission_id,
                hotkey=row.hotkey,
                hf_repo=row.hf_repo,
                revision=row.revision,
                manifest=dict(row.manifest),
                manifest_sha256=row.manifest_sha256,
                recipe=dict(row.recipe) if row.recipe is not None else None,
                canonical_recipe_sha256=row.canonical_recipe_sha256,
                canonical_dataset_sha256=row.canonical_dataset_sha256,
                target_role=row.target_role,  # type: ignore[arg-type]
                base_id=row.base_id,
                kind=row.kind,  # type: ignore[arg-type]
                verification_lane=row.verification_lane,  # type: ignore[arg-type]
                # Only eval_only results confirm this digest; a legacy queued
                # manifest without adapter files must still lease other work.
                weights_sha256=(
                    ModelTrainingManifest.model_validate(row.manifest).weights_sha256()
                    if run.work_kind == "eval_only"
                    else None
                ),
            )
            if row is not None
            else None
        ),
        verification=(
            ModelTrainingVerificationSpec.model_validate(run.verification)
            if run.verification is not None
            else None
        ),
        settings=ModelTrainingWorkSettings(
            bench_version=season.bench_version,
            max_lora_rank=settings.max_lora_rank,
            max_total_steps=settings.max_total_steps,
            max_seq_len=settings.max_seq_len,
            crown_margin=settings.crown_margin,
            min_crown_z=settings.min_crown_z,
            min_kl_tok=settings.min_kl_tok,
            max_kl_tok=settings.max_kl_tok,
            max_recitation_share=settings.max_recitation_share,
            repro_score_tolerance=settings.repro_score_tolerance,
            repro_max_kl_tok=settings.repro_max_kl_tok,
            pol_min_cosine=settings.pol_min_cosine,
            pol_max_rel_l2=settings.pol_max_rel_l2,
            pol_max_loss_delta=settings.pol_max_loss_delta,
        ),
    )
    await session.commit()
    return work


@router.post("/results", response_model=ModelTrainingResultResponse)
async def post_results(
    payload: ModelTrainingResultRequest,
    _scorer: ScorerDep,
    session: SessionDep,
) -> ModelTrainingResultResponse:
    now = datetime.now(UTC)
    await record_heartbeat(
        session,
        scorer_id=payload.scorer_id,
        scorer_version=payload.scorer_version,
        gpu_sku=payload.gpu_sku,
        poll="results",
        now=now,
    )
    resolved = await load_settings(session)
    try:
        outcome = await record_result(
            session, payload=payload, resolved=resolved, now=now
        )
    except ResultRejected as exc:
        await session.rollback()
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc

    await session.commit()
    run = outcome.run
    return ModelTrainingResultResponse(
        run_id=run.run_id,
        status=run.status,  # type: ignore[arg-type]
        score=float(run.score if run.score is not None else payload.score),
        eligible=outcome.eligible,
        season=run.season,
        work_kind=run.work_kind,  # type: ignore[arg-type]
        verification_status=outcome.verification_status,  # type: ignore[arg-type]
        submission_status=outcome.submission_status,  # type: ignore[arg-type]
        next_work_kind=outcome.next_work_kind,  # type: ignore[arg-type]
    )


@router.post("/spot-check-results", response_model=ModelTrainingSpotCheckResultResponse)
async def post_spot_check_results(
    payload: ModelTrainingSpotCheckResultRequest,
    _scorer: ScorerDep,
    session: SessionDep,
) -> ModelTrainingSpotCheckResultResponse:
    """Report Proof-of-Learning segment replays for a ``verify_spot_check`` run."""
    now = datetime.now(UTC)
    await record_heartbeat(
        session,
        scorer_id=payload.scorer_id,
        scorer_version=payload.scorer_version,
        gpu_sku=payload.gpu_sku,
        poll="spot_check",
        now=now,
    )
    resolved = await load_settings(session)
    try:
        outcome = await record_spot_check(
            session, payload=payload, resolved=resolved, now=now
        )
    except ResultRejected as exc:
        await session.rollback()
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    await session.commit()
    return ModelTrainingSpotCheckResultResponse(
        run_id=outcome.run.run_id,
        status=outcome.run.status,  # type: ignore[arg-type]
        passed=outcome.passed,
        verification_status=outcome.verification_status,  # type: ignore[arg-type]
        submission_status=outcome.submission_status,  # type: ignore[arg-type]
        next_work_kind=outcome.next_work_kind,  # type: ignore[arg-type]
    )


@router.post("/fault", response_model=ModelTrainingFaultAck)
async def post_fault(
    payload: ModelTrainingFaultRequest,
    _scorer: ScorerDep,
    session: SessionDep,
) -> ModelTrainingFaultAck:
    now = datetime.now(UTC)
    await record_heartbeat(
        session,
        scorer_id=payload.scorer_id,
        scorer_version=payload.scorer_version,
        gpu_sku=payload.gpu_sku,
        poll="fault",
        now=now,
    )
    resolved = await load_settings(session)
    try:
        run, sub_status, requeued, refund_queued = await record_fault(
            session, payload=payload, resolved=resolved, now=now
        )
    except ResultRejected as exc:
        await session.rollback()
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc

    await session.commit()
    return ModelTrainingFaultAck(
        run_id=run.run_id,
        status=run.status,  # type: ignore[arg-type]
        submission_status=sub_status,  # type: ignore[arg-type]
        requeued=requeued,
        credit_refund_queued=refund_queued,
    )


@router.get("/reference-work", response_model=ModelTrainingReferenceWork)
async def reference_work(
    _scorer: ScorerDep,
    session: SessionDep,
) -> ModelTrainingReferenceWork:
    resolved = await load_settings(session)
    season = await current_season(session)
    if season is None or resolved.settings.mode == "off":
        return ModelTrainingReferenceWork()
    king_scores = {k: float(v) for k, v in (season.king_scores or {}).items()}
    pending = [
        b.base_id
        for b in resolved.settings.base_allowlist
        if b.base_id not in king_scores
    ]
    return ModelTrainingReferenceWork(
        season=season.season,
        king_submission_id=season.king_submission_id,
        king_scores=king_scores,
        pending_bases=pending,
    )
