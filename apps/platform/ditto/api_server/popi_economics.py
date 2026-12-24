"""Service layer for SN118 PoPI unit economics and fixed infra cost schedules."""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Final

from fastapi import HTTPException
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from ditto.api_models.agent_status import AgentStatus
from ditto.api_models.inference_costs import InferenceGrantCostGroup
from ditto.api_models.popi_economics import (
    INFRA_COST_CONFIRMATION,
    InfraCostItem,
    PopiCathedralCostBreakdown,
    PopiCouncilBillingModeCost,
    PopiCouncilCostBreakdown,
    PopiCouncilModelFamilyCost,
    PopiDailyRunRate,
    PopiDeferredScoringLiability,
    PopiEconomicsSnapshot,
    PopiEconomicsWindow,
    PopiEmissionsContext,
    PopiFeeRevenueBreakdown,
    PopiFixedInfraCostBreakdown,
    PopiHostedInferenceCostBreakdown,
    PopiNetProfitMetrics,
    PopiPrePostComparison,
    PopiProfitMetrics,
    PopiVariableCostBreakdown,
    Sn118InfraCostRevisionRow,
    Sn118InfraCostScheduleView,
    Sn118InfraCostUpdateRequest,
    TaoUsdSource,
)
from ditto.api_models.submission_fee_buyback import BASIS_POINTS_DENOMINATOR
from ditto.api_server import popi as popi_lane
from ditto.api_server.pricing import PriceOracle
from ditto.db.models import (
    Agent,
    CathedralEvalAttestation,
    EvaluationPayment,
    GeneratorSubmission,
    GeneratorSubmissionPayment,
    PopiEvaluation,
    PopiReceipt,
    PopiSettingsAudit,
    ReadmissionPayment,
    Sn118InfraCostRevision,
    Sn118InfraCostSettings,
    SubmissionFeeBuybackRevision,
)
from ditto.db.queries.benchmark_admission import admission_rollout_for_active_version
from ditto.db.queries.benchmark_rollout import active_bench_version
from ditto.db.queries.inference_costs import load_inference_grant_costs
from ditto.db.queries.queue_order import awaiting_scoring_predicates

logger = logging.getLogger(__name__)

_INFRA_SETTINGS_ID: Final = 1
_RAO_PER_TAO: Final = Decimal("1000000000")
_RAO_PER_USD_MICRO_DIVISOR: Final = Decimal("1000")
_HOURS_PER_MONTH: Final = 30.0 * 24.0
_PRE_POPI_BASELINE_DAYS: Final = 7
_TRAILING_MEDIAN_DAYS: Final = 30
_ORACLE_TIMEOUT_SECONDS: Final = 5.0
_NON_CASH_COST_SOURCES: Final[frozenset[str]] = frozenset(
    {"manual_local", "included_quota"}
)
_IN_FLIGHT_AGENT_STATUSES: Final[tuple[AgentStatus, ...]] = (
    AgentStatus.UPLOADED,
    AgentStatus.SCREENING,
    AgentStatus.SCREENING_PASSED,
    AgentStatus.EVALUATING,
)


def _aware(dt: datetime) -> datetime:
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)


def _rao_to_usd_micros(rao: int, tao_usd: Decimal | None) -> int | None:
    if tao_usd is None:
        return None
    return int(
        (Decimal(rao) * tao_usd / _RAO_PER_USD_MICRO_DIVISOR).to_integral_value()
    )


def _margin_bps(profit_micros: int | None, revenue_micros: int | None) -> int | None:
    if profit_micros is None or revenue_micros is None or revenue_micros <= 0:
        return None
    return round((profit_micros * 10_000) / revenue_micros)


def _pct_change(pre: float | int, post: float | int) -> float | None:
    if pre <= 0:
        return None
    return round(((post - pre) / pre) * 100.0, 2)


def _monthly_total_micros(items: list[InfraCostItem]) -> int:
    return sum(item.monthly_usd_micros for item in items if item.active)


# ---------------------------------------------------------------------------
# Fixed Infrastructure Cost Schedule (CAS + Confirmation + Audit History)
# ---------------------------------------------------------------------------


def _parse_infra_items(raw: object) -> list[InfraCostItem]:
    if not isinstance(raw, list):
        return []
    return [InfraCostItem.model_validate(item) for item in raw]


async def load_infra_cost_schedule(
    session: AsyncSession,
    *,
    history_limit: int = 20,
) -> Sn118InfraCostScheduleView:
    """Return the current fixed infrastructure cost schedule and recent audit rows."""
    row = await session.get(Sn118InfraCostSettings, _INFRA_SETTINGS_ID)
    revisions = (
        await session.scalars(
            select(Sn118InfraCostRevision)
            .order_by(Sn118InfraCostRevision.revision.desc())
            .limit(history_limit)
        )
    ).all()
    items = _parse_infra_items(row.items_json) if row is not None else []
    configured = bool(row.configured) if row is not None else False
    return Sn118InfraCostScheduleView(
        revision=row.revision if row is not None else 0,
        configured=configured,
        monthly_total_usd_micros=_monthly_total_micros(items),
        items=items,
        updated_by=row.updated_by if row is not None else None,
        updated_at=_aware(row.updated_at) if row is not None else None,
        confirmation_hint=INFRA_COST_CONFIRMATION,
        recent_revisions=[
            Sn118InfraCostRevisionRow(
                revision=rev.revision,
                parent_revision=rev.parent_revision,
                configured=bool(rev.configured),
                monthly_total_usd_micros=int(rev.monthly_total_usd_micros),
                item_count=len(rev.items_json)
                if isinstance(rev.items_json, list)
                else 0,
                reason=rev.reason,
                actor=rev.actor,
                created_at=_aware(rev.created_at),
            )
            for rev in revisions
        ],
    )


async def apply_infra_cost_schedule(
    session: AsyncSession,
    payload: Sn118InfraCostUpdateRequest,
    *,
    now: datetime | None = None,
) -> Sn118InfraCostScheduleView:
    """CAS-guarded update to ``sn118_infra_cost_settings`` with audit trail."""
    if payload.confirmation != INFRA_COST_CONFIRMATION:
        raise HTTPException(
            status_code=400,
            detail=f"confirmation must match exact phrase: {INFRA_COST_CONFIRMATION!r}",
        )
    from sqlalchemy.dialects.postgresql import insert as pg_insert

    ts = now or datetime.now(UTC)
    await session.execute(
        pg_insert(Sn118InfraCostSettings)
        .values(
            id=_INFRA_SETTINGS_ID,
            revision=0,
            configured=False,
            items_json=[],
            updated_at=ts,
        )
        .on_conflict_do_nothing(index_elements=[Sn118InfraCostSettings.id])
    )
    row = await session.get(
        Sn118InfraCostSettings, _INFRA_SETTINGS_ID, with_for_update=True
    )
    if row is None:
        raise HTTPException(
            status_code=500,
            detail="failed to initialize sn118_infra_cost_settings singleton",
        )

    if row.revision != payload.expected_revision:
        raise HTTPException(
            status_code=409,
            detail=(
                f"stale sn118_infra_cost_settings revision: expected "
                f"{payload.expected_revision}, current is {row.revision}"
            ),
        )

    parent_revision = row.revision
    next_revision = parent_revision + 1
    items_json = [item.model_dump(mode="json") for item in payload.items]
    monthly_total = _monthly_total_micros(payload.items)

    row.revision = next_revision
    row.configured = payload.configured
    row.items_json = items_json
    row.updated_by = payload.actor
    row.updated_at = ts

    session.add(
        Sn118InfraCostRevision(
            revision=next_revision,
            parent_revision=parent_revision,
            configured=payload.configured,
            items_json=items_json,
            monthly_total_usd_micros=monthly_total,
            reason=payload.reason,
            actor=payload.actor,
            created_at=ts,
        )
    )
    await session.flush()
    return await load_infra_cost_schedule(session)


# ---------------------------------------------------------------------------
# TAO/USD Spot Resolution
# ---------------------------------------------------------------------------


async def resolve_tao_usd(
    *,
    override_tao_usd: float | None,
    price_oracle: PriceOracle | None,
    now: datetime,
) -> tuple[Decimal | None, TaoUsdSource, datetime | None]:
    """Resolve TAO/USD spot rate with explicit source tagging and safe fallback."""
    if override_tao_usd is not None:
        return Decimal(str(override_tao_usd)), "operator_override", now
    if price_oracle is None:
        return None, "unavailable", None
    try:
        price = await asyncio.wait_for(
            price_oracle.get_tao_usd(), timeout=_ORACLE_TIMEOUT_SECONDS
        )
    except Exception as exc:  # noqa: BLE001 — degrade gracefully to unavailable
        logger.warning("PoPI economics TAO/USD spot fetch failed: %s", exc)
        return None, "unavailable", None
    if price is None or not price.is_finite() or price <= 0:
        return None, "unavailable", None
    return price, "live_spot", now


# ---------------------------------------------------------------------------
# Window Resolution & Query Helpers
# ---------------------------------------------------------------------------


async def find_popi_enforced_at(session: AsyncSession) -> datetime | None:
    """Return the first timestamp ``popi_settings`` transitioned to ``enforce``."""
    raw = await session.scalar(
        select(func.min(PopiSettingsAudit.created_at)).where(
            PopiSettingsAudit.after["mode"].astext == "enforce"
        )
    )
    return _aware(raw) if raw is not None else None


def resolve_window_bounds(
    *,
    window: PopiEconomicsWindow,
    now: datetime,
    popi_enforced_at: datetime | None,
    hours: int | None = None,
    since: datetime | None = None,
    until: datetime | None = None,
) -> tuple[datetime, datetime]:
    """Resolve explicit ``[window_start, window_end)`` UTC bounds."""
    end = _aware(until) if (window == "custom" and until is not None) else now
    if window == "since_popi_enforce":
        if popi_enforced_at is not None and popi_enforced_at < end:
            return popi_enforced_at, end
        return end - timedelta(hours=24), end
    if window == "7h":
        return end - timedelta(hours=7), end
    if window == "24h":
        return end - timedelta(hours=24), end
    if window == "7d":
        return end - timedelta(days=7), end
    if window == "30d":
        return end - timedelta(days=30), end

    # window == "custom"
    if since is not None:
        start = _aware(since)
    elif hours is not None:
        start = end - timedelta(hours=hours)
    else:
        start = end - timedelta(hours=24)
    if start >= end:
        raise HTTPException(
            status_code=422,
            detail=(
                "window start ('since') must be strictly before window end ('until')"
            ),
        )
    if (end - start) > timedelta(days=366):
        raise HTTPException(
            status_code=422,
            detail="custom economics window cannot exceed 366 days",
        )
    return start, end


async def _load_fee_counts_and_rao(
    session: AsyncSession,
    *,
    window_start: datetime,
    window_end: datetime,
) -> tuple[int, int, int, int, int, int]:
    """Return ``(agent_cnt, agent_rao, gen_cnt, gen_rao, readm_cnt, readm_rao)``."""
    agent_row = (
        await session.execute(
            select(
                func.count(EvaluationPayment.block_hash),
                func.coalesce(func.sum(EvaluationPayment.amount_rao), 0),
            ).where(
                EvaluationPayment.timestamp >= window_start,
                EvaluationPayment.timestamp < window_end,
            )
        )
    ).one()
    gen_row = (
        await session.execute(
            select(
                func.count(GeneratorSubmissionPayment.block_hash),
                func.coalesce(func.sum(GeneratorSubmissionPayment.amount_rao), 0),
            ).where(
                GeneratorSubmissionPayment.timestamp >= window_start,
                GeneratorSubmissionPayment.timestamp < window_end,
            )
        )
    ).one()
    readm_row = (
        await session.execute(
            select(
                func.count(ReadmissionPayment.block_hash),
                func.coalesce(func.sum(ReadmissionPayment.amount_rao), 0),
            ).where(
                ReadmissionPayment.outcome == "admitted",
                ReadmissionPayment.funding == "fresh",
                ReadmissionPayment.timestamp >= window_start,
                ReadmissionPayment.timestamp < window_end,
            )
        )
    ).one()
    return (
        int(agent_row[0] or 0),
        int(agent_row[1] or 0),
        int(gen_row[0] or 0),
        int(gen_row[1] or 0),
        int(readm_row[0] or 0),
        int(readm_row[1] or 0),
    )


async def _compute_window_buyback_obligation_rao(
    session: AsyncSession,
    *,
    window_start: datetime,
    window_end: datetime,
) -> int:
    """Compute piecewise buyback-burn obligation in ``[window_start, window_end)``."""
    revisions = list(
        (
            await session.scalars(
                select(SubmissionFeeBuybackRevision).order_by(
                    SubmissionFeeBuybackRevision.revision.asc()
                )
            )
        ).all()
    )
    if not revisions:
        return 0

    obligation_rao = 0
    for idx, rev in enumerate(revisions):
        if rev.mode == "off" or rev.buyback_burn_bps <= 0:
            continue
        rev_start = _aware(rev.created_at)
        rev_end = (
            _aware(revisions[idx + 1].created_at)
            if idx + 1 < len(revisions)
            else window_end
        )
        seg_start = max(window_start, rev_start)
        seg_end = min(window_end, rev_end)
        if seg_start >= seg_end:
            continue
        _, agent_rao, _, _, _, readm_rao = await _load_fee_counts_and_rao(
            session, window_start=seg_start, window_end=seg_end
        )
        eligible = agent_rao + (readm_rao if rev.include_readmissions else 0)
        obligation_rao += (eligible * rev.buyback_burn_bps) // BASIS_POINTS_DENOMINATOR
    return obligation_rao


async def _load_fee_revenue(
    session: AsyncSession,
    *,
    window_start: datetime,
    window_end: datetime,
    tao_usd: Decimal | None,
) -> PopiFeeRevenueBreakdown:
    (
        agent_cnt,
        agent_rao,
        gen_cnt,
        gen_rao,
        readm_cnt,
        readm_rao,
    ) = await _load_fee_counts_and_rao(
        session, window_start=window_start, window_end=window_end
    )
    total_rao = agent_rao + gen_rao + readm_rao
    buyback_rao = await _compute_window_buyback_obligation_rao(
        session, window_start=window_start, window_end=window_end
    )
    net_rao = max(0, total_rao - buyback_rao)
    return PopiFeeRevenueBreakdown(
        total_fees_rao=total_rao,
        total_fees_tao=float(Decimal(total_rao) / _RAO_PER_TAO),
        total_fees_usd_micros=_rao_to_usd_micros(total_rao, tao_usd),
        agent_uploads_count=agent_cnt,
        agent_uploads_rao=agent_rao,
        generator_uploads_count=gen_cnt,
        generator_uploads_rao=gen_rao,
        readmissions_count=readm_cnt,
        readmissions_rao=readm_rao,
        other_count=0,
        other_rao=0,
        buyback_obligation_rao=buyback_rao,
        buyback_obligation_usd_micros=_rao_to_usd_micros(buyback_rao, tao_usd),
        net_retained_fees_rao=net_rao,
        net_retained_fees_tao=float(Decimal(net_rao) / _RAO_PER_TAO),
        net_retained_fees_usd_micros=_rao_to_usd_micros(net_rao, tao_usd),
    )


_HOSTED_INFERENCE_TOTALS_SQL = """
SELECT
  count(*)::bigint AS grants_count,
  COALESCE(sum(request_count), 0)::bigint AS chat_calls,
  COALESCE(sum(prompt_tokens), 0)::bigint AS chat_prompt_tokens,
  COALESCE(sum(completion_tokens), 0)::bigint AS chat_completion_tokens,
  COALESCE(sum(cost_microusd), 0)::bigint AS chat_cost_microusd,
  COALESCE(sum(embedding_request_count), 0)::bigint AS embedding_calls,
  COALESCE(sum(embedding_tokens), 0)::bigint AS embedding_tokens,
  COALESCE(sum(embedding_cost_microusd), 0)::bigint AS embedding_cost_microusd,
  COALESCE(sum(decision_request_count), 0)::bigint AS decision_calls,
  COALESCE(sum(decision_tokens), 0)::bigint AS decision_tokens,
  COALESCE(sum(decision_cost_microusd), 0)::bigint AS decision_cost_microusd,
  COALESCE(
    sum(seed_request_count) FILTER (WHERE seed_billing_mode = 'platform'), 0
  )::bigint AS seed_chat_platform_calls,
  COALESCE(
    sum(seed_prompt_tokens + seed_completion_tokens)
      FILTER (WHERE seed_billing_mode = 'platform'), 0
  )::bigint AS seed_chat_platform_tokens,
  COALESCE(
    sum(seed_cost_microusd) FILTER (WHERE seed_billing_mode = 'platform'), 0
  )::bigint AS seed_chat_platform_cost_microusd,
  COALESCE(
    sum(seed_request_count) FILTER (WHERE seed_billing_mode = 'miner_ditto_balance'), 0
  )::bigint AS seed_chat_miner_paid_calls,
  COALESCE(
    sum(seed_prompt_tokens + seed_completion_tokens)
      FILTER (WHERE seed_billing_mode = 'miner_ditto_balance'), 0
  )::bigint AS seed_chat_miner_paid_tokens,
  COALESCE(
    sum(seed_cost_microusd) FILTER (WHERE seed_billing_mode = 'miner_ditto_balance'), 0
  )::bigint AS seed_chat_miner_paid_cost_microusd,
  COALESCE(
    sum(
      cost_microusd + embedding_cost_microusd + decision_cost_microusd
      + CASE WHEN seed_billing_mode = 'platform' THEN seed_cost_microusd ELSE 0 END
    ), 0
  )::bigint AS platform_actual_cost_microusd,
  COALESCE(sum(ledger_cost_microusd), 0)::bigint AS ledger_cost_microusd
FROM inference_grants
WHERE created_at >= :window_start AND created_at < :window_end
"""


async def _load_hosted_inference_costs(
    session: AsyncSession,
    *,
    window_start: datetime,
    window_end: datetime,
    include_by_purpose: bool = True,
) -> PopiHostedInferenceCostBreakdown:
    row = (
        (
            await session.execute(
                text(_HOSTED_INFERENCE_TOTALS_SQL),
                {"window_start": window_start, "window_end": window_end},
            )
        )
        .mappings()
        .one()
    )
    by_purpose: list[InferenceGrantCostGroup] = []
    if include_by_purpose:
        purpose_rows = await load_inference_grant_costs(
            session, window_start=window_start, window_end=window_end
        )
        by_purpose = [
            InferenceGrantCostGroup.model_validate(dict(item)) for item in purpose_rows
        ]
    return PopiHostedInferenceCostBreakdown(
        grants_count=int(row["grants_count"]),
        chat_calls=int(row["chat_calls"]),
        chat_prompt_tokens=int(row["chat_prompt_tokens"]),
        chat_completion_tokens=int(row["chat_completion_tokens"]),
        chat_cost_microusd=int(row["chat_cost_microusd"]),
        embedding_calls=int(row["embedding_calls"]),
        embedding_tokens=int(row["embedding_tokens"]),
        embedding_cost_microusd=int(row["embedding_cost_microusd"]),
        decision_calls=int(row["decision_calls"]),
        decision_tokens=int(row["decision_tokens"]),
        decision_cost_microusd=int(row["decision_cost_microusd"]),
        seed_chat_platform_calls=int(row["seed_chat_platform_calls"]),
        seed_chat_platform_tokens=int(row["seed_chat_platform_tokens"]),
        seed_chat_platform_cost_microusd=int(row["seed_chat_platform_cost_microusd"]),
        seed_chat_miner_paid_calls=int(row["seed_chat_miner_paid_calls"]),
        seed_chat_miner_paid_tokens=int(row["seed_chat_miner_paid_tokens"]),
        seed_chat_miner_paid_cost_microusd=int(
            row["seed_chat_miner_paid_cost_microusd"]
        ),
        platform_actual_cost_microusd=int(row["platform_actual_cost_microusd"]),
        miner_paid_seed_cost_microusd=int(row["seed_chat_miner_paid_cost_microusd"]),
        ledger_cost_microusd=int(row["ledger_cost_microusd"]),
        by_purpose=by_purpose,
    )


async def _load_council_llm_costs(
    session: AsyncSession,
    *,
    window_start: datetime,
    window_end: datetime,
) -> PopiCouncilCostBreakdown:
    rows = (
        await session.execute(
            select(
                PopiEvaluation.council_votes_json,
                PopiEvaluation.council_billing_mode,
                PopiEvaluation.council_prompt_tokens,
                PopiEvaluation.council_completion_tokens,
                PopiEvaluation.council_reasoning_tokens,
                PopiEvaluation.council_cost_microusd,
                PopiEvaluation.council_metered_votes,
                PopiEvaluation.council_unmetered_votes,
            ).where(
                PopiEvaluation.evaluated_at >= window_start,
                PopiEvaluation.evaluated_at < window_end,
            )
        )
    ).all()

    evaluations_count = len(rows)
    total_votes = 0
    metered_votes = 0
    unmetered_votes = 0
    prompt_tokens = 0
    completion_tokens = 0
    reasoning_tokens = 0
    total_cost_microusd = 0
    cash_cost_microusd = 0

    mode_acc: dict[str, dict[str, int]] = {}
    family_acc: dict[str, dict[str, int]] = {}

    def _bump(
        bucket: dict[str, dict[str, int]],
        key: str,
        *,
        is_metered: bool,
        p_tok: int,
        c_tok: int,
        r_tok: int,
        cost: int,
        cash: int,
    ) -> None:
        entry = bucket.setdefault(
            key,
            {
                "votes": 0,
                "metered_votes": 0,
                "unmetered_votes": 0,
                "prompt_tokens": 0,
                "completion_tokens": 0,
                "reasoning_tokens": 0,
                "total_cost_microusd": 0,
                "cash_cost_microusd": 0,
            },
        )
        entry["votes"] += 1
        if is_metered:
            entry["metered_votes"] += 1
        else:
            entry["unmetered_votes"] += 1
        entry["prompt_tokens"] += p_tok
        entry["completion_tokens"] += c_tok
        entry["reasoning_tokens"] += r_tok
        entry["total_cost_microusd"] += cost
        entry["cash_cost_microusd"] += cash

    for row in rows:
        votes_list = (
            row.council_votes_json if isinstance(row.council_votes_json, list) else []
        )
        eval_mode = row.council_billing_mode
        if not votes_list:
            continue
        for raw_vote in votes_list:
            if not isinstance(raw_vote, dict):
                continue
            total_votes += 1
            v_mode = str(raw_vote.get("billing_mode") or eval_mode or "unclassified")
            v_family = str(raw_vote.get("model_family") or "unknown")
            v_cost_source = raw_vote.get("cost_source")
            raw_cost = raw_vote.get("cost_microusd")
            v_cost = (
                int(raw_cost)
                if isinstance(raw_cost, int)
                and not isinstance(raw_cost, bool)
                and raw_cost >= 0
                else 0
            )
            p_tok = int(raw_vote.get("prompt_tokens") or 0)
            c_tok = int(raw_vote.get("completion_tokens") or 0)
            r_tok = int(raw_vote.get("reasoning_tokens") or 0)

            is_metered = v_cost_source in (
                "provider_usage_cost",
                "rate_card_estimate",
                "included_quota",
                "manual_local",
            ) or (v_cost_source is None and raw_cost is not None)
            if is_metered:
                metered_votes += 1
            else:
                unmetered_votes += 1

            is_non_cash = v_mode == "manual_local" or (
                isinstance(v_cost_source, str)
                and v_cost_source in _NON_CASH_COST_SOURCES
            )
            v_cash = 0 if is_non_cash else v_cost

            prompt_tokens += p_tok
            completion_tokens += c_tok
            reasoning_tokens += r_tok
            total_cost_microusd += v_cost
            cash_cost_microusd += v_cash

            _bump(
                mode_acc,
                v_mode,
                is_metered=is_metered,
                p_tok=p_tok,
                c_tok=c_tok,
                r_tok=r_tok,
                cost=v_cost,
                cash=v_cash,
            )
            _bump(
                family_acc,
                v_family,
                is_metered=is_metered,
                p_tok=p_tok,
                c_tok=c_tok,
                r_tok=r_tok,
                cost=v_cost,
                cash=v_cash,
            )

    by_billing_mode = [
        PopiCouncilBillingModeCost(billing_mode=mode, **vals)
        for mode, vals in sorted(
            mode_acc.items(),
            key=lambda kv: (-kv[1]["cash_cost_microusd"], -kv[1]["votes"], kv[0]),
        )
    ]
    by_model_family = [
        PopiCouncilModelFamilyCost(model_family=fam, **vals)
        for fam, vals in sorted(
            family_acc.items(),
            key=lambda kv: (-kv[1]["cash_cost_microusd"], -kv[1]["votes"], kv[0]),
        )
    ]
    return PopiCouncilCostBreakdown(
        evaluations_count=evaluations_count,
        total_votes=total_votes,
        metered_votes=metered_votes,
        unmetered_votes=unmetered_votes,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        reasoning_tokens=reasoning_tokens,
        total_cost_microusd=total_cost_microusd,
        cash_cost_microusd=cash_cost_microusd,
        by_billing_mode=by_billing_mode,
        by_model_family=by_model_family,
    )


async def _load_cathedral_costs(
    session: AsyncSession,
    *,
    window_start: datetime,
    window_end: datetime,
) -> PopiCathedralCostBreakdown:
    row = (
        await session.execute(
            select(
                func.count(CathedralEvalAttestation.id),
                func.count(CathedralEvalAttestation.id).filter(
                    CathedralEvalAttestation.platform_verdict == "verified"
                ),
                func.count(CathedralEvalAttestation.id).filter(
                    CathedralEvalAttestation.cost_nano_usd.is_(None)
                ),
                func.coalesce(func.sum(CathedralEvalAttestation.cost_nano_usd), 0),
            ).where(
                CathedralEvalAttestation.created_at >= window_start,
                CathedralEvalAttestation.created_at < window_end,
            )
        )
    ).one()
    nano_total = int(row[3] or 0)
    micro_total = int((Decimal(nano_total) / Decimal("1000")).to_integral_value())
    return PopiCathedralCostBreakdown(
        bundles_count=int(row[0] or 0),
        accepted_bundles_count=int(row[1] or 0),
        unmetered_bundles_count=int(row[2] or 0),
        total_cost_microusd=micro_total,
    )


_AGENT_MEDIAN_COST_SQL = """
WITH per_agent AS (
  SELECT g.agent_id,
    COALESCE(
      sum(
        g.cost_microusd + g.embedding_cost_microusd + g.decision_cost_microusd
        + CASE WHEN g.seed_billing_mode = 'platform'
               THEN g.seed_cost_microusd ELSE 0 END
      ), 0
    )::bigint AS cost_microusd
  FROM inference_grants g
  JOIN agents a ON a.agent_id = g.agent_id
  WHERE g.created_at >= :since
    AND a.status IN ('scored', 'live', 'ath_pending_review')
  GROUP BY g.agent_id
)
SELECT COALESCE(
  percentile_disc(0.5) WITHIN GROUP (ORDER BY cost_microusd), 0
)::bigint AS median_cost
FROM per_agent
WHERE cost_microusd > 0
"""

_GENERATOR_MEDIAN_COST_SQL = """
WITH per_round_gen AS (
  SELECT r.round_index,
    COALESCE(
      sum(
        g.cost_microusd + g.embedding_cost_microusd + g.decision_cost_microusd
        + CASE WHEN g.seed_billing_mode = 'platform'
               THEN g.seed_cost_microusd ELSE 0 END
      ), 0
    )::bigint AS round_cost_microusd,
    GREATEST(
      CASE
        WHEN r.columns IS NOT NULL AND jsonb_typeof(r.columns::jsonb) = 'array'
        THEN jsonb_array_length(r.columns::jsonb)
        ELSE 1
      END,
      1
    )::bigint AS col_count
  FROM generator_round_attempts a
  JOIN generator_rounds r ON r.round_index = a.round_index
  JOIN inference_grants g
    ON g.bench_version = r.bench_version
   AND g.agent_id = a.agent_id
   AND g.validator_hotkey = a.validator_hotkey
   AND g.ticket_deadline = a.ticket_deadline
  WHERE g.created_at >= :since
  GROUP BY r.round_index
)
SELECT COALESCE(
  percentile_disc(0.5) WITHIN GROUP (ORDER BY (round_cost_microusd / col_count)),
  0
)::bigint AS median_cost
FROM per_round_gen
WHERE round_cost_microusd > 0
"""


async def _load_deferred_liability(
    session: AsyncSession,
    *,
    now: datetime,
) -> PopiDeferredScoringLiability:
    bench_version = await active_bench_version(session)
    rollout = await admission_rollout_for_active_version(
        session, bench_version=bench_version
    )
    paid_unscored_agents = int(
        await session.scalar(
            select(func.count(func.distinct(Agent.agent_id)))
            .join(EvaluationPayment, EvaluationPayment.agent_id == Agent.agent_id)
            .where(
                Agent.status.in_(_IN_FLIGHT_AGENT_STATUSES),
                *awaiting_scoring_predicates(
                    bench_version=bench_version, now=now, rollout=rollout
                ),
            )
        )
        or 0
    )
    # Generator submissions carry no bench version: an active one is scored by
    # whichever bench is live when it gets a round column.
    paid_unscored_generators = int(
        await session.scalar(
            select(func.count(func.distinct(GeneratorSubmission.submission_id)))
            .join(
                GeneratorSubmissionPayment,
                GeneratorSubmissionPayment.submission_id
                == GeneratorSubmission.submission_id,
            )
            .where(
                GeneratorSubmission.status == "active",
                GeneratorSubmission.round_score.is_(None),
                GeneratorSubmission.copy_held_at.is_(None),
            )
        )
        or 0
    )
    since = now - timedelta(days=_TRAILING_MEDIAN_DAYS)
    agent_median = int(
        await session.scalar(text(_AGENT_MEDIAN_COST_SQL), {"since": since}) or 0
    )
    generator_median = int(
        await session.scalar(text(_GENERATOR_MEDIAN_COST_SQL), {"since": since}) or 0
    )
    est_agent = paid_unscored_agents * agent_median
    est_gen = paid_unscored_generators * generator_median
    return PopiDeferredScoringLiability(
        paid_unscored_agents_count=paid_unscored_agents,
        paid_unscored_generators_count=paid_unscored_generators,
        agent_median_cost_microusd=agent_median,
        generator_median_cost_microusd=generator_median,
        estimated_agent_liability_microusd=est_agent,
        estimated_generator_liability_microusd=est_gen,
        total_estimated_liability_microusd=est_agent + est_gen,
        basis_note=(
            f"Trailing {_TRAILING_MEDIAN_DAYS}d median platform-actual grant cost per "
            "scored agent and per generator round column multiplied by active bench "
            f"v{bench_version} in-flight paid submissions awaiting scoring "
            "(excluding prior-bench/quarantined rows)."
        ),
    )


async def _load_daily_run_rate(
    session: AsyncSession,
    *,
    window_start: datetime,
    window_end: datetime,
    tao_usd: Decimal | None,
) -> PopiDailyRunRate:
    window_hours = max((window_end - window_start).total_seconds() / 3600.0, 1.0 / 60.0)
    scale = 24.0 / window_hours
    _, agent_rao, _, gen_rao, _, readm_rao = await _load_fee_counts_and_rao(
        session, window_start=window_start, window_end=window_end
    )
    total_rao = agent_rao + gen_rao + readm_rao
    hosted = await _load_hosted_inference_costs(
        session,
        window_start=window_start,
        window_end=window_end,
        include_by_purpose=False,
    )
    daily_rao = round(total_rao * scale)
    return PopiDailyRunRate(
        window_start=window_start,
        window_end=window_end,
        window_hours=round(window_hours, 4),
        daily_fees_rao=daily_rao,
        daily_fees_usd_micros=_rao_to_usd_micros(daily_rao, tao_usd),
        daily_hosted_inference_actual_microusd=round(
            hosted.platform_actual_cost_microusd * scale
        ),
        daily_hosted_inference_ledger_microusd=round(
            hosted.ledger_cost_microusd * scale
        ),
    )


async def _load_pre_vs_post_popi(
    session: AsyncSession,
    *,
    popi_enforced_at: datetime | None,
    now: datetime,
    tao_usd: Decimal | None,
) -> PopiPrePostComparison:
    if popi_enforced_at is None or popi_enforced_at >= now:
        return PopiPrePostComparison(available=False)
    pre_start = popi_enforced_at - timedelta(days=_PRE_POPI_BASELINE_DAYS)
    pre = await _load_daily_run_rate(
        session,
        window_start=pre_start,
        window_end=popi_enforced_at,
        tao_usd=tao_usd,
    )
    post = await _load_daily_run_rate(
        session,
        window_start=popi_enforced_at,
        window_end=now,
        tao_usd=tao_usd,
    )
    return PopiPrePostComparison(
        available=True,
        pre_popi=pre,
        post_popi=post,
        daily_fees_pct_change=_pct_change(pre.daily_fees_rao, post.daily_fees_rao),
        daily_hosted_inference_actual_pct_change=_pct_change(
            pre.daily_hosted_inference_actual_microusd,
            post.daily_hosted_inference_actual_microusd,
        ),
        daily_hosted_inference_ledger_pct_change=_pct_change(
            pre.daily_hosted_inference_ledger_microusd,
            post.daily_hosted_inference_ledger_microusd,
        ),
    )


async def _load_popi_context(
    session: AsyncSession,
    *,
    now: datetime,
) -> PopiEmissionsContext:
    settings, _ = await popi_lane.load_settings(session)
    active_receipts = (
        await session.scalars(
            select(PopiReceipt).where(PopiReceipt.revoked_at.is_(None))
        )
    ).all()
    gate_window_start = now - timedelta(days=settings.gate_window_days)
    gate_evals = (
        await session.scalars(
            select(PopiEvaluation).where(
                PopiEvaluation.gate_slice_eligible.is_(True),
                PopiEvaluation.evaluated_at >= gate_window_start,
                PopiEvaluation.superseded_at.is_(None),
            )
        )
    ).all()
    computed = popi_lane.compute_popi_weights(
        receipts=active_receipts,
        gate_evaluations=gate_evals,
        settings=settings,
        as_of=now,
    )
    return PopiEmissionsContext(
        mode=settings.mode,
        effective_burn_bps=computed.effective_burn_bps,
        active_agent_receipts=sum(1 for r in active_receipts if r.track == "agent"),
        active_generator_receipts=sum(
            1 for r in active_receipts if r.track == "generator"
        ),
        active_security_receipts=sum(
            1 for r in active_receipts if r.track == "mac_runner_security"
        ),
        gate_slice_active_submissions=sum(
            r.gate_slice_submissions for r in computed.rows
        ),
        council_loop_enabled=settings.council_loop_enabled,
    )


async def build_popi_economics(
    session: AsyncSession,
    *,
    window: PopiEconomicsWindow = "since_popi_enforce",
    hours: int | None = None,
    since: datetime | None = None,
    until: datetime | None = None,
    override_tao_usd: float | None = None,
    price_oracle: PriceOracle | None = None,
    now: datetime | None = None,
) -> PopiEconomicsSnapshot:
    """Build the authoritative SN118 & PoPI unit-economics report from Postgres."""
    ts = now or datetime.now(UTC)
    popi_enforced_at = await find_popi_enforced_at(session)
    window_start, window_end = resolve_window_bounds(
        window=window,
        now=ts,
        popi_enforced_at=popi_enforced_at,
        hours=hours,
        since=since,
        until=until,
    )
    window_hours = (window_end - window_start).total_seconds() / 3600.0

    tao_usd_dec, tao_usd_source, tao_usd_observed_at = await resolve_tao_usd(
        override_tao_usd=override_tao_usd,
        price_oracle=price_oracle,
        now=ts,
    )

    fee_revenue = await _load_fee_revenue(
        session,
        window_start=window_start,
        window_end=window_end,
        tao_usd=tao_usd_dec,
    )
    hosted_inference = await _load_hosted_inference_costs(
        session,
        window_start=window_start,
        window_end=window_end,
        include_by_purpose=True,
    )
    council_llm = await _load_council_llm_costs(
        session,
        window_start=window_start,
        window_end=window_end,
    )
    cathedral_eval = await _load_cathedral_costs(
        session,
        window_start=window_start,
        window_end=window_end,
    )
    total_var_actual = (
        hosted_inference.platform_actual_cost_microusd
        + council_llm.cash_cost_microusd
        + cathedral_eval.total_cost_microusd
    )
    total_var_ledger = (
        hosted_inference.ledger_cost_microusd
        + council_llm.cash_cost_microusd
        + cathedral_eval.total_cost_microusd
    )
    variable_costs = PopiVariableCostBreakdown(
        hosted_inference=hosted_inference,
        council_llm=council_llm,
        cathedral_eval=cathedral_eval,
        total_variable_cost_actual_microusd=total_var_actual,
        total_variable_cost_ledger_microusd=total_var_ledger,
    )

    net_rev_micros = fee_revenue.net_retained_fees_usd_micros
    var_profit_actual = (
        net_rev_micros - total_var_actual if net_rev_micros is not None else None
    )
    var_profit_ledger = (
        net_rev_micros - total_var_ledger if net_rev_micros is not None else None
    )
    variable_profit = PopiProfitMetrics(
        variable_profit_actual_usd_micros=var_profit_actual,
        variable_margin_actual_bps=_margin_bps(var_profit_actual, net_rev_micros),
        variable_profit_ledger_usd_micros=var_profit_ledger,
        variable_margin_ledger_bps=_margin_bps(var_profit_ledger, net_rev_micros),
    )

    infra_schedule = await load_infra_cost_schedule(session, history_limit=0)
    prorated_infra = (
        round(infra_schedule.monthly_total_usd_micros * window_hours / _HOURS_PER_MONTH)
        if infra_schedule.configured
        else 0
    )
    fixed_infra = PopiFixedInfraCostBreakdown(
        revision=infra_schedule.revision,
        configured=infra_schedule.configured,
        monthly_total_usd_micros=infra_schedule.monthly_total_usd_micros,
        prorated_window_usd_micros=prorated_infra,
        items=infra_schedule.items,
    )

    net_profit_actual = (
        var_profit_actual - prorated_infra if var_profit_actual is not None else None
    )
    net_profit_ledger = (
        var_profit_ledger - prorated_infra if var_profit_ledger is not None else None
    )
    net_profit = PopiNetProfitMetrics(
        excludes_unconfigured_fixed_infra=not infra_schedule.configured,
        net_profit_actual_usd_micros=net_profit_actual,
        net_margin_actual_bps=_margin_bps(net_profit_actual, net_rev_micros),
        net_profit_ledger_usd_micros=net_profit_ledger,
        net_margin_ledger_bps=_margin_bps(net_profit_ledger, net_rev_micros),
    )

    deferred_liability = await _load_deferred_liability(session, now=ts)
    pre_vs_post = await _load_pre_vs_post_popi(
        session,
        popi_enforced_at=popi_enforced_at,
        now=ts,
        tao_usd=tao_usd_dec,
    )
    popi_context = await _load_popi_context(session, now=ts)

    return PopiEconomicsSnapshot(
        window=window,
        window_start=window_start,
        window_end=window_end,
        window_hours=round(window_hours, 4),
        popi_enforced_at=popi_enforced_at,
        tao_usd=float(tao_usd_dec) if tao_usd_dec is not None else None,
        tao_usd_source=tao_usd_source,
        tao_usd_observed_at=tao_usd_observed_at,
        fee_revenue=fee_revenue,
        variable_costs=variable_costs,
        variable_profit=variable_profit,
        fixed_infra=fixed_infra,
        net_profit=net_profit,
        deferred_liability=deferred_liability,
        pre_vs_post_popi=pre_vs_post,
        popi_context=popi_context,
    )
