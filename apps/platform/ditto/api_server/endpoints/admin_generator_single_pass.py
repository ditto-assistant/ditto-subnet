"""The operator's view of the single-pass generator scorer.

The lane is switched by the generator competition settings (an audited
revision). The only write here rules on the oracle's answers for one pass. See
:mod:`ditto.api_server.generator_single_pass`.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer

from ditto.api_models.generator import GeneratorCompetitionSettings
from ditto.api_models.generator_rounds import (
    AdminGeneratorSinglePassDetail,
    AdminGeneratorSinglePassStatus,
    GeneratorRoundAttemptView,
    GeneratorRoundResultView,
    GeneratorSinglePassCheck,
    GeneratorSinglePassColumn,
    GeneratorSinglePassFamily,
    GeneratorSinglePassMeasured,
    GeneratorSinglePassOracleRuling,
    GeneratorSinglePassWaiting,
    oracle_ruling_confirmation,
)
from ditto.api_server import popi as popi_lane
from ditto.api_server.dependencies import get_session
from ditto.api_server.endpoints.admin_generator_rounds import (
    _check_reason,
    prescreen_view,
)
from ditto.api_server.endpoints.admin_quarantine import require_admin
from ditto.api_server.generator_competition import load_settings
from ditto.api_server.generator_frontier import oracle_capable
from ditto.api_server.generator_prescreens import (
    batch_settings,
    get_prescreen,
    single_pass_blockers,
)
from ditto.api_server.generator_rounds import (
    active_round_contract,
    round_column_capacity,
)
from ditto.api_server.generator_single_pass import (
    KIND_SINGLE_PASS,
    OracleRejected,
    Pass,
    current_check,
    failed_generators,
    full_panel_size,
    independent_seats,
    live_families,
    mean_score,
    measured_pass,
    open_checks,
    oracle_state,
    panel_seats,
    retired_oracles,
    rule_oracle,
    waiting_generators,
)
from ditto.db.builtin_oracle import oracle_name
from ditto.db.models import (
    GeneratorPrescreen,
    GeneratorPrescreenAttempt,
    GeneratorPrescreenResult,
    GeneratorSubmission,
    InferenceGrant,
    ValidatorHeartbeat,
)
from ditto.db.queries.generator import record_operator_action

router = APIRouter(prefix="/admin/generator-competition/single-pass", tags=["admin"])
SessionDep = Annotated[AsyncSession, Depends(get_session)]
AdminDep = Annotated[None, Depends(require_admin)]


async def _measured_view(
    session: AsyncSession,
    measured: Pass,
    settings: GeneratorCompetitionSettings,
    *,
    now: datetime,
    needed: bool,
) -> GeneratorSinglePassMeasured:
    state = await oracle_state(session, measured, settings, now=now)
    needed = needed and measured.ceiling > measured.score
    check = current_check(measured.batch, measured.column_id)
    return GeneratorSinglePassMeasured(
        batch_index=measured.batch.prescreen_index,
        column_id=measured.column_id,
        independent_agents=measured.seats,
        panel_score=measured.base_score,
        score=measured.score,
        ceiling=measured.ceiling,
        unsolved=len(measured.failed) + len(measured.unanswered),
        attested=len(measured.attested),
        unanswered=len(measured.unanswered),
        oracle=oracle_name(check["oracle"]) if check.get("runs") else None,
        failed=len(measured.failed),
        oracle_unbelieved=measured.unbelieved,
        retired_oracles=retired_oracles(measured.batch, measured.column_id),
        oracle_runs=state.runs,
        oracle_running=state.running,
        oracle_retry_at=state.retry_at if needed else None,
        oracle_held=state.held if needed else None,
    )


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
    now = datetime.now(UTC)
    floor = popi_settings.generator_gate_discrimination_floor
    panel_owners, _ = await panel_seats(session, settings)
    contract = await active_round_contract(session)
    checks: list[GeneratorSinglePassCheck] = []
    for check in await open_checks(session, settings, floor=floor):
        score, ceiling = mean_score(check.passes)
        checks.append(
            GeneratorSinglePassCheck(
                submission_id=check.row.submission_id,
                miner_hotkey=check.row.miner_hotkey,
                step=check.step,
                score=score,
                ceiling=ceiling,
                passes=[
                    await _measured_view(
                        session,
                        measured,
                        settings,
                        now=now,
                        needed=check.step == "oracle",
                    )
                    for measured in check.passes
                ],
            )
        )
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
        blockers=await single_pass_blockers(session, resolved=resolved, now=now),
        frontier_oracle=settings.frontier_oracle,
        oracle_validators=sum(
            1
            for heartbeat in await session.scalars(select(ValidatorHeartbeat))
            if oracle_capable(heartbeat)
            and round_column_capacity(heartbeat, now=now, bench_version=contract)
            is not None
        ),
        floor=floor,
        checks=checks,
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
                second_pass=entry.row.single_pass_first_index is not None,
                panel_owner=entry.row.owner_key in panel_owners,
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


@router.post(
    "/{batch_index}/columns/{column_id}/oracle-ruling",
    response_model=AdminGeneratorSinglePassDetail,
)
async def admin_rule_single_pass_oracle(
    batch_index: int,
    column_id: str,
    payload: GeneratorSinglePassOracleRuling,
    _admin: AdminDep,
    session: SessionDep,
) -> AdminGeneratorSinglePassDetail:
    """Believe an oracle that solved none of many cases (``accept``), or drop
    its answers and ask again (``rerun``). Neither writes a score: the next
    tick judges the generator on what the oracle then says."""
    expected = oracle_ruling_confirmation(batch_index, column_id, payload.ruling)
    if payload.confirmation != expected:
        raise HTTPException(
            status_code=409, detail=f"confirmation must be exactly {expected}"
        )
    reason, actor = _check_reason(payload.reason, payload.actor)
    row = await get_prescreen(session, batch_index, for_update=True)
    column = next(
        (c for c in (row.columns if row else ()) if c["column_id"] == column_id), None
    )
    if row is None or row.kind != KIND_SINGLE_PASS or column is None:
        raise HTTPException(status_code=404, detail="unknown single-pass column")
    try:
        dropped = await rule_oracle(
            session,
            row,
            column_id,
            ruling=payload.ruling,
            actor=actor,
            now=datetime.now(UTC),
        )
    except OracleRejected as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    record_operator_action(
        session,
        action=f"single_pass_oracle_{payload.ruling}",
        subject=f"submission:{column['submission_id']}",
        actor=actor,
        reason=reason,
        detail={
            "batch_index": batch_index,
            "column_id": column_id,
            "dropped_oracles": dropped,
        },
    )
    await session.commit()
    return await admin_single_pass_detail(batch_index, _admin, session)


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
    policy = await batch_settings(session, row)
    params = policy.score_params()
    frontier_weight = (await load_settings(session)).settings.frontier_weight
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
        measured = (
            measured_pass(
                row,
                UUID(column["submission_id"]),
                policy,
                frontier_weight=frontier_weight,
            )
            if pack is not None and pack["status"] == "scored"
            else None
        )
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
                independent_agents=independent_seats(row, column["owner_key"]),
                score=measured.score if measured is not None else None,
                frontier_ceiling=measured.ceiling if measured is not None else None,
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
    cost = dict(
        (
            await session.execute(
                select(
                    GeneratorPrescreenAttempt.column_id.is_not(None),
                    func.sum(
                        InferenceGrant.cost_microusd
                        + InferenceGrant.embedding_cost_microusd
                    ),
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
                .group_by(GeneratorPrescreenAttempt.column_id.is_not(None))
            )
        )
        .tuples()
        .all()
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
                column_id=a.column_id,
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
        panel_cost_usd=int(cost.get(False) or 0) / 1_000_000,
        oracle_cost_usd=int(cost.get(True) or 0) / 1_000_000,
    )
