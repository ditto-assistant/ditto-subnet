"""Service logic for Backroom-controllable submission-fee buyback-and-burn."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ditto.api_models.submission_fee_buyback import (
    BASIS_POINTS_DENOMINATOR,
    DEFAULT_BUYBACK_POLICY,
    BurnAction,
    BuybackMode,
    PublicSubmissionFeeBuybackReceiptView,
    SubmissionFeeBuybackAccounting,
    SubmissionFeeBuybackPolicy,
    SubmissionFeeBuybackReceiptView,
    SubmissionFeeBuybackRevisionView,
    SubmissionFeeBuybackSweepPreview,
)
from ditto.db.models import (
    EvaluationPayment,
    SubmissionFeeBuybackExecution,
    SubmissionFeeBuybackRevision,
)
from ditto.db.queries.readmission import readmission_fee_totals
from ditto.db.queries.submission_deposit_address import (
    effective_submission_deposit_address,
)


def _aware(dt: datetime) -> datetime:
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt


def policy_from_row(
    row: SubmissionFeeBuybackRevision | None,
) -> SubmissionFeeBuybackPolicy:
    if row is None:
        return DEFAULT_BUYBACK_POLICY
    return SubmissionFeeBuybackPolicy(
        mode=row.mode,  # type: ignore[arg-type]
        buyback_burn_bps=row.buyback_burn_bps,
        burn_action=row.burn_action,  # type: ignore[arg-type]
        include_readmissions=row.include_readmissions,
        min_sweep_rao=row.min_sweep_rao,
        max_sweep_rao=row.max_sweep_rao,
        max_slippage_bps=row.max_slippage_bps,
        sweep_cadence_hours=row.sweep_cadence_hours,
        target_netuid=row.target_netuid,
    )


def revision_view(
    row: SubmissionFeeBuybackRevision | None,
) -> SubmissionFeeBuybackRevisionView:
    if row is None:
        return SubmissionFeeBuybackRevisionView(
            revision=0,
            parent_revision=0,
            policy=DEFAULT_BUYBACK_POLICY,
            reason="Built-in default (submission-fee buyback-and-burn off at 0%)",
            actor="platform",
            created_at=None,
        )
    return SubmissionFeeBuybackRevisionView(
        revision=row.revision,
        parent_revision=row.parent_revision,
        policy=policy_from_row(row),
        reason=row.reason,
        actor=row.actor,
        created_at=_aware(row.created_at),
    )


def receipt_view(
    row: SubmissionFeeBuybackExecution,
) -> SubmissionFeeBuybackReceiptView:
    return SubmissionFeeBuybackReceiptView(
        execution_id=row.execution_id,
        policy_revision=row.policy_revision,
        burn_action=row.burn_action,  # type: ignore[arg-type]
        target_netuid=row.target_netuid,
        tao_spent_rao=row.tao_spent_rao,
        alpha_burned_rao=row.alpha_burned_rao,
        block_number=row.block_number,
        block_hash=row.block_hash,
        extrinsic_index=row.extrinsic_index,
        extrinsic_hash=row.extrinsic_hash,
        executor_coldkey=row.executor_coldkey,
        note=row.note,
        actor=row.actor,
        created_at=_aware(row.created_at),
    )


def public_receipt_view(
    row: SubmissionFeeBuybackExecution,
) -> PublicSubmissionFeeBuybackReceiptView:
    return PublicSubmissionFeeBuybackReceiptView(
        execution_id=row.execution_id,
        policy_revision=row.policy_revision,
        burn_action=row.burn_action,  # type: ignore[arg-type]
        target_netuid=row.target_netuid,
        tao_spent_rao=row.tao_spent_rao,
        alpha_burned_rao=row.alpha_burned_rao,
        block_number=row.block_number,
        block_hash=row.block_hash,
        extrinsic_index=row.extrinsic_index,
        extrinsic_hash=row.extrinsic_hash,
        executor_coldkey=row.executor_coldkey,
        created_at=_aware(row.created_at),
    )


async def latest_buyback_revision(
    session: AsyncSession,
) -> SubmissionFeeBuybackRevision | None:
    return await session.scalar(
        select(SubmissionFeeBuybackRevision)
        .order_by(SubmissionFeeBuybackRevision.revision.desc())
        .limit(1)
    )


async def list_buyback_revisions(
    session: AsyncSession, *, limit: int = 20
) -> list[SubmissionFeeBuybackRevision]:
    return list(
        (
            await session.scalars(
                select(SubmissionFeeBuybackRevision)
                .order_by(SubmissionFeeBuybackRevision.revision.desc())
                .limit(limit)
            )
        ).all()
    )


async def list_buyback_receipts(
    session: AsyncSession, *, limit: int = 25
) -> list[SubmissionFeeBuybackExecution]:
    return list(
        (
            await session.scalars(
                select(SubmissionFeeBuybackExecution)
                .order_by(SubmissionFeeBuybackExecution.created_at.desc())
                .limit(limit)
            )
        ).all()
    )


async def compute_buyback_accounting(
    session: AsyncSession,
    *,
    policy: SubmissionFeeBuybackPolicy,
    default_deposit_address: str,
    now: datetime | None = None,
) -> SubmissionFeeBuybackAccounting:
    ts = now or datetime.now(UTC)
    deposit_address = await effective_submission_deposit_address(
        session, default_address=default_deposit_address
    )
    upload_fees_rao = int(
        await session.scalar(
            select(func.coalesce(func.sum(EvaluationPayment.amount_rao), 0))
        )
        or 0
    )
    lane = await readmission_fee_totals(session)
    # Freshly paid readmissions are separate from evaluation_payments (see
    # admin_miner_fees.py); credit-funded ones may already be counted above.
    readmission_fees_rao = max(
        0, int(lane.admitted_amount_rao) - int(lane.credited_amount_rao)
    )
    gross_eligible_fees_rao = upload_fees_rao + (
        readmission_fees_rao if policy.include_readmissions else 0
    )
    target_buyback_rao = (
        gross_eligible_fees_rao * policy.buyback_burn_bps
    ) // BASIS_POINTS_DENOMINATOR

    exec_totals = (
        await session.execute(
            select(
                func.count(SubmissionFeeBuybackExecution.execution_id),
                func.coalesce(func.sum(SubmissionFeeBuybackExecution.tao_spent_rao), 0),
                func.coalesce(
                    func.sum(SubmissionFeeBuybackExecution.alpha_burned_rao), 0
                ),
                func.max(SubmissionFeeBuybackExecution.created_at),
            )
        )
    ).one()
    receipt_count = int(exec_totals[0] or 0)
    executed_tao_rao = int(exec_totals[1] or 0)
    total_alpha_burned_rao = int(exec_totals[2] or 0)
    last_exec = _aware(exec_totals[3]) if exec_totals[3] is not None else None
    pending_obligation_rao = max(0, target_buyback_rao - executed_tao_rao)

    return SubmissionFeeBuybackAccounting(
        generated_at=ts,
        deposit_address=deposit_address,
        upload_fees_rao=upload_fees_rao,
        readmission_fees_rao=readmission_fees_rao,
        gross_eligible_fees_rao=gross_eligible_fees_rao,
        buyback_burn_bps=policy.buyback_burn_bps,
        buyback_burn_pct=policy.buyback_burn_pct,
        target_buyback_rao=target_buyback_rao,
        executed_tao_rao=executed_tao_rao,
        pending_obligation_rao=pending_obligation_rao,
        total_alpha_burned_rao=total_alpha_burned_rao,
        receipt_count=receipt_count,
        last_execution_at=last_exec,
    )


def build_sweep_preview(
    *,
    policy_revision: int,
    policy: SubmissionFeeBuybackPolicy,
    accounting: SubmissionFeeBuybackAccounting,
) -> SubmissionFeeBuybackSweepPreview:
    pending = accounting.pending_obligation_rao
    blocked_reason: str | None = None
    if policy.mode == "off":
        blocked_reason = "buyback_mode_off"
    elif policy.buyback_burn_bps == 0:
        blocked_reason = "buyback_burn_bps_is_zero"
    elif pending == 0:
        blocked_reason = "no_pending_obligation"
    elif pending < policy.min_sweep_rao:
        blocked_reason = "below_min_sweep_rao"
    elif policy.mode == "shadow":
        blocked_reason = "buyback_mode_shadow"

    capped = pending > policy.max_sweep_rao
    sweep_amount = (
        min(pending, policy.max_sweep_rao)
        if pending >= policy.min_sweep_rao and policy.buyback_burn_bps > 0
        else 0
    )
    remaining = max(0, pending - sweep_amount)
    cadence_blocked = (
        accounting.last_execution_at is not None
        and (
            _aware(accounting.generated_at) - _aware(accounting.last_execution_at)
        ).total_seconds()
        < policy.sweep_cadence_hours * 3600
    )
    if cadence_blocked and blocked_reason is None:
        blocked_reason = "sweep_cadence_not_elapsed"
    eligible = blocked_reason is None and sweep_amount > 0
    return SubmissionFeeBuybackSweepPreview(
        generated_at=accounting.generated_at,
        policy_revision=policy_revision,
        mode=policy.mode,
        buyback_burn_bps=policy.buyback_burn_bps,
        buyback_burn_pct=policy.buyback_burn_pct,
        burn_action=policy.burn_action,
        target_netuid=policy.target_netuid,
        deposit_address=accounting.deposit_address,
        max_slippage_bps=policy.max_slippage_bps,
        pending_obligation_rao=pending,
        sweep_amount_rao=sweep_amount,
        remaining_obligation_rao=remaining,
        capped_by_max_sweep=capped,
        eligible_to_execute=eligible,
        blocked_reason=blocked_reason,
    )


async def append_buyback_revision(
    session: AsyncSession,
    *,
    parent_revision: int,
    policy: SubmissionFeeBuybackPolicy,
    reason: str,
    actor: str,
    now: datetime,
) -> SubmissionFeeBuybackRevision:
    row = SubmissionFeeBuybackRevision(
        parent_revision=parent_revision,
        mode=policy.mode,
        buyback_burn_bps=policy.buyback_burn_bps,
        burn_action=policy.burn_action,
        include_readmissions=policy.include_readmissions,
        min_sweep_rao=policy.min_sweep_rao,
        max_sweep_rao=policy.max_sweep_rao,
        max_slippage_bps=policy.max_slippage_bps,
        sweep_cadence_hours=policy.sweep_cadence_hours,
        target_netuid=policy.target_netuid,
        reason=reason,
        actor=actor,
        created_at=now,
    )
    session.add(row)
    await session.flush()
    return row


async def append_buyback_receipt(
    session: AsyncSession,
    *,
    policy_revision: int,
    burn_action: BurnAction,
    target_netuid: int,
    tao_spent_rao: int,
    alpha_burned_rao: int,
    block_number: int,
    block_hash: str,
    extrinsic_index: int,
    extrinsic_hash: str,
    executor_coldkey: str,
    note: str,
    actor: str,
    now: datetime,
) -> SubmissionFeeBuybackExecution:
    row = SubmissionFeeBuybackExecution(
        execution_id=uuid4(),
        policy_revision=policy_revision,
        burn_action=burn_action,
        target_netuid=target_netuid,
        tao_spent_rao=tao_spent_rao,
        alpha_burned_rao=alpha_burned_rao,
        block_number=block_number,
        block_hash=block_hash.lower(),
        extrinsic_index=extrinsic_index,
        extrinsic_hash=extrinsic_hash.lower(),
        executor_coldkey=executor_coldkey,
        note=note,
        actor=actor,
        created_at=now,
    )
    session.add(row)
    await session.flush()
    return row


__all__ = [
    "BuybackMode",
    "BurnAction",
    "append_buyback_receipt",
    "append_buyback_revision",
    "build_sweep_preview",
    "compute_buyback_accounting",
    "latest_buyback_revision",
    "list_buyback_receipts",
    "list_buyback_revisions",
    "policy_from_row",
    "receipt_view",
    "revision_view",
]
