"""What a bench switch does with uploads that were still waiting for scores.

Once a new bench version activates, no validator scores the old one again. An
upload that never got a fair try on the old bench moves to the new one for free,
up to :data:`BENCH_SWITCH_CARRYOVER_LIMIT` per switch. The others close with a
reason the miner sees, or are listed because the owner needs a credit.

This reads existing scores and never changes them. A carried upload starts a new
quorum on the new bench; its old scores stay on the old one.

A failure counts against an upload only when its named cause is the agent's own
(:func:`~ditto.db.queries.retry_state.is_agent_attributable_failure_detail`).
Everything else (a relay or provider failure, a timeout, no named cause) counts
as possibly ours, as it does for free retries.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Literal, cast, get_args
from uuid import UUID

from sqlalchemy import and_, func, select
from sqlalchemy.orm import aliased

from ditto.api_models.agent_status import AgentStatus
from ditto.api_models.era_change import EraChangeReason
from ditto.api_models.ticket_status import TicketStatus
from ditto.db.models import (
    Agent,
    BenchmarkRollout,
    BenchmarkRolloutCarryover,
    BenchSwitchDecision,
    EvaluationPayment,
    Score,
    UploadCreditGrant,
    ValidatorTicket,
)
from ditto.db.queries.benchmark_admission import (
    activated_rollout_for_version,
    benchmark_admission_predicate,
    validator_queue_admission_predicate,
)
from ditto.db.queries.benchmark_carryover import TERMINALLY_REJECTED_STATUSES
from ditto.db.queries.queue_order import eligible_screened_image_predicate
from ditto.db.queries.retirement import retirement_admission_predicate
from ditto.db.queries.retry_state import (
    HARNESS_KILLED_137_AGENT_REPEATS,
    HARNESS_KILLED_137_DETAIL,
    current_failure_detail,
    is_agent_attributable_failure_detail,
)
from ditto.db.queries.scores import emission_owner_key
from ditto.db.queries.tickets import scoring_retry_ticket
from ditto.screener_policy_state import lease_screening_policy_floor

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

BENCH_SWITCH_CARRYOVER_LIMIT = 25
"""Free moves per switch. Each one costs a full quorum of runs."""

SwitchOutcome = Literal["carried", "closed", "needs_credit"]
SwitchReason = Literal[
    "no_fair_try",
    "agent_failure",
    "replaced_by_newer_upload",
    "carryover_full",
    "cannot_run_on_new_bench",
]


@dataclass(frozen=True)
class SwitchVerdict:
    """What the switch does with one waiting upload."""

    agent_id: UUID
    miner_hotkey: str
    owner_key: str
    score_count: int
    outcome: SwitchOutcome
    reason: SwitchReason


@dataclass(frozen=True)
class UploadIdentity:
    """What an operator needs to act on one upload."""

    agent_name: str
    miner_hotkey: str
    miner_coldkey: str | None
    amount_rao: int | None
    credit_granted: bool


def failed_on_its_own(tickets: Sequence[ValidatorTicket]) -> bool:
    """Whether a run on the closed bench failed for a cause named as the agent's."""
    details = [current_failure_detail(ticket) for ticket in tickets]
    return any(is_agent_attributable_failure_detail(detail) for detail in details) or (
        details.count(HARNESS_KILLED_137_DETAIL) >= HARNESS_KILLED_137_AGENT_REPEATS
    )


async def bench_switch_verdicts(
    session: AsyncSession,
    *,
    rollout: BenchmarkRollout,
    limit: int = BENCH_SWITCH_CARRYOVER_LIMIT,
    without_dataset: Collection[UUID] = (),
) -> list[SwitchVerdict]:
    """Every upload still waiting on ``rollout.from_version``, with its verdict.

    Only uploads that bench version was serving: work stranded by an earlier
    switch is not picked up again. Uploads an operator or the platform already
    removed or retired are already closed and are not listed. The first ``limit``
    uploads with a right to move are carried, most scores first, then oldest.
    ``without_dataset`` names uploads that cannot get a dataset on the new bench,
    so they do not use up a free place.
    """
    payment = aliased(EvaluationPayment)
    owner_key = emission_owner_key(agent=Agent, payment=payment)
    sibling, sibling_payment = aliased(Agent), aliased(EvaluationPayment)
    replaced = (
        select(sibling.agent_id)
        .outerjoin(sibling_payment, sibling_payment.agent_id == sibling.agent_id)
        .where(
            sibling.agent_id != Agent.agent_id,
            sibling.created_at > Agent.created_at,
            sibling.status.not_in(TERMINALLY_REJECTED_STATUSES),
            emission_owner_key(agent=sibling, payment=sibling_payment) == owner_key,
        )
        .correlate(Agent, payment)
        .exists()
    )
    score_count = (
        select(func.count(Score.validator_hotkey))
        .where(
            Score.agent_id == Agent.agent_id,
            Score.bench_version == rollout.from_version,
        )
        .correlate(Agent)
        .scalar_subquery()
    )
    can_run = and_(
        Agent.screening_policy_version
        >= lease_screening_policy_floor(rollout.desired_version),
        eligible_screened_image_predicate(bench_version=rollout.desired_version),
    )
    statement = (
        select(
            Agent.agent_id,
            Agent.miner_hotkey,
            owner_key.label("owner_key"),
            score_count.label("score_count"),
            replaced.label("replaced"),
            func.coalesce(can_run, False).label("can_run"),
        )
        .outerjoin(payment, payment.agent_id == Agent.agent_id)
        .where(
            Agent.status == AgentStatus.EVALUATING,
            Agent.created_at < rollout.created_at,
            ~benchmark_admission_predicate(
                rollout=rollout, bench_version=rollout.desired_version
            ),
            validator_queue_admission_predicate(bench_version=rollout.from_version),
            validator_queue_admission_predicate(bench_version=rollout.desired_version),
            retirement_admission_predicate(bench_version=rollout.from_version),
        )
        .order_by(score_count.desc(), Agent.created_at.asc(), Agent.agent_id.asc())
    )
    source = await activated_rollout_for_version(
        session, bench_version=rollout.from_version
    )
    if source is not None:
        statement = statement.where(
            benchmark_admission_predicate(
                rollout=source, bench_version=rollout.from_version
            )
        )
    rows = (await session.execute(statement)).all()
    if not rows:
        return []
    tickets: dict[UUID, list[ValidatorTicket]] = defaultdict(list)
    for ticket in await session.scalars(
        select(ValidatorTicket).where(
            ValidatorTicket.agent_id.in_([row.agent_id for row in rows]),
            ValidatorTicket.bench_version == rollout.from_version,
            scoring_retry_ticket(),
        )
    ):
        tickets[ticket.agent_id].append(ticket)
    places = limit - int(
        await session.scalar(
            select(func.count())
            .select_from(BenchmarkRolloutCarryover)
            .where(BenchmarkRolloutCarryover.rollout_id == rollout.rollout_id)
        )
        or 0
    )
    verdicts = []
    for row in rows:
        outcome: SwitchOutcome = "closed"
        reason: SwitchReason
        if failed_on_its_own(tickets[row.agent_id]):
            reason = "agent_failure"
        elif row.replaced:
            reason = "replaced_by_newer_upload"
        elif not row.can_run or row.agent_id in without_dataset:
            outcome, reason = "needs_credit", "cannot_run_on_new_bench"
        elif places <= 0:
            outcome, reason = "needs_credit", "carryover_full"
        else:
            outcome, reason = "carried", "no_fair_try"
            places -= 1
        verdicts.append(
            SwitchVerdict(
                agent_id=row.agent_id,
                miner_hotkey=row.miner_hotkey,
                owner_key=row.owner_key,
                score_count=int(row.score_count),
                outcome=outcome,
                reason=reason,
            )
        )
    return verdicts


async def closed_bench_still_running(
    session: AsyncSession, *, rollout: BenchmarkRollout, now: datetime
) -> bool:
    """Whether a validator still holds a scoring lease on the closed bench."""
    return bool(
        await session.scalar(
            select(
                select(ValidatorTicket.agent_id)
                .join(Agent, Agent.agent_id == ValidatorTicket.agent_id)
                .where(
                    Agent.status == AgentStatus.EVALUATING,
                    ValidatorTicket.bench_version == rollout.from_version,
                    ValidatorTicket.status == TicketStatus.ISSUED,
                    ValidatorTicket.deadline > now,
                    scoring_retry_ticket(),
                )
                .exists()
            )
        )
    )


async def upload_identities(
    session: AsyncSession, *, agent_ids: Sequence[UUID]
) -> dict[UUID, UploadIdentity]:
    """Owner, fee and credit state of these uploads."""
    if not agent_ids:
        return {}
    rows = await session.execute(
        select(
            Agent.agent_id,
            Agent.name,
            Agent.miner_hotkey,
            EvaluationPayment.miner_coldkey,
            EvaluationPayment.amount_rao,
            UploadCreditGrant.original_agent_id.is_not(None),
        )
        .outerjoin(EvaluationPayment, EvaluationPayment.agent_id == Agent.agent_id)
        .outerjoin(
            UploadCreditGrant, UploadCreditGrant.original_agent_id == Agent.agent_id
        )
        .where(Agent.agent_id.in_(list(agent_ids)))
    )
    return {
        agent_id: UploadIdentity(name, hotkey, coldkey, amount_rao, bool(credited))
        for agent_id, name, hotkey, coldkey, amount_rao, credited in rows.tuples()
    }


async def stored_verdicts(
    session: AsyncSession, *, rollout_id: UUID
) -> list[SwitchVerdict]:
    """What one settled switch decided."""
    rows = await session.execute(
        select(BenchSwitchDecision, Agent.miner_hotkey)
        .join(Agent, Agent.agent_id == BenchSwitchDecision.agent_id)
        .where(BenchSwitchDecision.rollout_id == rollout_id)
        .order_by(BenchSwitchDecision.score_count.desc(), Agent.created_at)
    )
    return [
        SwitchVerdict(
            agent_id=row.agent_id,
            miner_hotkey=miner_hotkey,
            owner_key=row.owner_key,
            score_count=row.score_count,
            outcome=cast(SwitchOutcome, row.outcome),
            reason=cast(SwitchReason, row.reason),
        )
        for row, miner_hotkey in rows.tuples()
    ]


async def switch_closure_reasons(
    session: AsyncSession, *, agent_ids: Sequence[UUID], bench_version: int
) -> dict[UUID, EraChangeReason]:
    """Why the switch to ``bench_version`` did not carry these uploads.

    A row whose owner already got the credit is left out: it reads as an ordinary
    closed row again, and the next step is to upload.
    """
    if not agent_ids:
        return {}
    rows = await session.execute(
        select(BenchSwitchDecision.agent_id, BenchSwitchDecision.reason)
        .join(
            BenchmarkRollout,
            BenchmarkRollout.rollout_id == BenchSwitchDecision.rollout_id,
        )
        .outerjoin(
            UploadCreditGrant,
            and_(
                UploadCreditGrant.original_agent_id == BenchSwitchDecision.agent_id,
                BenchSwitchDecision.outcome == "needs_credit",
            ),
        )
        .where(
            BenchSwitchDecision.agent_id.in_(list(agent_ids)),
            BenchmarkRollout.desired_version == bench_version,
            UploadCreditGrant.original_agent_id.is_(None),
        )
    )
    return {
        agent_id: cast(EraChangeReason, reason)
        for agent_id, reason in rows.tuples()
        if reason in get_args(EraChangeReason)
    }
