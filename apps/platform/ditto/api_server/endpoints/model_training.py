"""Public & miner endpoints for the ``model_training`` competition.

``POST /model-training/submissions`` admits one signed Data + Declarative Recipe
submission. Checks run cheap-before-expensive with zero writes until all pass:
1. Lane open (``mode != "off"``)
2. Fresh sr25519 signature over ``ditto-model-training-v1`` payload (±300s skew)
3. Hotkey not banned
4. Linked Ditto account check (``ColdkeyDittoLink`` / ``MinerDittoLink`` with
   fail-closed coldkey-swap guard) when ``require_ditto_account_link`` is True
5. Ditto Credits fee path availability when ``admission_fee_mode == "ditto_credits"``
6. Static manifest parse + allowlisted base/role/size checks
7. Per-hotkey cooldown check
8. Rollback DB transaction before chain RPCs: registration + ``dmt1:<manifest_sha256>``
   on-chain commitment check (extracting ``commitment_block`` priority)
9. Reproducibility-fraud cooldown on the hotkey or its owner coldkey
10. Per-hotkey advisory lock + re-check cooldown & standing duplicate manifest
11. Persist ``screening`` row (and optional pending Ditto Credits charge)

A Lane 2 attestation receipt is checked for signature, issuer, hotkey and
expiry before any chain RPC; the full bundle binding is checked at screening.

Losing / non-crowned submissions never expose ``hf_repo`` or ``recipe`` on
public reads; crowned winners appear on ``GET /model-training/releases`` once
their embargo expires.
"""

from __future__ import annotations

import logging
import time
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Annotated

import bittensor
from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ditto.api_models.model_training import (
    CrownedReleaseListResponse,
    ModelTrainingBoardResponse,
    ModelTrainingSeasonListResponse,
    ModelTrainingSubmissionListResponse,
    ModelTrainingSubmissionRequest,
    ModelTrainingSubmissionResponse,
    ModelTrainingUploadTerms,
    commitment_value,
    signature_payload,
)
from ditto.api_server.dependencies import get_chain_client, get_session
from ditto.api_server.model_training_competition import (
    CreditChargeOutcome,
    active_penalty,
    build_board,
    cooldown_until,
    credit_charge_view,
    current_season,
    insert_submission,
    latest_runs,
    latest_submitted_at,
    list_crowned_releases,
    list_seasons,
    load_settings,
    lock_hotkey,
    record_credit_charge_pending,
    reject_submission,
    same_manifest,
    season_view,
    submission_summary,
)
from ditto.api_server.upload_feedback import hotkey_not_registered_message
from ditto.chain.errors import ChainError
from ditto.db.models import ModelTrainingSubmission
from ditto.db.queries.bans import is_hotkey_banned
from ditto.db.queries.miner_ditto_links import resolve_ditto_account_for_hotkey
from ditto.model_training_artifacts import ArtifactRejected, parse_manifest
from ditto.model_training_verification import (
    ISSUED_AT_SKEW_SECONDS,
    AttestationRejected,
    verify_receipt_signature,
)

if TYPE_CHECKING:
    from ditto.chain.client import ChainClient

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/model-training", tags=["model_training"])

SIGNATURE_MAX_SKEW_SECONDS = 300
_SS58 = r"^[1-9A-HJ-NP-Za-km-z]{47,48}$"
_PUBLIC_READ_CACHE = "public, max-age=30, stale-while-revalidate=120"
CLOSED_DETAIL = "the model_training competition is not accepting submissions"
UNLINKED_DITTO_DETAIL = (
    "a linked Ditto account (ColdkeyDittoLink or MinerDittoLink) is required to "
    "submit to model_training; link your account at https://dittobench.ai/#/reviews"
)
CREDITS_UNAVAILABLE_DETAIL = (
    "model_training Ditto Credits admission billing is enabled in settings but "
    "this Platform has no configured credit-charge endpoint yet"
)

SessionDep = Annotated[AsyncSession, Depends(get_session)]
ChainDep = Annotated["ChainClient", Depends(get_chain_client)]


def verify_signature(payload: ModelTrainingSubmissionRequest, *, now: float) -> bool:
    if abs(now - payload.ts) > SIGNATURE_MAX_SKEW_SECONDS:
        return False
    message = signature_payload(
        hotkey=payload.hotkey,
        hf_repo=payload.hf_repo,
        revision=payload.revision,
        manifest_sha256=payload.manifest_sha256,
        ts=payload.ts,
        nonce=payload.nonce,
    )
    try:
        keypair = bittensor.Keypair(ss58_address=payload.hotkey)
        return bool(
            keypair.verify(message, bytes.fromhex(payload.signature.removeprefix("0x")))
        )
    except (ValueError, TypeError):
        return False


@router.get("/upload-terms", response_model=ModelTrainingUploadTerms)
async def upload_terms(
    session: SessionDep,
    response: Response,
) -> ModelTrainingUploadTerms:
    response.headers["Cache-Control"] = _PUBLIC_READ_CACHE
    resolved = await load_settings(session)
    s = resolved.settings
    season = await current_season(session)
    return ModelTrainingUploadTerms(
        mode=s.mode,
        accepting_submissions=s.mode != "off",
        bases=list(s.base_allowlist),
        max_lora_rank=s.max_lora_rank,
        max_total_steps=s.max_total_steps,
        max_stages=s.max_stages,
        max_seq_len=s.max_seq_len,
        max_dataset_bytes=s.max_dataset_bytes,
        max_examples=s.max_examples,
        max_total_bytes=s.max_total_bytes,
        max_dataset_overlap=s.max_dataset_overlap,
        upload_cooldown_seconds=s.upload_cooldown_seconds,
        require_ditto_account_link=s.require_ditto_account_link,
        admission_fee_mode=s.admission_fee_mode,
        admission_fee_microusd=s.admission_fee_microusd,
        crown_margin=s.crown_margin,
        min_crown_z=s.min_crown_z,
        min_kl_tok=s.min_kl_tok,
        max_kl_tok=s.max_kl_tok,
        max_recitation_share=s.max_recitation_share,
        embargo_hours=s.embargo_hours,
        optimistic_eval_enabled=s.optimistic_eval_enabled,
        verification_mode=s.verification_mode,
        audit_sample_rate=s.audit_sample_rate,
        pol_max_segment_steps=s.pol_max_segment_steps,
        fraud_cooldown_seconds=s.fraud_cooldown_seconds,
        attested_sandbox_enabled=s.attested_sandbox_enabled,
        attestation_public_keys=list(s.attestation_public_keys),
        attestation_image_allowlist=list(s.attestation_image_allowlist),
        season=season.season if season is not None else None,
        king_submission_id=season.king_submission_id if season is not None else None,
    )


@router.post(
    "/submissions", response_model=ModelTrainingSubmissionResponse, status_code=201
)
async def submit_training_bundle(
    payload: ModelTrainingSubmissionRequest,
    request: Request,
    session: SessionDep,
    chain: ChainDep,
) -> ModelTrainingSubmissionResponse:
    now_ts = time.time()
    now = datetime.fromtimestamp(now_ts, tz=UTC)

    resolved = await load_settings(session)
    settings = resolved.settings
    if settings.mode == "off":
        raise HTTPException(status_code=503, detail=CLOSED_DETAIL)

    if not verify_signature(payload, now=now_ts):
        raise HTTPException(
            status_code=401, detail="invalid or stale submission signature"
        )

    if await is_hotkey_banned(session, hotkey=payload.hotkey):
        raise HTTPException(status_code=403, detail="hotkey is banned from submissions")

    # Resolve linked Ditto account (ColdkeyDittoLink or MinerDittoLink with swap guard).
    fee_required = (
        settings.admission_fee_mode == "ditto_credits"
        and settings.admission_fee_microusd > 0
    )
    linked_account = await resolve_ditto_account_for_hotkey(session, payload.hotkey)
    if (settings.require_ditto_account_link or fee_required) and linked_account is None:
        raise HTTPException(status_code=403, detail=UNLINKED_DITTO_DETAIL)

    # Fail closed if Ditto Credits billing is required without a live executor.
    credit_executor = getattr(request.app.state, "model_training_credit_executor", None)
    if fee_required and (
        credit_executor is None or not getattr(credit_executor, "live", False)
    ):
        raise HTTPException(status_code=503, detail=CREDITS_UNAVAILABLE_DETAIL)

    try:
        manifest, _base = parse_manifest(
            payload.manifest_raw,
            expected_sha256=payload.manifest_sha256,
            settings=settings,
        )
    except ArtifactRejected as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    if manifest.attestation is not None and settings.attested_sandbox_enabled:
        try:
            receipt = verify_receipt_signature(manifest.attestation, settings=settings)
        except AttestationRejected as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        if receipt.hotkey != payload.hotkey:
            raise HTTPException(
                status_code=422,
                detail="attestation_hotkey_mismatch: receipt was issued for "
                "another hotkey",
            )
        if not (
            receipt.issued_at - ISSUED_AT_SKEW_SECONDS
            <= int(now_ts)
            <= receipt.expires_at
        ):
            raise HTTPException(
                status_code=422,
                detail="attestation_expired: receipt is outside its validity window",
            )

    penalty = await active_penalty(
        session, hotkey=payload.hotkey, coldkey=None, now=now
    )
    if penalty is not None:
        raise HTTPException(
            status_code=403,
            detail=(
                "model_training reproducibility cooldown active until "
                f"{penalty.until.isoformat()}"
            ),
        )

    # Unlocked cooldown pre-check before touching chain RPCs.
    last_ts = await latest_submitted_at(session, payload.hotkey)
    wait_until = cooldown_until(
        last_ts, cooldown_seconds=settings.upload_cooldown_seconds, now=now
    )
    if wait_until is not None:
        raise HTTPException(
            status_code=429,
            detail=f"upload cooldown active until {wait_until.isoformat()}",
        )

    # Never hold a Postgres transaction open across chain RPCs.
    if session.in_transaction():
        await session.rollback()

    netuid = request.app.state.config.chain.netuid
    try:
        reg = await chain.get_hotkey_registration(payload.hotkey, netuid)
    except ChainError as exc:
        raise HTTPException(
            status_code=503, detail=f"chain registration check failed: {exc}"
        ) from exc
    if reg is None or not reg.registered:
        raise HTTPException(
            status_code=403,
            detail=hotkey_not_registered_message(reg),
        )

    expected_commit = commitment_value(payload.manifest_sha256)
    try:
        commit = await chain.get_hotkey_commitment(payload.hotkey, netuid)
    except ChainError as exc:
        raise HTTPException(
            status_code=503, detail=f"chain commitment read failed: {exc}"
        ) from exc
    if commit is None or commit.text != expected_commit:
        raise HTTPException(
            status_code=409,
            detail=(
                f"on-chain commitment mismatch: commit {expected_commit!r} "
                "before submitting"
            ),
        )

    # Advisory lock per hotkey and re-check cooldown & standing duplicate manifest.
    await lock_hotkey(session, payload.hotkey)
    penalty = await active_penalty(
        session, hotkey=payload.hotkey, coldkey=reg.coldkey, now=now
    )
    if penalty is not None:
        raise HTTPException(
            status_code=403,
            detail=(
                "model_training reproducibility cooldown active on this hotkey "
                f"or its coldkey until {penalty.until.isoformat()}"
            ),
        )
    last_ts2 = await latest_submitted_at(session, payload.hotkey)
    wait_until2 = cooldown_until(
        last_ts2, cooldown_seconds=settings.upload_cooldown_seconds, now=now
    )
    if wait_until2 is not None:
        raise HTTPException(
            status_code=429,
            detail=f"upload cooldown active until {wait_until2.isoformat()}",
        )

    existing = await same_manifest(session, payload.hotkey, payload.manifest_sha256)
    if existing is not None:
        raise HTTPException(
            status_code=409,
            detail=f"manifest already active as submission {existing.submission_id}",
        )

    sub = await insert_submission(
        session,
        hotkey=payload.hotkey,
        ditto_user_id=linked_account.ditto_user_id
        if linked_account is not None
        else None,
        ditto_link_source=linked_account.source if linked_account is not None else None,
        hf_repo=payload.hf_repo,
        revision=payload.revision,
        manifest=manifest,
        manifest_sha256=payload.manifest_sha256,
        commitment_block=commit.block,
        now=now,
        screening_lease_until=(now + timedelta(seconds=60)) if fee_required else None,
        coldkey=reg.coldkey,
    )

    charge_row = None
    if fee_required and linked_account is not None:
        charge_row = await record_credit_charge_pending(
            session,
            submission_id=sub.submission_id,
            hotkey=payload.hotkey,
            ditto_user_id=linked_account.ditto_user_id,
            link_source=linked_account.source,
            amount_microusd=settings.admission_fee_microusd,
            now=now,
        )

    await session.commit()

    if fee_required and charge_row is not None and linked_account is not None:
        assert credit_executor is not None
        try:
            outcome: CreditChargeOutcome = await credit_executor.charge(
                ditto_user_id=linked_account.ditto_user_id,
                amount_microusd=settings.admission_fee_microusd,
                idempotency_key=charge_row.idempotency_key,
                submission_id=sub.submission_id,
            )
        except Exception as exc:  # noqa: BLE001
            outcome = CreditChargeOutcome(
                status="uncertain",
                error_detail=f"credit executor error: {exc}"[:500],
            )
        settled_at = datetime.now(UTC)
        if outcome.status == "charged":
            charge_row.status = "charged"
            charge_row.external_receipt = outcome.external_receipt
            charge_row.error_detail = None
            charge_row.updated_at = settled_at
            sub.screening_lease_until = None
            sub.updated_at = settled_at
            await session.commit()
        elif outcome.status == "failed":
            charge_row.status = "failed"
            charge_row.error_detail = outcome.error_detail
            charge_row.updated_at = settled_at
            await reject_submission(
                session,
                submission=sub,
                reason=(
                    f"admission_fee_charge_failed: {outcome.error_detail or 'rejected'}"
                ),
                now=settled_at,
            )
            await session.commit()
            raise HTTPException(
                status_code=402,
                detail=(
                    "Ditto Credits admission fee charge failed: "
                    f"{outcome.error_detail or 'insufficient credits'}"
                ),
            )
        else:
            charge_row.status = "refund_pending"
            charge_row.error_detail = (
                outcome.error_detail or "credit charge outcome uncertain"
            )
            charge_row.updated_at = settled_at
            await reject_submission(
                session,
                submission=sub,
                reason="admission_fee_charge_uncertain",
                now=settled_at,
            )
            await session.commit()
            raise HTTPException(
                status_code=503,
                detail=(
                    "Ditto Credits admission fee outcome was uncertain; "
                    "submission was not admitted and the charge is queued for "
                    "reconciliation"
                ),
            )

    return ModelTrainingSubmissionResponse(
        submission=submission_summary(sub, settings=settings),
        credit_charge=(
            credit_charge_view(charge_row) if charge_row is not None else None
        ),
    )


@router.get("/submissions", response_model=ModelTrainingSubmissionListResponse)
async def list_submissions(
    session: SessionDep,
    response: Response,
    hotkey: Annotated[str | None, Query(pattern=_SS58)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> ModelTrainingSubmissionListResponse:
    response.headers["Cache-Control"] = _PUBLIC_READ_CACHE
    resolved = await load_settings(session)
    q = select(ModelTrainingSubmission)
    cnt_q = select(func.count(ModelTrainingSubmission.submission_id))
    if hotkey is not None:
        q = q.where(ModelTrainingSubmission.hotkey == hotkey)
        cnt_q = cnt_q.where(ModelTrainingSubmission.hotkey == hotkey)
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
    return ModelTrainingSubmissionListResponse(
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
        total=total,
    )


@router.get("/board", response_model=ModelTrainingBoardResponse)
async def get_board(
    session: SessionDep,
    response: Response,
) -> ModelTrainingBoardResponse:
    response.headers["Cache-Control"] = _PUBLIC_READ_CACHE
    resolved = await load_settings(session)
    return await build_board(session, resolved=resolved, now=datetime.now(UTC))


@router.get("/seasons", response_model=ModelTrainingSeasonListResponse)
async def get_seasons(
    session: SessionDep,
    response: Response,
    limit: Annotated[int, Query(ge=1, le=50)] = 20,
) -> ModelTrainingSeasonListResponse:
    response.headers["Cache-Control"] = _PUBLIC_READ_CACHE
    seasons = await list_seasons(session, limit=limit)
    return ModelTrainingSeasonListResponse(seasons=[season_view(s) for s in seasons])


@router.get("/releases", response_model=CrownedReleaseListResponse)
async def get_crowned_releases(
    session: SessionDep,
    response: Response,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> CrownedReleaseListResponse:
    """Public library of crowned winners' training datasets & declarative recipes."""
    response.headers["Cache-Control"] = _PUBLIC_READ_CACHE
    return await list_crowned_releases(session, limit=limit, offset=offset)
