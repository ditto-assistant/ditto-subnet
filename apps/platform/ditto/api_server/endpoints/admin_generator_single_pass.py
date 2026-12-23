"""Operator reads of the single-pass generator scorer.

The lane is switched by the generator competition settings (an audited
revision); nothing here writes. See :mod:`ditto.api_server.generator_single_pass`.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer

from ditto.api_models.generator_rounds import (
    AdminGeneratorSinglePassDetail,
    AdminGeneratorSinglePassStatus,
    GeneratorRoundAttemptView,
    GeneratorRoundResultView,
    GeneratorSinglePassColumn,
    GeneratorSinglePassFamily,
    GeneratorSinglePassWaiting,
)
from ditto.api_server import popi as popi_lane
from ditto.api_server.dependencies import get_session
from ditto.api_server.endpoints.admin_generator_rounds import prescreen_view
from ditto.api_server.endpoints.admin_quarantine import require_admin
from ditto.api_server.generator_competition import load_settings
from ditto.api_server.generator_prescreens import batch_settings, single_pass_blockers
from ditto.api_server.generator_single_pass import (
    KIND_SINGLE_PASS,
    failed_generators,
    frontier_ceiling,
    full_panel_size,
    live_families,
    waiting_generators,
)
from ditto.db.models import (
    GeneratorPrescreen,
    GeneratorPrescreenAttempt,
    GeneratorPrescreenResult,
    GeneratorSubmission,
    InferenceGrant,
)

router = APIRouter(prefix="/admin/generator-competition/single-pass", tags=["admin"])
SessionDep = Annotated[AsyncSession, Depends(get_session)]
AdminDep = Annotated[None, Depends(require_admin)]


@router.get("", response_model=AdminGeneratorSinglePassStatus)
async def admin_single_pass_status(
    _admin: AdminDep,
    session: SessionDep,
    limit: Annotated[int, Query(ge=1, le=50)] = 10,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> AdminGeneratorSinglePassStatus:
    """The lane's switches, blockers, queue in scoring order, and batches."""
    resolved = await load_settings(session)
    settings = resolved.settings
    popi_settings, _ = await popi_lane.load_settings(session)
    recorded = GeneratorSubmission.single_pass_score.is_not(None)
    counts = (
        await session.execute(
            select(
                func.count().filter(recorded),
                func.count().filter(
                    recorded, GeneratorSubmission.round_score.is_(None)
                ),
            )
        )
    ).one()
    batches = await session.scalars(
        select(GeneratorPrescreen)
        .options(defer(GeneratorPrescreen.dataset_bytes, raiseload=True))
        .where(GeneratorPrescreen.kind == KIND_SINGLE_PASS)
        .order_by(GeneratorPrescreen.prescreen_index.desc())
        .limit(limit)
        .offset(offset)
    )
    return AdminGeneratorSinglePassStatus(
        mode=settings.single_pass_mode,
        single_pass_generator_gate=popi_settings.single_pass_generator_gate,
        blockers=await single_pass_blockers(
            session, resolved=resolved, now=datetime.now(UTC)
        ),
        cases_per_generator=settings.cases_per_seed,
        panel_size=full_panel_size(settings),
        generators_per_batch=settings.single_pass_columns,
        waiting=[
            GeneratorSinglePassWaiting(
                submission_id=entry.row.submission_id,
                miner_hotkey=entry.row.miner_hotkey,
                owner_key=entry.row.owner_key,
                paid=entry.paid,
                submitted_at=entry.row.submitted_at,
                attempts=entry.row.single_pass_attempts,
                retry_at=entry.row.single_pass_retry_at,
                exhausted=entry.exhausted,
            )
            for entry in await waiting_generators(session, settings)
        ],
        recorded=int(counts[0]),
        unapplied=int(counts[1]),
        failed_in_shadow=[
            row.submission_id for row in await failed_generators(session)
        ],
        batches=[prescreen_view(row) for row in batches],
    )


@router.get("/{batch_index}", response_model=AdminGeneratorSinglePassDetail)
async def admin_single_pass_detail(
    batch_index: int, _admin: AdminDep, session: SessionDep
) -> AdminGeneratorSinglePassDetail:
    """One batch: scores, the families each generator emitted, and its runs."""
    row = await session.scalar(
        select(GeneratorPrescreen)
        .options(defer(GeneratorPrescreen.dataset_bytes, raiseload=True))
        .where(
            GeneratorPrescreen.prescreen_index == batch_index,
            GeneratorPrescreen.kind == KIND_SINGLE_PASS,
        )
    )
    if row is None:
        raise HTTPException(status_code=404, detail="unknown single-pass batch")
    params = (await batch_settings(session, row)).score_params()
    generation = row.generation or {}
    generated = {c["column_id"]: c for c in generation.get("columns") or ()}
    families = generation.get("families") or {}
    packs = {c["column_id"]: c["pack"] for c in (row.score or {}).get("columns", ())}
    live_scores = dict(
        (
            await session.execute(
                select(
                    GeneratorSubmission.submission_id, GeneratorSubmission.round_score
                ).where(
                    GeneratorSubmission.submission_id.in_(
                        [UUID(column["submission_id"]) for column in row.columns]
                    )
                )
            )
        )
        .tuples()
        .all()
    )
    columns: list[GeneratorSinglePassColumn] = []
    for column in row.columns:
        cid = column["column_id"]
        result, pack = generated.get(cid), packs.get(cid)
        measured = pack is not None and pack["status"] == "scored"
        failed = row.status == "scored" and result is not None and not result["ok"]
        columns.append(
            GeneratorSinglePassColumn(
                column_id=cid,
                submission_id=column["submission_id"],
                miner_hotkey=column["miner_hotkey"],
                source_sha256=column["source_sha256"],
                generated=result["ok"] if result is not None else None,
                generation_error=result["error"] if result is not None else None,
                status=(
                    "generation_failed"
                    if failed
                    else (pack["status"] if pack is not None else None)
                ),
                score=pack["score"] if pack is not None and measured else None,
                frontier_ceiling=(
                    frontier_ceiling(pack, params)
                    if pack is not None and measured
                    else None
                ),
                round_score=live_scores.get(UUID(column["submission_id"])),
                families=[
                    GeneratorSinglePassFamily(**family)
                    for family in live_families(
                        families.get(cid) or {}, pack["cases"] if pack else ()
                    )
                ],
            )
        )
    attempts = await session.scalars(
        select(GeneratorPrescreenAttempt)
        .where(GeneratorPrescreenAttempt.prescreen_index == batch_index)
        .order_by(GeneratorPrescreenAttempt.issued_at)
    )
    results = await session.scalars(
        select(GeneratorPrescreenResult)
        .where(GeneratorPrescreenResult.prescreen_index == batch_index)
        .order_by(GeneratorPrescreenResult.recorded_at)
    )
    dropped = {
        UUID(slot["agent_id"]): slot["dropped_reason"]
        for slot in row.panel
        if slot.get("dropped_reason")
    }
    cost = await session.scalar(
        select(
            func.coalesce(
                func.sum(
                    InferenceGrant.cost_microusd
                    + InferenceGrant.embedding_cost_microusd
                ),
                0,
            )
        )
        .join(
            GeneratorPrescreenAttempt,
            (GeneratorPrescreenAttempt.agent_id == InferenceGrant.agent_id)
            & (
                GeneratorPrescreenAttempt.validator_hotkey
                == InferenceGrant.validator_hotkey
            )
            & (
                GeneratorPrescreenAttempt.ticket_deadline
                == InferenceGrant.ticket_deadline
            ),
        )
        .where(
            GeneratorPrescreenAttempt.prescreen_index == batch_index,
            InferenceGrant.bench_version == row.bench_version,
        )
    )
    return AdminGeneratorSinglePassDetail(
        batch=prescreen_view(row),
        seed=row.seed if row.status in ("scored", "void") else None,
        score_params=params,
        columns=columns,
        attempts=[
            GeneratorRoundAttemptView(
                agent_id=a.agent_id,
                validator_hotkey=a.validator_hotkey,
                ticket_deadline=a.ticket_deadline,
                slot_id=a.slot_id,
                status=a.status,  # type: ignore[arg-type]
                detail=a.detail,
                issued_at=a.issued_at,
                finished_at=a.finished_at,
            )
            for a in attempts
        ],
        results=[
            GeneratorRoundResultView(
                agent_id=r.agent_id,
                validator_hotkey=r.validator_hotkey,
                run_id=r.run_id,
                answered=r.answered,
                faulted=r.faulted,
                mean_score=(
                    sum(c["score"] for c in r.results if not c.get("fault"))
                    / r.answered
                    if r.answered
                    else None
                ),
                recorded_at=r.recorded_at,
                excluded_reason=dropped.get(r.agent_id),
            )
            for r in results
        ],
        panel_cost_usd=int(cost or 0) / 1_000_000,
    )
