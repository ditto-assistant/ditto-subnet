"""Audited operator control and Backroom inspection for ``model_training``.

Whole-object CAS policy revisions, submission/run/credit inspection (never
exposing ``lease_id``), scorer & loop health, forced season rotation (with
optional leader crowning), rescore, and rejection — every write logged to
``model_training_operator_actions`` in the same transaction.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING, Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from ditto.api_models.model_training import (
    REJECT_SUBMISSION_CONFIRMATION,
    RESCORE_SUBMISSION_CONFIRMATION,
    ROTATE_SEASON_CONFIRMATION,
    AdminModelTrainingRunDetail,
    AdminModelTrainingRunView,
    AdminModelTrainingScorerStatus,
    AdminModelTrainingSettingsRequest,
    AdminModelTrainingSettingsResponse,
    AdminModelTrainingSubmissionActionRequest,
    AdminModelTrainingSubmissionDetail,
    AdminModelTrainingSubmissionListResponse,
    AdminRotateTrainingSeasonRequest,
    EffectiveModelTrainingSettings,
    ModelTrainingOperatorActionView,
    ModelTrainingPenaltyView,
    ModelTrainingScorerHeartbeatView,
    ModelTrainingSeasonView,
    ModelTrainingSettingsRevisionView,
    SubmissionStatus,
    is_crown_eligible,
)
from ditto.api_server.dependencies import get_chain_client, get_session
from ditto.api_server.endpoints.admin_quarantine import require_admin
from ditto.api_server.model_training_competition import (
    ACTIVE_STATUSES,
    DEFAULT_SETTINGS,
    SCORER_LIVE_WINDOW,
    credit_charge_view,
    current_season,
    enqueue_initial_run,
    latest_runs,
    latest_settings_revision,
    list_settings_revisions,
    load_settings,
    lock_hotkey,
    lock_season,
    reject_submission,
    rotate_in_session,
    season_view,
    settings_checksum,
    settings_from_row,
    submission_summary,
)
from ditto.chain.errors import ChainError
from ditto.db.models import (
    ModelTrainingCreditCharge,
    ModelTrainingOperatorAction,
    ModelTrainingPenalty,
    ModelTrainingRun,
    ModelTrainingScorerHeartbeat,
    ModelTrainingSeason,
    ModelTrainingSubmission,
)
from ditto.db.models import ModelTrainingSettingsRevision as RevisionRow

if TYPE_CHECKING:
    from ditto.chain.client import ChainClient

router = APIRouter(prefix="/admin/model-training", tags=["admin"])
SessionDep = Annotated[AsyncSession, Depends(get_session)]
AdminDep = Annotated[None, Depends(require_admin)]
ChainDep = Annotated["ChainClient", Depends(get_chain_client)]
MIN_REASON_LENGTH = 8
MAX_ACTOR_LENGTH = 120


def _aware(dt: datetime) -> datetime:
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt


def _revision(row: RevisionRow) -> ModelTrainingSettingsRevisionView:
    settings, valid = settings_from_row(row)
    return ModelTrainingSettingsRevisionView(
        revision=row.revision,
        parent_revision=row.parent_revision,
        scope=row.scope,
        settings=settings,
        settings_valid=valid,
        reason=row.reason,
        actor=row.actor,
        created_at=_aware(row.created_at),
        checksum=row.checksum,
    )


def _reason_and_actor(reason: str, actor: str) -> tuple[str, str]:
    reason, actor = reason.strip(), actor.strip()
    if len(reason) < MIN_REASON_LENGTH:
        raise HTTPException(
            status_code=422,
            detail=(
                f"reason must be at least {MIN_REASON_LENGTH} characters after trimming"
            ),
        )
    if not 1 <= len(actor) <= MAX_ACTOR_LENGTH:
        raise HTTPException(
            status_code=422,
            detail=f"actor must be 1-{MAX_ACTOR_LENGTH} characters after trimming",
        )
    return reason, actor


def _run_view(
    run: ModelTrainingRun,
    *,
    king_score: float | None,
    settings,
) -> AdminModelTrainingRunView:
    eligible = (
        run.status == "scored"
        and run.score is not None
        and is_crown_eligible(
            score=float(run.score),
            king_score=king_score,
            paired_z=run.paired_z,
            kl_tok=run.kl_tok,
            recitation_share=run.recitation_share,
            crown_margin=settings.crown_margin,
            min_crown_z=settings.min_crown_z,
            min_kl_tok=settings.min_kl_tok,
            max_kl_tok=settings.max_kl_tok,
            max_recitation_share=settings.max_recitation_share,
        )
    )
    return AdminModelTrainingRunView(
        run_id=run.run_id,
        kind=run.kind,  # type: ignore[arg-type]
        work_kind=run.work_kind,  # type: ignore[arg-type]
        verification=dict(run.verification) if run.verification is not None else None,
        submission_id=run.submission_id,
        base_id=run.base_id,
        season=run.season,
        training_score_version=run.training_score_version,
        status=run.status,  # type: ignore[arg-type]
        score=run.score,
        public_score=run.public_score,
        holdout_score=run.holdout_score,
        paired_z=run.paired_z,
        kl_tok=run.kl_tok,
        recitation_share=run.recitation_share,
        merged_weights_sha256=run.merged_weights_sha256,
        eligible=eligible,
        components=dict(run.components) if run.components is not None else None,
        per_seed=list(run.per_seed) if run.per_seed is not None else None,
        scorer_id=run.scorer_id,
        scorer_version=run.scorer_version,
        gpu_sku=run.gpu_sku,
        attempts=run.attempts,
        lease_expires_at=(
            _aware(run.lease_expires_at) if run.lease_expires_at is not None else None
        ),
        created_at=_aware(run.created_at),
        started_at=_aware(run.started_at) if run.started_at is not None else None,
        finished_at=_aware(run.finished_at) if run.finished_at is not None else None,
        fault=run.fault,
    )


async def _submission_detail(
    session: AsyncSession, submission: ModelTrainingSubmission
) -> AdminModelTrainingSubmissionDetail:
    resolved = await load_settings(session)
    runs = (
        await session.scalars(
            select(ModelTrainingRun)
            .where(ModelTrainingRun.submission_id == submission.submission_id)
            .order_by(ModelTrainingRun.created_at.desc())
        )
    ).all()
    season_ids = {r.season for r in runs}
    seasons_by_num: dict[int, ModelTrainingSeason] = {}
    if season_ids:
        season_rows = (
            await session.scalars(
                select(ModelTrainingSeason).where(
                    ModelTrainingSeason.season.in_(season_ids)
                )
            )
        ).all()
        seasons_by_num = {s.season: s for s in season_rows}

    charges = (
        await session.scalars(
            select(ModelTrainingCreditCharge)
            .where(ModelTrainingCreditCharge.submission_id == submission.submission_id)
            .order_by(ModelTrainingCreditCharge.created_at.desc())
        )
    ).all()
    actions = (
        await session.scalars(
            select(ModelTrainingOperatorAction)
            .where(ModelTrainingOperatorAction.subject == str(submission.submission_id))
            .order_by(ModelTrainingOperatorAction.created_at.desc())
        )
    ).all()
    owner_filter = ModelTrainingPenalty.hotkey == submission.hotkey
    if submission.coldkey:
        owner_filter = owner_filter | (
            ModelTrainingPenalty.coldkey == submission.coldkey
        )
    penalties = (
        await session.scalars(
            select(ModelTrainingPenalty)
            .where(owner_filter)
            .order_by(ModelTrainingPenalty.created_at.desc())
            .limit(20)
        )
    ).all()

    latest_run = runs[0] if runs else None
    latest_king = (
        float(seasons_by_num[latest_run.season].king_scores[submission.base_id])
        if latest_run is not None
        and latest_run.season in seasons_by_num
        and submission.base_id in (seasons_by_num[latest_run.season].king_scores or {})
        else None
    )
    return AdminModelTrainingSubmissionDetail(
        submission=submission_summary(
            submission,
            run=latest_run,
            king_score=latest_king,
            settings=resolved.settings,
        ),
        hf_repo=submission.hf_repo,
        revision=submission.revision,
        ditto_user_id=submission.ditto_user_id,
        ditto_link_source=submission.ditto_link_source,
        manifest=dict(submission.manifest),
        manifest_sha256=submission.manifest_sha256,
        recipe=dict(submission.recipe) if submission.recipe is not None else None,
        screening_detail=(
            dict(submission.screening_detail)
            if submission.screening_detail is not None
            else None
        ),
        screening_attempts=submission.screening_attempts,
        screening_lease_until=(
            _aware(submission.screening_lease_until)
            if submission.screening_lease_until is not None
            else None
        ),
        coldkey=submission.coldkey,
        attestation_run_id=submission.attestation_run_id,
        penalties=[
            ModelTrainingPenaltyView(
                id=p.id,
                hotkey=p.hotkey,
                coldkey=p.coldkey,
                submission_id=p.submission_id,
                reason=p.reason,
                until=_aware(p.until),
                created_at=_aware(p.created_at),
            )
            for p in penalties
        ],
        credit_charges=[credit_charge_view(c) for c in charges],
        runs=[
            _run_view(
                r,
                king_score=(
                    float(seasons_by_num[r.season].king_scores[r.base_id])
                    if r.season in seasons_by_num
                    and r.base_id in (seasons_by_num[r.season].king_scores or {})
                    else None
                ),
                settings=resolved.settings,
            )
            for r in runs
        ],
        operator_actions=[
            ModelTrainingOperatorActionView(
                id=a.id,
                action=a.action,  # type: ignore[arg-type]
                subject=a.subject,
                actor=a.actor,
                reason=a.reason,
                detail=dict(a.detail or {}),
                created_at=_aware(a.created_at),
            )
            for a in actions
        ],
    )


@router.get("/settings", response_model=AdminModelTrainingSettingsResponse)
async def get_settings(
    _admin: AdminDep,
    session: SessionDep,
    history_limit: Annotated[int, Query(ge=0, le=100)] = 20,
) -> AdminModelTrainingSettingsResponse:
    latest = await latest_settings_revision(session)
    history = (
        await list_settings_revisions(session, limit=history_limit)
        if history_limit > 0
        else []
    )
    resolved = await load_settings(session)
    return AdminModelTrainingSettingsResponse(
        current=[_revision(latest)] if latest is not None else [],
        history=[_revision(r) for r in history],
        default=DEFAULT_SETTINGS,
        effective=EffectiveModelTrainingSettings(
            revision=resolved.revision,
            settings=resolved.settings,
            checksum=resolved.checksum,
            source="revision" if latest is not None else "default",
            settings_valid=resolved.valid,
        ),
    )


@router.post(
    "/settings", response_model=ModelTrainingSettingsRevisionView, status_code=201
)
async def write_settings(
    payload: AdminModelTrainingSettingsRequest,
    request: Request,
    _admin: AdminDep,
    session: SessionDep,
) -> ModelTrainingSettingsRevisionView:
    reason, actor = _reason_and_actor(payload.reason, payload.actor)
    if payload.settings.admission_fee_mode == "ditto_credits":
        credits_cfg = getattr(request.app.state.config, "model_training_credits", None)
        credit_executor = getattr(
            request.app.state, "model_training_credit_executor", None
        )
        has_live_executor = bool(
            credit_executor is not None and getattr(credit_executor, "live", False)
        )
        if not has_live_executor and (
            credits_cfg is None or not credits_cfg.configured
        ):
            raise HTTPException(
                status_code=422,
                detail=(
                    "admission_fee_mode='ditto_credits' cannot be enabled until "
                    "DITTO_MODEL_TRAINING_CREDITS_ENABLED and billing URL/token "
                    "are configured"
                ),
            )

    latest = await latest_settings_revision(session)
    current_rev = latest.revision if latest is not None else 0
    if payload.expected_revision != current_rev:
        raise HTTPException(
            status_code=409,
            detail=(
                f"stale expected_revision {payload.expected_revision}; "
                f"current is {current_rev}"
            ),
        )

    row = RevisionRow(
        parent_revision=current_rev,
        scope="*",
        settings=payload.settings.model_dump(mode="json"),
        checksum=settings_checksum(payload.settings),
        reason=reason,
        actor=actor,
        created_at=datetime.now(UTC),
    )
    session.add(row)
    try:
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        raise HTTPException(
            status_code=409, detail="concurrent settings write detected"
        ) from exc
    await session.refresh(row)
    return _revision(row)


@router.get("/submissions", response_model=AdminModelTrainingSubmissionListResponse)
async def list_admin_submissions(
    _admin: AdminDep,
    session: SessionDep,
    hotkey: str | None = None,
    status: SubmissionStatus | None = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> AdminModelTrainingSubmissionListResponse:
    resolved = await load_settings(session)
    counts_rows = (
        await session.execute(
            select(
                ModelTrainingSubmission.status,
                func.count(ModelTrainingSubmission.submission_id),
            ).group_by(ModelTrainingSubmission.status)
        )
    ).all()
    counts_by_status = {str(st): int(cnt) for st, cnt in counts_rows}

    q = select(ModelTrainingSubmission)
    cnt_q = select(func.count(ModelTrainingSubmission.submission_id))
    if hotkey is not None:
        q = q.where(ModelTrainingSubmission.hotkey == hotkey)
        cnt_q = cnt_q.where(ModelTrainingSubmission.hotkey == hotkey)
    if status is not None:
        q = q.where(ModelTrainingSubmission.status == status)
        cnt_q = cnt_q.where(ModelTrainingSubmission.status == status)
    total = int(await session.scalar(cnt_q) or 0)
    rows = (
        await session.scalars(
            q.order_by(ModelTrainingSubmission.created_at.desc())
            .limit(limit)
            .offset(offset)
        )
    ).all()
    runs = await latest_runs(session, [r.submission_id for r in rows])
    season = await current_season(session)
    king_scores = (season.king_scores or {}) if season is not None else {}
    return AdminModelTrainingSubmissionListResponse(
        submissions=[
            submission_summary(
                r,
                run=runs.get(r.submission_id),
                king_score=(
                    float(king_scores[r.base_id]) if r.base_id in king_scores else None
                ),
                settings=resolved.settings,
            )
            for r in rows
        ],
        counts_by_status=counts_by_status,
        total=total,
    )


@router.get(
    "/submissions/{submission_id}",
    response_model=AdminModelTrainingSubmissionDetail,
)
async def get_admin_submission(
    submission_id: UUID,
    _admin: AdminDep,
    session: SessionDep,
) -> AdminModelTrainingSubmissionDetail:
    sub = await session.get(ModelTrainingSubmission, submission_id)
    if sub is None:
        raise HTTPException(status_code=404, detail="submission not found")
    return await _submission_detail(session, sub)


@router.get("/runs/{run_id}", response_model=AdminModelTrainingRunDetail)
async def get_admin_run(
    run_id: UUID,
    _admin: AdminDep,
    session: SessionDep,
) -> AdminModelTrainingRunDetail:
    run = await session.get(ModelTrainingRun, run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="run not found")
    resolved = await load_settings(session)
    season = await session.get(ModelTrainingSeason, run.season)
    king_score = (
        float(season.king_scores[run.base_id])
        if season is not None and run.base_id in (season.king_scores or {})
        else None
    )
    return AdminModelTrainingRunDetail(
        run=_run_view(run, king_score=king_score, settings=resolved.settings),
        season=season_view(season) if season is not None else None,
        king_score=king_score,
    )


@router.post(
    "/submissions/{submission_id}/rescore",
    response_model=AdminModelTrainingSubmissionDetail,
)
async def rescore_submission(
    submission_id: UUID,
    payload: AdminModelTrainingSubmissionActionRequest,
    _admin: AdminDep,
    session: SessionDep,
) -> AdminModelTrainingSubmissionDetail:
    reason, actor = _reason_and_actor(payload.reason, payload.actor)
    if payload.confirmation != RESCORE_SUBMISSION_CONFIRMATION:
        raise HTTPException(
            status_code=409,
            detail=f"confirmation must be exactly {RESCORE_SUBMISSION_CONFIRMATION!r}",
        )
    resolved = await load_settings(session)
    if resolved.settings.mode == "off":
        raise HTTPException(status_code=409, detail="model_training lane is off")
    await lock_season(session)
    season = await current_season(session)
    if season is None:
        raise HTTPException(status_code=409, detail="no open model_training season")

    sub = await session.scalar(
        select(ModelTrainingSubmission)
        .where(ModelTrainingSubmission.submission_id == submission_id)
        .with_for_update()
    )
    if sub is None:
        raise HTTPException(status_code=404, detail="submission not found")
    await lock_hotkey(session, sub.hotkey)
    if sub.status != payload.expected_status:
        raise HTTPException(
            status_code=409,
            detail=(
                f"stale expected_status {payload.expected_status!r}; "
                f"current is {sub.status!r}"
            ),
        )
    if sub.status not in ACTIVE_STATUSES:
        raise HTTPException(
            status_code=409,
            detail=f"cannot rescore submission in status {sub.status!r}",
        )
    now = datetime.now(UTC)
    await enqueue_initial_run(
        session,
        submission=sub,
        season=season,
        settings=resolved.settings,
        now=now,
    )
    session.add(
        ModelTrainingOperatorAction(
            action="rescore",
            subject=str(submission_id),
            actor=actor,
            reason=reason,
            detail={
                "season": season.season,
                "expected_status": payload.expected_status,
            },
            created_at=now,
        )
    )
    await session.commit()
    return await _submission_detail(session, sub)


@router.post(
    "/submissions/{submission_id}/reject",
    response_model=AdminModelTrainingSubmissionDetail,
)
async def admin_reject_submission(
    submission_id: UUID,
    payload: AdminModelTrainingSubmissionActionRequest,
    _admin: AdminDep,
    session: SessionDep,
) -> AdminModelTrainingSubmissionDetail:
    reason, actor = _reason_and_actor(payload.reason, payload.actor)
    if payload.confirmation != REJECT_SUBMISSION_CONFIRMATION:
        raise HTTPException(
            status_code=409,
            detail=f"confirmation must be exactly {REJECT_SUBMISSION_CONFIRMATION!r}",
        )
    sub = await session.scalar(
        select(ModelTrainingSubmission)
        .where(ModelTrainingSubmission.submission_id == submission_id)
        .with_for_update()
    )
    if sub is None:
        raise HTTPException(status_code=404, detail="submission not found")
    await lock_hotkey(session, sub.hotkey)
    if sub.status != payload.expected_status:
        raise HTTPException(
            status_code=409,
            detail=(
                f"stale expected_status {payload.expected_status!r}; "
                f"current is {sub.status!r}"
            ),
        )
    if sub.release_status == "released":
        raise HTTPException(
            status_code=409,
            detail=(
                "cannot reject a submission whose crowned release has already "
                "been publicly published"
            ),
        )
    now = datetime.now(UTC)
    await reject_submission(
        session, submission=sub, reason=f"operator_rejected: {reason}", now=now
    )
    session.add(
        ModelTrainingOperatorAction(
            action="reject",
            subject=str(submission_id),
            actor=actor,
            reason=reason,
            detail={"previous_status": payload.expected_status},
            created_at=now,
        )
    )
    await session.commit()
    return await _submission_detail(session, sub)


@router.get("/scorer", response_model=AdminModelTrainingScorerStatus)
async def get_scorer_status(
    request: Request,
    _admin: AdminDep,
    session: SessionDep,
) -> AdminModelTrainingScorerStatus:
    now = datetime.now(UTC)
    resolved = await load_settings(session)
    season = await current_season(session)
    hbs = (
        await session.scalars(
            select(ModelTrainingScorerHeartbeat).order_by(
                ModelTrainingScorerHeartbeat.last_seen_at.desc()
            )
        )
    ).all()
    queued = int(
        await session.scalar(
            select(func.count(ModelTrainingRun.run_id)).where(
                ModelTrainingRun.status == "queued"
            )
        )
        or 0
    )
    leased = int(
        await session.scalar(
            select(func.count(ModelTrainingRun.run_id)).where(
                ModelTrainingRun.status == "leased"
            )
        )
        or 0
    )
    screening = int(
        await session.scalar(
            select(func.count(ModelTrainingSubmission.submission_id)).where(
                ModelTrainingSubmission.status == "screening"
            )
        )
        or 0
    )
    pending_refunds = int(
        await session.scalar(
            select(func.count(ModelTrainingCreditCharge.charge_id)).where(
                ModelTrainingCreditCharge.status == "refund_pending"
            )
        )
        or 0
    )
    work_kind_rows = (
        await session.execute(
            select(ModelTrainingRun.work_kind, func.count(ModelTrainingRun.run_id))
            .where(ModelTrainingRun.status.in_(("queued", "leased")))
            .group_by(ModelTrainingRun.work_kind)
        )
    ).all()
    pending_verifications = int(
        await session.scalar(
            select(func.count(ModelTrainingSubmission.submission_id)).where(
                ModelTrainingSubmission.verification_status == "pending",
                ModelTrainingSubmission.status.in_(ACTIVE_STATUSES),
            )
        )
        or 0
    )
    active_penalties = int(
        await session.scalar(
            select(func.count(ModelTrainingPenalty.id)).where(
                ModelTrainingPenalty.until > now
            )
        )
        or 0
    )
    loop = getattr(request.app.state, "model_training_loop", None)
    return AdminModelTrainingScorerStatus(
        runs_by_work_kind={str(k): int(n) for k, n in work_kind_rows},
        pending_verifications=pending_verifications,
        active_penalties=active_penalties,
        mode=resolved.settings.mode,
        season=season_view(season) if season is not None else None,
        heartbeats=[
            ModelTrainingScorerHeartbeatView(
                scorer_id=h.scorer_id,
                scorer_version=h.scorer_version,
                gpu_sku=h.gpu_sku,
                last_poll=h.last_poll,
                first_seen_at=_aware(h.first_seen_at),
                last_seen_at=_aware(h.last_seen_at),
                live=(now - _aware(h.last_seen_at)) <= SCORER_LIVE_WINDOW,
            )
            for h in hbs
        ],
        queued_runs=queued,
        leased_runs=leased,
        screening_submissions=screening,
        pending_credit_refunds=pending_refunds,
        loop_running=bool(loop.running) if loop is not None else False,
        loop_last_error=loop.last_error if loop is not None else None,
    )


@router.post("/seasons/rotate", response_model=ModelTrainingSeasonView, status_code=201)
async def rotate_season(
    payload: AdminRotateTrainingSeasonRequest,
    _admin: AdminDep,
    session: SessionDep,
    chain: ChainDep,
) -> ModelTrainingSeasonView:
    reason, actor = _reason_and_actor(payload.reason, payload.actor)
    if payload.confirmation != ROTATE_SEASON_CONFIRMATION:
        raise HTTPException(
            status_code=409,
            detail=f"confirmation must be exactly {ROTATE_SEASON_CONFIRMATION!r}",
        )
    resolved = await load_settings(session)
    if resolved.settings.mode == "off":
        raise HTTPException(
            status_code=409,
            detail="cannot rotate season while model_training mode is off",
        )
    # Rollback before chain read.
    if session.in_transaction():
        await session.rollback()
    try:
        head = await chain.get_finalized_block()
    except ChainError as exc:
        raise HTTPException(
            status_code=503, detail=f"finalized block read failed: {exc}"
        ) from exc

    now = datetime.now(UTC)
    new_season = await rotate_in_session(
        session,
        resolved=resolved,
        head=head,
        now=now,
        promote_leader_to_king=payload.promote_leader_to_king,
    )
    session.add(
        ModelTrainingOperatorAction(
            action="rotate_season",
            subject=f"season:{new_season.season}",
            actor=actor,
            reason=reason,
            detail={
                "open_block": head.number,
                "king_submission_id": (
                    str(new_season.king_submission_id)
                    if new_season.king_submission_id is not None
                    else None
                ),
            },
            created_at=now,
        )
    )
    await session.commit()
    return season_view(new_season)
