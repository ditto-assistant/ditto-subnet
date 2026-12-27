"""Per-validator run health against peers on the same agents (ditto-subnet#2921).

A validator can heartbeat ``healthy`` and ``serving`` while it runs every
benchmark about twice as slowly as its peers and drops a quarter of its leases
in ``/seed``. Its host metrics look fine and its scorer answers probes, so no
heartbeat signal catches that. What does catch it is the platform's own record
of how its leases ended, compared with the other validators that ran the same
submissions.

Read-only telemetry for the Backroom capacity view: nothing here feeds dispatch,
claim eligibility or scoring.

Sources, both on the active benchmark and inside one bounded window:

* **Run time.** A ``scored`` canonical-quorum ticket and the score it produced,
  from ticket issue (``validator_tickets.issued_at``) to the score write
  (``scores.updated_at``). A score write outside the lease's own
  ``[issued_at, deadline]`` is not that lease's result and is dropped rather
  than guessed at. Each run is divided by the median run of the *other*
  validators on the same agent, so a heavy submission is compared with itself
  and never makes its validator look slow.
* **Dropped leases.** A canonical-quorum ticket left ``expired`` whose agent at
  least one other validator scored: the agent can be run, so the drop belongs
  to the host or the fleet. Fleet causes the platform itself names (a provider
  outage park, a saturated relay lane) and verdicts the agent owns (its own
  OOM, an exhausted allowance) are excluded. ``seed_deadline_exceeded`` is the
  scorer's name for a run stopped in ``starting_harness`` by its ``/seed``
  deadline (#2922), counted separately.

A ticket row keeps only its latest lease, so a drop that a later lease on the
same validator recovered is not counted: the figures understate, never inflate.
"""

from __future__ import annotations

import statistics
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Literal
from uuid import UUID

from sqlalchemy import and_, case, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from ditto.api_models.ticket_status import TicketPurpose, TicketStatus
from ditto.db.models import Score, ValidatorTicket
from ditto.db.queries.retry_state import (
    ADMISSION_DETAIL_PREFIX,
    is_agent_attributable_failure_detail,
)

RUN_HEALTH_WINDOW = timedelta(hours=48)
"""How far back run health looks: long enough for a validator on a three-way
quorum to collect a sample, short enough that a fixed host clears in two days."""

MIN_SHARED_AGENT_RUNS = 5
"""Runs with a peer on the same agent needed before the ratio is published.

Below it ``median_peer_run_ratio`` is null, so one slow submission can never
flag a host."""

SLOW_RUN_RATIO = 1.75
"""Median own-run / peer-median ratio at which ``slow_runs`` is raised. The
issue's host ran at 2.04x; ordinary validator spread stays well under 1.5x."""

MIN_PEER_SCORED_EXPIRIES = 3
"""Dropped leases needed before ``peer_scored_expiries`` is considered."""

DROP_RATE_THRESHOLD = 0.2
"""Share of counted leases dropped at which ``peer_scored_expiries`` is raised
(the issue's host dropped 5 of 19)."""

MIN_SEED_DEADLINE_EXPIRIES = 2
"""``seed_deadline_exceeded`` drops that make ``seed_deadline_expiries``: one is
an incident, two in the window is a pattern."""

SEED_DEADLINE_EXCEEDED = "seed_deadline_exceeded"

RunHealthReason = Literal["slow_runs", "peer_scored_expiries", "seed_deadline_expiries"]

# Fleet causes the platform itself names on an expired ticket, and the one
# agent verdict retry_state does not own. Agent-owned verdicts (a spent
# allowance, its own OOM, a refused request) come from
# :func:`is_agent_attributable_failure_detail`, so the taxonomy has one home.
# Relay causes are stored either bare or as ``{code}:{cause}``; both spellings
# are matched on the cause.
_NOT_HOST_CAUSES = frozenset(
    {
        "provider_outage_parked",
        "inference_lane_saturated",
        "provider_recovery_exhausted",
        "grant_decline_evidence_mismatch",
        "budget_evidence_absent",
        # The platform-hosted embedding route failed or could not prove delivery.
        "embedding_provider_unavailable",
        # The platform never finished proving the route disposition.
        "route_proof_unavailable",
        "harness_oom_grace",
    }
)


def _cause(failure_detail: str) -> str:
    """The cause half of a ``{code}:{cause}`` detail, or the bare detail."""
    return failure_detail.split(":", 1)[-1]


def counts_against_host(failure_detail: str | None) -> bool:
    """Whether a dropped lease's recorded cause can be the validator host's."""
    if failure_detail is None:
        return True
    if is_agent_attributable_failure_detail(failure_detail):
        return False
    if failure_detail.startswith(ADMISSION_DETAIL_PREFIX):
        # The relay refused a request before reservation. retry_state owns the
        # miner half of that taxonomy; the rest (stale_session,
        # grant_not_servable, grant_rate_denied, platform_capacity,
        # provider_failure) is the platform's own refusal. Neither is the host.
        return False
    return (
        failure_detail not in _NOT_HOST_CAUSES
        and _cause(failure_detail) not in _NOT_HOST_CAUSES
    )


@dataclass(frozen=True)
class ScoredRun:
    validator_hotkey: str
    agent_id: UUID
    seconds: float


@dataclass(frozen=True)
class DroppedLease:
    validator_hotkey: str
    agent_id: UUID
    failure_detail: str | None


@dataclass(frozen=True)
class ValidatorRunHealthRow:
    scored_runs: int
    shared_agent_runs: int
    median_run_seconds: float | None
    median_peer_run_ratio: float | None
    dropped_leases: int
    seed_deadline_expiries: int
    reasons: list[RunHealthReason] = field(default_factory=list)

    @property
    def drop_rate(self) -> float | None:
        attempts = self.scored_runs + self.dropped_leases
        return round(self.dropped_leases / attempts, 4) if attempts else None


def summarize_run_health(
    runs: list[ScoredRun], drops: list[DroppedLease]
) -> dict[str, ValidatorRunHealthRow]:
    """Fold scored runs and dropped leases into one row per validator.

    Pure, so the thresholds are tested without a database.
    """
    by_agent: dict[UUID, list[ScoredRun]] = defaultdict(list)
    for run in runs:
        by_agent[run.agent_id].append(run)
    own: dict[str, list[float]] = defaultdict(list)
    ratios: dict[str, list[float]] = defaultdict(list)
    for run in runs:
        own[run.validator_hotkey].append(run.seconds)
        peers = [
            peer.seconds
            for peer in by_agent[run.agent_id]
            if peer.validator_hotkey != run.validator_hotkey
        ]
        peer_median = statistics.median(peers) if peers else 0.0
        if peer_median > 0:
            ratios[run.validator_hotkey].append(run.seconds / peer_median)
    dropped: dict[str, int] = defaultdict(int)
    seed_stalls: dict[str, int] = defaultdict(int)
    for drop in drops:
        if not counts_against_host(drop.failure_detail):
            continue
        dropped[drop.validator_hotkey] += 1
        if _cause(drop.failure_detail or "") == SEED_DEADLINE_EXCEEDED:
            seed_stalls[drop.validator_hotkey] += 1

    out: dict[str, ValidatorRunHealthRow] = {}
    for hotkey in sorted(set(own) | set(dropped)):
        shared = ratios.get(hotkey, [])
        ratio = (
            round(statistics.median(shared), 3)
            if len(shared) >= MIN_SHARED_AGENT_RUNS
            else None
        )
        scored = len(own.get(hotkey, []))
        drops_here = dropped.get(hotkey, 0)
        seed_here = seed_stalls.get(hotkey, 0)
        reasons: list[RunHealthReason] = []
        if ratio is not None and ratio >= SLOW_RUN_RATIO:
            reasons.append("slow_runs")
        if (
            drops_here >= MIN_PEER_SCORED_EXPIRIES
            and drops_here / (scored + drops_here) >= DROP_RATE_THRESHOLD
        ):
            reasons.append("peer_scored_expiries")
        if seed_here >= MIN_SEED_DEADLINE_EXPIRIES:
            reasons.append("seed_deadline_expiries")
        out[hotkey] = ValidatorRunHealthRow(
            scored_runs=scored,
            shared_agent_runs=len(shared),
            median_run_seconds=(
                round(statistics.median(own[hotkey]), 1) if scored else None
            ),
            median_peer_run_ratio=ratio,
            dropped_leases=drops_here,
            seed_deadline_expiries=seed_here,
            reasons=reasons,
        )
    return out


async def load_validator_run_health(
    session: AsyncSession,
    *,
    bench_version: int,
    now: datetime,
    window: timedelta = RUN_HEALTH_WINDOW,
) -> dict[str, ValidatorRunHealthRow]:
    """Run health for every validator with a counted lease in the window."""
    since = now - window
    ticket = ValidatorTicket
    run_rows = await session.execute(
        select(
            ticket.validator_hotkey,
            ticket.agent_id,
            func.extract("epoch", Score.updated_at - ticket.issued_at).label("seconds"),
        )
        .join(
            Score,
            and_(
                Score.agent_id == ticket.agent_id,
                Score.bench_version == ticket.bench_version,
                Score.validator_hotkey == ticket.validator_hotkey,
            ),
        )
        .where(
            ticket.bench_version == bench_version,
            ticket.status == TicketStatus.SCORED,
            ticket.purpose == TicketPurpose.CANONICAL_QUORUM,
            Score.updated_at >= since,
            Score.updated_at <= now,
            Score.updated_at >= ticket.issued_at,
            Score.updated_at <= ticket.deadline,
        )
    )
    runs = [
        ScoredRun(row.validator_hotkey, row.agent_id, float(row.seconds))
        for row in run_rows
    ]

    peer = aliased(ValidatorTicket)
    # Reissue keeps the previous attempt's report, and a silent expiry does not
    # replace it. A report older than this lease is not this lease's: date the
    # drop by its own deadline and leave the cause unknown, as
    # ``retry_state.current_failure_detail`` reads it.
    fresh_report = and_(
        ticket.failed_at.is_not(None), ticket.failed_at >= ticket.issued_at
    )
    ended_at = case((fresh_report, ticket.failed_at), else_=ticket.deadline)
    detail = case((fresh_report, ticket.failure_detail), else_=None)
    drop_rows = await session.execute(
        select(
            ticket.validator_hotkey, ticket.agent_id, detail.label("failure_detail")
        ).where(
            ticket.bench_version == bench_version,
            ticket.status == TicketStatus.EXPIRED,
            ticket.purpose == TicketPurpose.CANONICAL_QUORUM,
            ended_at >= since,
            ended_at <= now,
            select(peer.agent_id)
            .where(
                peer.agent_id == ticket.agent_id,
                peer.bench_version == ticket.bench_version,
                peer.validator_hotkey != ticket.validator_hotkey,
                peer.status == TicketStatus.SCORED,
            )
            .exists(),
        )
    )
    drops = [
        DroppedLease(row.validator_hotkey, row.agent_id, row.failure_detail)
        for row in drop_rows
    ]
    return summarize_run_health(runs, drops)
