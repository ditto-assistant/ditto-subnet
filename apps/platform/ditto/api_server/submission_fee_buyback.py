"""Service logic for Backroom-controllable submission-fee buyback-and-burn."""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ditto.api_models.submission_fee_buyback import (
    BASIS_POINTS_DENOMINATOR,
    DEFAULT_BUYBACK_POLICY,
    AdminRecordBuybackReceiptRequest,
    BurnAction,
    BuybackMode,
    PublicSubmissionFeeBuybackReceiptView,
    SubmissionFeeBuybackAccounting,
    SubmissionFeeBuybackPolicy,
    SubmissionFeeBuybackReceiptView,
    SubmissionFeeBuybackRevisionView,
    SubmissionFeeBuybackSweepPreview,
)
from ditto.api_server.payment_verifier.verifier import _to_ss58
from ditto.chain.errors import ChainError, ExtrinsicNotFoundError
from ditto.db.models import (
    EvaluationPayment,
    ReadmissionPayment,
    SubmissionFeeBuybackExecution,
    SubmissionFeeBuybackRevision,
)
from ditto.db.queries.submission_deposit_address import (
    effective_submission_deposit_address,
)

if TYPE_CHECKING:
    from ditto.chain import ChainClient

logger = logging.getLogger(__name__)


def _as_int_value(raw: Any) -> int | None:
    if isinstance(raw, bool):
        return None
    if isinstance(raw, int):
        return raw
    if isinstance(raw, str) and raw.isdigit():
        return int(raw)
    return None


def _int_arg(args: dict[str, Any], name: str) -> int | None:
    return _as_int_value(args.get(name))


def _normalize_hash(value: str) -> str:
    cleaned = value.strip().lower()
    return cleaned if cleaned.startswith("0x") else f"0x{cleaned}"


def _event_parts(record: dict[str, Any]) -> tuple[str, str, Any]:
    """Extract ``(module_id, event_id, attributes)`` from a Substrate event record."""
    nested = record.get("event")
    src = nested if isinstance(nested, dict) else {}
    module_id = str(record.get("module_id") or src.get("module_id") or "")
    event_id = str(record.get("event_id") or src.get("event_id") or "")
    attrs = record.get("attributes")
    if attrs is None or (attrs in ([], (), {}) and src.get("attributes")):
        attrs = src.get("attributes")
    return module_id, event_id, attrs


def _safe_to_ss58(raw: Any) -> str:
    try:
        return _to_ss58(raw)
    except Exception:
        return ""


def _has_matching_alpha_burn_event(
    events: list[dict[str, Any]],
    *,
    expected_event_id: str,
    expected_coldkey: str,
    expected_netuid: int,
    expected_alpha_rao: int,
) -> bool:
    for record in events:
        if not isinstance(record, dict):
            continue
        module_id, event_id, attrs = _event_parts(record)
        if module_id != "SubtensorModule" or event_id != expected_event_id:
            continue
        if isinstance(attrs, (list, tuple)) and len(attrs) >= 4:
            coldkey = _safe_to_ss58(attrs[0])
            event_alpha_rao = _as_int_value(attrs[2])
            event_netuid = _as_int_value(attrs[3])
        elif isinstance(attrs, dict):
            coldkey = _safe_to_ss58(attrs.get("coldkey"))
            raw_alpha = (
                attrs.get("amount")
                if attrs.get("amount") is not None
                else attrs.get("alpha")
            )
            event_alpha_rao = _as_int_value(raw_alpha)
            event_netuid = _as_int_value(attrs.get("netuid"))
        else:
            continue
        if (
            coldkey == expected_coldkey
            and event_netuid == expected_netuid
            and event_alpha_rao == expected_alpha_rao
        ):
            return True
    return False


def _has_matching_add_stake_burn_event(
    events: list[dict[str, Any]],
    *,
    expected_netuid: int,
    expected_tao_rao: int,
    expected_alpha_rao: int,
) -> bool:
    for record in events:
        if not isinstance(record, dict):
            continue
        module_id, event_id, attrs = _event_parts(record)
        if module_id != "SubtensorModule" or event_id != "AddStakeBurn":
            continue
        if isinstance(attrs, dict):
            event_netuid = _as_int_value(attrs.get("netuid"))
            raw_tao = (
                attrs.get("tao")
                if attrs.get("tao") is not None
                else attrs.get("amount")
            )
            event_tao_rao = _as_int_value(raw_tao)
            event_alpha_rao = _as_int_value(attrs.get("alpha"))
        elif isinstance(attrs, (list, tuple)) and len(attrs) >= 4:
            event_netuid = _as_int_value(attrs[0])
            event_tao_rao = _as_int_value(attrs[2])
            event_alpha_rao = _as_int_value(attrs[3])
        else:
            continue
        if (
            event_netuid == expected_netuid
            and event_tao_rao == expected_tao_rao
            and event_alpha_rao == expected_alpha_rao
        ):
            return True
    return False


async def verify_buyback_receipt_on_chain(
    chain: ChainClient | None,
    payload: AdminRecordBuybackReceiptRequest,
) -> None:
    """Verify a buyback burn/recycle extrinsic against finalized Finney state."""
    if chain is None:
        raise HTTPException(
            status_code=503,
            detail=(
                "finalized chain verification unavailable; chain client not configured"
            ),
        )
    try:
        canonical_hash = _normalize_hash(
            await chain.get_finalized_block_hash(payload.block_number)
        )
    except ChainError as exc:
        raise HTTPException(
            status_code=503,
            detail="finalized chain verification unavailable; retry",
        ) from exc

    expected_block_hash = _normalize_hash(payload.block_hash)
    if canonical_hash != expected_block_hash:
        raise HTTPException(
            status_code=409,
            detail=(
                f"on-chain receipt rejected: block {payload.block_number} resolves to "
                f"{canonical_hash}, not {expected_block_hash}"
            ),
        )

    try:
        try:
            ext = await chain.get_extrinsic(
                payload.block_number, payload.extrinsic_index
            )
        except ChainError as pylon_err:
            logger.warning(
                "pylon buyback receipt read failed; falling back to archive "
                "block=%s idx=%s err=%s",
                payload.block_number,
                payload.extrinsic_index,
                pylon_err,
            )
            ext = await chain.get_extrinsic_at_block_hash(
                payload.block_number, canonical_hash, payload.extrinsic_index
            )
        events = await chain.get_extrinsic_events(
            canonical_hash, payload.extrinsic_index
        )
    except ExtrinsicNotFoundError as exc:
        raise HTTPException(
            status_code=409,
            detail=f"on-chain receipt rejected: {exc}",
        ) from exc
    except ChainError as exc:
        raise HTTPException(
            status_code=503,
            detail="finalized chain verification unavailable; retry",
        ) from exc

    saw_success = False
    for record in events:
        if not isinstance(record, dict):
            continue
        module_id, event_id, _ = _event_parts(record)
        if module_id != "System":
            continue
        if event_id == "ExtrinsicFailed":
            raise HTTPException(
                status_code=409,
                detail=(
                    f"on-chain receipt rejected: extrinsic {payload.extrinsic_index} "
                    f"at {canonical_hash} did not succeed"
                ),
            )
        if event_id == "ExtrinsicSuccess":
            saw_success = True
    if not saw_success:
        raise HTTPException(
            status_code=409,
            detail=(
                f"on-chain receipt rejected: extrinsic {payload.extrinsic_index} "
                f"at {canonical_hash} did not emit System.ExtrinsicSuccess"
            ),
        )

    if ext.extrinsic_hash:
        observed_ext_hash = _normalize_hash(ext.extrinsic_hash)
        expected_ext_hash = _normalize_hash(payload.extrinsic_hash)
        if observed_ext_hash != expected_ext_hash:
            raise HTTPException(
                status_code=409,
                detail=(
                    f"on-chain receipt rejected: extrinsic_hash {observed_ext_hash} "
                    f"does not match {expected_ext_hash}"
                ),
            )

    allowed_calls = (
        ("burn_alpha", "add_stake_burn")
        if payload.burn_action == "burn_alpha"
        else ("recycle_alpha",)
    )
    if ext.call_module != "SubtensorModule" or ext.call_function not in allowed_calls:
        raise HTTPException(
            status_code=409,
            detail=(
                f"on-chain receipt rejected: expected SubtensorModule."
                f"{'/'.join(allowed_calls)}, got {ext.call_module}.{ext.call_function}"
            ),
        )

    try:
        signer = _to_ss58(ext.signer_address)
    except Exception as exc:
        raise HTTPException(
            status_code=409,
            detail=f"on-chain receipt rejected: invalid extrinsic signer: {exc}",
        ) from exc
    if signer != payload.executor_coldkey:
        raise HTTPException(
            status_code=409,
            detail=(
                "on-chain receipt rejected: extrinsic signer does not match "
                "executor_coldkey"
            ),
        )

    netuid = _int_arg(ext.call_args, "netuid")
    if netuid != payload.target_netuid:
        raise HTTPException(
            status_code=409,
            detail=(
                f"on-chain receipt rejected: call netuid {netuid} does not match "
                f"target_netuid {payload.target_netuid}"
            ),
        )

    call_amount = _int_arg(ext.call_args, "amount")
    if ext.call_function == "add_stake_burn":
        if call_amount != payload.tao_spent_rao:
            raise HTTPException(
                status_code=409,
                detail=(
                    f"on-chain receipt rejected: add_stake_burn amount {call_amount} "
                    f"does not match tao_spent_rao {payload.tao_spent_rao}"
                ),
            )
        if not _has_matching_add_stake_burn_event(
            events,
            expected_netuid=payload.target_netuid,
            expected_tao_rao=payload.tao_spent_rao,
            expected_alpha_rao=payload.alpha_burned_rao,
        ):
            raise HTTPException(
                status_code=409,
                detail=(
                    "on-chain receipt rejected: missing matching "
                    "SubtensorModule.AddStakeBurn event for "
                    f"netuid={payload.target_netuid} "
                    f"tao={payload.tao_spent_rao} "
                    f"alpha={payload.alpha_burned_rao}"
                ),
            )
    else:
        if call_amount is None or not (0 < payload.alpha_burned_rao <= call_amount):
            raise HTTPException(
                status_code=409,
                detail=(
                    f"on-chain receipt rejected: alpha_burned_rao "
                    f"{payload.alpha_burned_rao} is outside (0, {call_amount}] "
                    f"for {ext.call_function}"
                ),
            )
        expected_event_id = (
            "AlphaBurned" if ext.call_function == "burn_alpha" else "AlphaRecycled"
        )
        if not _has_matching_alpha_burn_event(
            events,
            expected_event_id=expected_event_id,
            expected_coldkey=payload.executor_coldkey,
            expected_netuid=payload.target_netuid,
            expected_alpha_rao=payload.alpha_burned_rao,
        ):
            raise HTTPException(
                status_code=409,
                detail=(
                    "on-chain receipt rejected: missing matching "
                    f"SubtensorModule.{expected_event_id} event for "
                    f"coldkey={payload.executor_coldkey} "
                    f"netuid={payload.target_netuid} "
                    f"alpha={payload.alpha_burned_rao}"
                ),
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


async def _sum_fees_in_window(
    session: AsyncSession,
    *,
    start: datetime | None = None,
    end: datetime | None = None,
) -> tuple[int, int]:
    """Return ``(upload_fees_rao, fresh_readmission_fees_rao)`` in ``[start, end)``."""
    eval_filters = []
    readm_filters = [
        ReadmissionPayment.outcome == "admitted",
        ReadmissionPayment.funding == "fresh",
    ]
    if start is not None:
        eval_filters.append(EvaluationPayment.timestamp >= start)
        readm_filters.append(ReadmissionPayment.timestamp >= start)
    if end is not None:
        eval_filters.append(EvaluationPayment.timestamp < end)
        readm_filters.append(ReadmissionPayment.timestamp < end)

    upload_rao = int(
        await session.scalar(
            select(func.coalesce(func.sum(EvaluationPayment.amount_rao), 0)).where(
                *eval_filters
            )
        )
        or 0
    )
    readm_rao = int(
        await session.scalar(
            select(func.coalesce(func.sum(ReadmissionPayment.amount_rao), 0)).where(
                *readm_filters
            )
        )
        or 0
    )
    return upload_rao, readm_rao


async def compute_buyback_accounting(
    session: AsyncSession,
    *,
    policy: SubmissionFeeBuybackPolicy,
    default_deposit_address: str,
    now: datetime | None = None,
) -> SubmissionFeeBuybackAccounting:
    """Compute forward-only piecewise buyback obligation across policy revisions.

    Historical fees verified strictly before revision 1's ``created_at`` are
    reported in ``historical_excluded_fees_rao`` and accrue zero retroactive
    obligation. Each revision window ``[rev_i.created_at, rev_{i+1}.created_at)``
    accrues at that revision's ``buyback_burn_bps`` when ``mode != "off"``.
    """
    ts = now or datetime.now(UTC)
    deposit_address = await effective_submission_deposit_address(
        session, default_address=default_deposit_address
    )
    revisions = list(
        (
            await session.scalars(
                select(SubmissionFeeBuybackRevision).order_by(
                    SubmissionFeeBuybackRevision.revision.asc()
                )
            )
        ).all()
    )

    accrual_start_at: datetime | None = None
    historical_excluded_fees_rao = 0
    upload_fees_rao = 0
    readmission_fees_rao = 0
    gross_eligible_fees_rao = 0
    target_buyback_rao = 0

    if not revisions:
        hist_up, hist_readm = await _sum_fees_in_window(session)
        historical_excluded_fees_rao = hist_up + hist_readm
    else:
        accrual_start_at = _aware(revisions[0].created_at)
        hist_up, hist_readm = await _sum_fees_in_window(session, end=accrual_start_at)
        historical_excluded_fees_rao = hist_up + hist_readm

        for idx, rev in enumerate(revisions):
            win_start = _aware(rev.created_at)
            win_end = (
                _aware(revisions[idx + 1].created_at)
                if idx + 1 < len(revisions)
                else None
            )
            win_up, win_readm = await _sum_fees_in_window(
                session, start=win_start, end=win_end
            )
            upload_fees_rao += win_up
            readmission_fees_rao += win_readm
            if rev.mode != "off" and rev.buyback_burn_bps > 0:
                win_eligible = win_up + (win_readm if rev.include_readmissions else 0)
                gross_eligible_fees_rao += win_eligible
                target_buyback_rao += (
                    win_eligible * rev.buyback_burn_bps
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
        accrual_start_at=accrual_start_at,
        historical_excluded_fees_rao=historical_excluded_fees_rao,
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
    "public_receipt_view",
    "receipt_view",
    "revision_view",
    "verify_buyback_receipt_on_chain",
]
