"""Mutations + reads against the ``validator_tickets`` table (the k=3 pool).

A submission (agent) is scored by at most :data:`SCORING_QUORUM` validators. A
ticket is issued on demand to a validator that does not already hold one for the
agent, expires if unscored by its deadline (freeing the slot), and is marked
``scored`` when the validator posts a valid score in time.

Issuance locks the candidate agent row and then recounts its occupied slots in a
fresh statement. Concurrent platform replicas therefore serialize allocation
for a given agent and cannot over-issue a fourth slot. The ``(agent_id,
validator_hotkey)`` primary key separately guarantees a validator can hold only
one ticket per agent. A partial unique index plus a per-validator transaction
lock guarantees one validator cannot hold two live assignments across agents.
"""

from __future__ import annotations

import logging
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Literal
from uuid import UUID

from sqlalchemy import and_, func, or_, select, text, tuple_

from ditto.api_models.agent_status import AgentStatus
from ditto.api_models.benchmark_contract import benchmark_contract
from ditto.api_models.ticket_status import (
    DIAGNOSTIC_LEASE_PURPOSES,
    TicketPurpose,
    TicketStatus,
)
from ditto.db.builtin_oracle import BUILTIN_ORACLE_AGENT_ID
from ditto.db.models import (
    Agent,
    InferenceGrant,
    ValidatorTicket,
)
from ditto.db.queries.audit import (
    EVENT_SCORE_RETEST_REQUESTED,
    get_latest_score_retest_event,
)
from ditto.db.queries.benchmark_admission import (
    activated_rollout_for_version,
    benchmark_admission_predicate,
)
from ditto.db.queries.benchmark_rollout import MIN_SCOREABLE_BENCH_VERSION
from ditto.db.queries.dueling_season_window import (
    DeferredDuelingSlice,
    dueling_head_slice_status,
    dueling_slice_states_for_agents,
)
from ditto.db.queries.lease_liveness import maybe_force_expire_lease
from ditto.db.queries.queue_order import (
    EMISSION_CONTENDER_COUNT,
    MIN_OWNER_CONCURRENT_SUBMISSION_LIMIT,
    OWNER_CONCURRENT_SUBMISSION_LIMIT_DEFAULT,
    PROVISIONAL_CONTENDER_LANE_SIZE,
    SIMILARITY_CONCURRENT_SUBMISSION_LIMIT_DEFAULT,
    eligible_screened_image_predicate,
    owner_capacity_gate,
    owner_live_lease_agent_ids,
    queue_candidate_predicate,
    queue_order_terms,
    queue_score_season_scope,
    quorum_capable_validator_hotkeys,
    resolve_fifo_start_at,
    resolve_owner_linkage,
    selected_owner_agent_id,
)
from ditto.db.queries.score_ranking import (
    dedupe_owner_rows,
    resolve_ranking_scores,
)
from ditto.db.queries.scores import (
    SCORING_QUORUM,
    LedgerRow,
    list_eligible_ledger,
)
from ditto.db.queries.similarity_budget import (
    SubmissionSketch,
    live_lease_sketches,
    load_submission_sketches,
)
from ditto.db.queries.similarity_grouping import (
    SimilarityBudgetPolicy,
    SimilarityMatch,
    similar_submissions,
)
from ditto.db.queries.validator_slot_occupancy import (
    live_v9_confirmation_slot_ticket,
    lock_validator_slot,
)
from ditto_screening_protocol.dueling import is_dueling_bench_version

if TYPE_CHECKING:
    from sqlalchemy import ColumnElement, Select
    from sqlalchemy.ext.asyncio import AsyncSession

    from ditto.api_server.config import EfficiencyBonusConfig

logger = logging.getLogger(__name__)


def _as_utc(dt: datetime) -> datetime:
    """Coerce a DB-read datetime to UTC-aware. The SQLite test path round-trips
    timestamps tz-naive; Postgres preserves the zone. Keeps ``deadline``
    comparisons from mixing naive and aware datetimes."""
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)


# Statuses that occupy a slot: an issued (live) or already-scored ticket. An
# expired ticket does not count, so its slot re-opens.
_LIVE_TICKET_STATUSES = (TicketStatus.ISSUED, TicketStatus.SCORED)

# Every validator gets one initial attempt. A failed attempt is terminal until
# an audited operator action grants another one; infrastructure classification
# remains evidence, never automatic retry authority.
RETRY_COOLDOWN = timedelta(hours=6)
MAX_ATTEMPTS_PER_VERSION = 1


def ticket_attempt_cap(ticket: ValidatorTicket) -> int:
    """Total leases a validator may spend on this agent+version.

    The base per-version budget plus audited operator grants. Historical
    ``infra_retry_grants`` remain in the ledger as evidence but deliberately no
    longer authorize work: after the no-automatic-retry policy activates, even
    an old unused infrastructure grant must not wake up by itself.
    """
    return MAX_ATTEMPTS_PER_VERSION + ticket.manual_retry_grants


def ticket_retry_budget_spent(ticket: ValidatorTicket) -> bool:
    """Whether an expired lease has no ordinary or parked reissue left."""
    return (
        ticket.purpose not in DIAGNOSTIC_LEASE_PURPOSES
        and ticket.provider_outage_epoch is None
        and ticket.attempt_count >= ticket_attempt_cap(ticket)
    )


def retry_budget_spent() -> ColumnElement[bool]:
    """SQL twin of :func:`ticket_attempt_cap`, as a ``ValidatorTicket`` predicate.

    True when this lease has burned every attempt it will ever get, so no
    amount of waiting brings the validator back to this agent. The Python and
    SQL forms must describe the same budget, so both live here and every
    surface -- issuance, the completion-first head check, the desired-era
    backlog gate, owner reachability -- spells the sum exactly once.
    """
    return and_(
        ValidatorTicket.purpose.not_in(DIAGNOSTIC_LEASE_PURPOSES),
        ValidatorTicket.provider_outage_epoch.is_(None),
        ValidatorTicket.attempt_count
        >= (MAX_ATTEMPTS_PER_VERSION + ValidatorTicket.manual_retry_grants),
    )


# Generator-round leases share the canonical ``(agent, version, validator)``
# row but are never scoring work. ``attempt_count`` counts only scoring leases:
# a round lease never increments it, and a row a round lease created starts at
# zero. So a zero-attempt row is one no scoring lane has ever leased, and it
# must read exactly like a missing row to every retry and quorum surface.
#
# Unlike a benchmark canary, a round may also lease a row that already carries
# canonical history. That history (its real attempt count, grants and parked
# outage resume) is left intact and keeps counting; only the round lease
# itself is excluded.


def is_round_only_ticket(ticket: ValidatorTicket) -> bool:
    """A row only generator-round leases have used: no scoring history."""
    return ticket.purpose == TicketPurpose.GENERATOR_ROUND and ticket.attempt_count == 0


def counts_toward_scoring_retry(ticket: ValidatorTicket) -> bool:
    """Whether this row belongs in canonical scoring retry accounting.

    Benchmark canaries never do. A live generator-round lease is not scoring
    work, and a round-only row has no scoring history to account for. A
    finished round lease on a row with prior scoring history still counts,
    because that history is the canonical one.
    """
    if ticket.purpose in DIAGNOSTIC_LEASE_PURPOSES:
        return False
    if ticket.purpose == TicketPurpose.GENERATOR_ROUND:
        return ticket.status != TicketStatus.ISSUED and ticket.attempt_count > 0
    return True


def generator_round_free_ticket() -> ColumnElement[bool]:
    """Rows that hold no scoring evidence because of generator rounds.

    False for a live generator-round lease and for a round-only row; true for
    everything else, including canaries (callers exclude those on their own
    terms) and a finished round lease on a row with prior scoring history.
    """
    return or_(
        ValidatorTicket.purpose != TicketPurpose.GENERATOR_ROUND,
        and_(
            ValidatorTicket.status != TicketStatus.ISSUED,
            ValidatorTicket.attempt_count > 0,
        ),
    )


def scoring_retry_ticket() -> ColumnElement[bool]:
    """SQL twin of :func:`counts_toward_scoring_retry`."""
    return and_(
        ValidatorTicket.purpose.not_in(DIAGNOSTIC_LEASE_PURPOSES),
        generator_round_free_ticket(),
    )


# Lanes that pin a dataset of their own on the shared (agent, version,
# validator) row instead of the validator-identity seed a scoring lease uses.
_FOREIGN_DATASET_PIN_PURPOSES = frozenset(
    {TicketPurpose.GENERATOR_ROUND, TicketPurpose.CONTINUAL_RETEST}
)


def release_foreign_dataset_pin(ticket: ValidatorTicket) -> None:
    """Drop another lane's dataset pin before a scoring lane reuses a row.

    A generator round pins the round's dataset, and a continual retest pins
    its shared wave seed, on the same row a canonical score uses (the retest
    row closes ``scored`` still holding that seed). A scoring lease re-derives
    its seed from the agent's dataset block and this validator's identity at
    job time, so clearing the pin restores exactly the one the prior scoring
    lease held. Without this, the job is refused on every poll because its
    seed does not match the validator identity. No-op for any other purpose.
    """
    if ticket.purpose not in _FOREIGN_DATASET_PIN_PURPOSES:
        return
    ticket.seed = None
    ticket.dataset_sha256 = None
    ticket.seed_block = None
    ticket.seed_block_hash = None


def finish_generator_round_ticket(ticket: ValidatorTicket) -> None:
    """Close a generator-round lease without leaving scoring evidence behind.

    A round-only row closes ``expired`` with no cooldown, so it occupies no
    quorum slot and blocks no later scoring lease: it reads as no row at all. A
    row with prior scoring history closes ``scored`` as it always has, which
    keeps that validator off a canonical reissue it was already barred from.
    Never touches ``attempt_count``, grants, or failure evidence.
    """
    ticket.status = (
        TicketStatus.EXPIRED if ticket.attempt_count == 0 else TicketStatus.SCORED
    )
    ticket.retry_after = None


# ``EMISSION_CONTENDER_COUNT`` and ``PROVISIONAL_CONTENDER_LANE_SIZE`` now live
# beside the ordering they parameterize, in
# :mod:`ditto.db.queries.queue_order`, and are re-exported here for the callers
# that already import them from this module.


@dataclass(frozen=True)
class ScoreFloor:
    """One queue floor: the number, and the ledger row it was cut from."""

    row: LedgerRow
    score: float
    """The holder's ``official_composite`` -- the number the board ranks it on,
    which is not in general the raw quorum median on :attr:`row`."""


def score_priority_floor_rows_from_resolved_ledger(
    rows: Sequence[LedgerRow],
    *,
    scores: Mapping[UUID, float],
) -> tuple[ScoreFloor | None, ScoreFloor | None]:
    """Cut both queue floors from one already-resolved ledger snapshot.

    Public views that already need the canonical ranking can share that exact
    population and score map instead of re-reading and re-resolving the whole
    ledger solely to name its fifth-place row.  Keeping the cut here preserves
    the queue's owner reduction, exact-tie order, efficiency secondary scores,
    and sparse-era behavior at that shared boundary.
    """
    eligible = [row for row in rows if row.eligible]
    if len(eligible) < EMISSION_CONTENDER_COUNT:
        return None, None
    ranked = dedupe_owner_rows(eligible, scores=scores)

    def floor_at(position: int) -> ScoreFloor | None:
        if len(ranked) < position:
            return None
        row = ranked[position - 1]
        return ScoreFloor(row=row, score=scores.get(row.agent_id, row.composite))

    return floor_at(EMISSION_CONTENDER_COUNT), floor_at(PROVISIONAL_CONTENDER_LANE_SIZE)


async def get_score_priority_floor_rows(
    session: AsyncSession,
    *,
    bench_version: int | None = None,
    efficiency_config: EfficiencyBonusConfig | None = None,
    now: datetime | None = None,
    active_version: int | None = None,
) -> tuple[ScoreFloor | None, ScoreFloor | None]:
    """Return the fifth- and tenth-place floors with the rows that hold them.

    Both floors are cut in the canonical order
    (:func:`ditto.score_order.rank_submissions`) on the canonical
    score (``official_composite``, the continual-mean estimator), which is the
    same order and the same number the public board's ``rank`` and the
    validator's weight fold read. The floors used to be cut on the raw
    ``composite`` the ledger read happens to return, so "fifth place" named two
    different agents depending on which surface you asked -- and, worse, the
    gate the floor drives claims a submission "cannot reach the emission set"
    while emission-set membership is decided by ``official_composite``.

    The floats alone are still not checkable by a miner, so these return the
    rows: any message that quotes a floor must be able to name the row it came
    from.

    Returns ``(continuation_row, provisional_row)``, each ``None`` when the era
    has fewer eligible agents than the position needs.
    """
    # Scalars only. This read is on the hot allocator path -- every ordinary
    # idle-slot claim reaches it -- and it consumes nothing but ranking fields:
    # neither rank_submissions nor resolve_ranking_scores looks at telemetry,
    # and the one caller that keeps a floor ROW reads only `row.agent_id` to
    # name the holder. Hydrating `details` here detoasted and decoded the full
    # per-case audit blob for every eligible row on every claim (~22KB/row over
    # ~1.2k rows on bench v8) and then discarded it, which is user CPU burned on
    # the single API worker's event loop. `include_fingerprints=False` was
    # already set for exactly this reason; `include_details=False` is its pair.
    eligible = [
        row
        for row in await list_eligible_ledger(
            session,
            include_fingerprints=False,
            include_details=False,
            bench_version=bench_version,
            # The caller resolves the official score once below.  This bulk
            # read keeps every owner candidate, so asking the ledger to resolve
            # the same continual fold first only repeats settings and fleet
            # reads without changing the population.
            owner_score="canonical",
            dedupe_owners=False,
            active_version=active_version,
        )
        if row.eligible
    ]
    # Nothing below rank five can move either floor, so an era still filling up
    # never pays for the continual-mean reads.
    if len(eligible) < EMISSION_CONTENDER_COUNT:
        return None, None
    official = await resolve_ranking_scores(
        session,
        rows=eligible,
        bench_version=bench_version,
        efficiency_config=efficiency_config,
        now=now,
        active_version=active_version,
    )
    return score_priority_floor_rows_from_resolved_ledger(eligible, scores=official)


async def get_score_priority_floors(
    session: AsyncSession,
    *,
    bench_version: int | None = None,
    efficiency_config: EfficiencyBonusConfig | None = None,
    now: datetime | None = None,
    active_version: int | None = None,
) -> tuple[float | None, float | None]:
    """Return finalized fifth-place and tenth-place floors for one benchmark era.

    The floats are the holders' ``official_composite`` -- the number the board
    ranks them on -- not the raw quorum median stored on the ledger row.
    """
    continuation, provisional = await get_score_priority_floor_rows(
        session,
        bench_version=bench_version,
        efficiency_config=efficiency_config,
        now=now,
        active_version=active_version,
    )
    return (
        continuation.score if continuation is not None else None,
        provisional.score if provisional is not None else None,
    )


async def get_score_continuation_floor_row(
    session: AsyncSession,
    *,
    bench_version: int | None = None,
    efficiency_config: EfficiencyBonusConfig | None = None,
    now: datetime | None = None,
    active_version: int | None = None,
) -> ScoreFloor | None:
    """Return the fifth-place continuation floor and the row that holds it.

    Same selection as :func:`get_score_continuation_floor`, kept as one call so
    the quoted number and the agent it belongs to can never come from two
    separate reads of a moving ledger.
    """
    continuation, _ = await get_score_priority_floor_rows(
        session,
        bench_version=bench_version,
        efficiency_config=efficiency_config,
        now=now,
        active_version=active_version,
    )
    return continuation


async def get_score_continuation_floor(
    session: AsyncSession,
    *,
    bench_version: int | None = None,
    efficiency_config: EfficiencyBonusConfig | None = None,
    now: datetime | None = None,
) -> float | None:
    """Return the finalized fifth-place score for one benchmark era, if five exist.

    The ledger is already best-agent-per-miner and ordered by the same
    eligibility, composite, age, and UUID rules used for emissions. Provisional
    rows remain visible in that ledger, so filter them before selecting fifth.

    ``bench_version`` pins the era the floor is drawn from. Composites are only
    comparable within one benchmark version, so a floor must never be blended
    across versions: left unset, :func:`list_eligible_ledger` pools the
    canonical version together with an open rollout's desired version, and the
    resulting fifth place belongs to no single era. Callers that compare a
    version-scoped composite against this floor must pass that same version.
    Returns ``None`` when the era does not yet have five eligible agents, which
    correctly disables the floor for a benchmark version still filling up.

    The cut is by ``official_composite`` in the canonical order, so this IS the
    score of the row the public board shows at ``rank: 5`` among finalized
    entries. That is deliberate: the gate this floor drives says a submission
    "cannot reach the emission set", and emission-set membership is decided by
    ``official_composite`` in :func:`ditto.api_server.koth.project_koth`. Cutting
    the floor on the raw quorum median instead was gating on a number nothing
    downstream ranks by. Use :func:`get_score_continuation_floor_row` when the
    number has to be attributed to an agent a miner can look up.
    """
    continuation, _ = await get_score_priority_floors(
        session,
        bench_version=bench_version,
        efficiency_config=efficiency_config,
        now=now,
    )
    return continuation


async def get_provisional_contender_floor(
    session: AsyncSession,
    *,
    bench_version: int | None = None,
    efficiency_config: EfficiencyBonusConfig | None = None,
    now: datetime | None = None,
) -> float | None:
    """Return the finalized tenth-place score for provisional fast-lane admission.

    A provisional submission is only a likely top-ten contender when its first
    accepted score reaches the current finalized top ten.  Ranking the ten best
    provisional rows against one another is not sufficient: when the whole
    provisional pool is weak, that interpretation starves untouched submissions
    without advancing a plausible leaderboard contender.

    ``None`` means fewer than ten finalized owners exist in this benchmark era,
    so there is not yet a meaningful top-ten boundary and the bounded lane keeps
    its bootstrap behavior.
    """
    _, provisional = await get_score_priority_floors(
        session,
        bench_version=bench_version,
        efficiency_config=efficiency_config,
        now=now,
    )
    return provisional


async def expire_overdue_tickets(session: AsyncSession, *, now: datetime) -> int:
    """Flip every overdue ``issued`` ticket to ``expired``; return the count.

    Frees the slots of validators that took a ticket and never scored in time,
    so another validator can pick the agent up. Runs inside the caller's
    transaction. Idempotent: a second call over the same window flips nothing.
    """
    overdue = (
        (
            await session.execute(
                select(ValidatorTicket).where(
                    ValidatorTicket.status == TicketStatus.ISSUED,
                    ValidatorTicket.deadline <= now,
                )
            )
        )
        .scalars()
        .all()
    )
    for ticket in overdue:
        if ticket.purpose == TicketPurpose.GENERATOR_ROUND:
            # A round run is not a scoring attempt, so its lapse starts no
            # scoring cooldown on the shared row.
            ticket.status = TicketStatus.EXPIRED
            ticket.retry_after = None
            continue
        ticket.status = TicketStatus.EXPIRED
        # Cooldown begins at the lease deadline, not whenever a later sweep
        # happens to notice it.
        ticket.retry_after = (
            None
            if ticket.purpose in DIAGNOSTIC_LEASE_PURPOSES
            else _as_utc(ticket.deadline) + RETRY_COOLDOWN
        )
    return len(overdue)


async def live_ticket_for_agent_on_validator(
    session: AsyncSession,
    *,
    agent_id: UUID,
    validator_hotkey: str,
    now: datetime,
    other_than_bench_version: int | None = None,
) -> ValidatorTicket | None:
    """A live lease this validator already holds on this agent, at any version.

    Ticket identity is ``(agent, bench_version, validator)``, so two lanes at
    different versions (a v13 generator round and a v14 rollout or canary
    lease) could both be live for one agent on one validator. The validator's
    ``GET /agent/{id}/artifact`` names only the agent, so it would get either
    lease's version and refuse the other run as a version mismatch. Every
    issuer calls this under the agent row lock and leases nothing while one
    exists.
    """
    statement = select(ValidatorTicket).where(
        ValidatorTicket.agent_id == agent_id,
        ValidatorTicket.validator_hotkey == validator_hotkey,
        ValidatorTicket.status == TicketStatus.ISSUED,
        ValidatorTicket.deadline > now,
    )
    if other_than_bench_version is not None:
        statement = statement.where(
            ValidatorTicket.bench_version != other_than_bench_version
        )
    return await session.scalar(statement.limit(1))


async def issue_ticket(
    session: AsyncSession,
    *,
    validator_hotkey: str,
    now: datetime,
    ttl: timedelta,
    bench_version: int | None = MIN_SCOREABLE_BENCH_VERSION,
    artifact_mode: Literal["legacy", "prefer_screened", "screened_only"] = "legacy",
    validator_running_benchmark: bool = False,
    submitted_at_or_after: datetime | None = None,
    fifo_start_at: datetime | None = None,
    completion_first: bool = False,
    slot_id: str = "slot-0",
    only_agent_ids: Collection[UUID] | None = None,
    efficiency_config: EfficiencyBonusConfig | None = None,
    owner_concurrent_submission_limit: int = OWNER_CONCURRENT_SUBMISSION_LIMIT_DEFAULT,
    similarity_policy: SimilarityBudgetPolicy | None = None,
    similarity_concurrent_submission_limit: int = (
        SIMILARITY_CONCURRENT_SUBMISSION_LIMIT_DEFAULT
    ),
    only_ready_dueling_slices: bool = False,
    deferred_dueling_slices: list[DeferredDuelingSlice] | None = None,
    score_quorum: int | None = None,
) -> ValidatorTicket | None:
    """Issue a ticket to ``validator_hotkey`` for the next eligible agent.

    Sweeps overdue tickets first, then picks an ``evaluating`` agent that (a)
    has fewer than :data:`SCORING_QUORUM` live tickets and (b) this validator
    does not already hold a live or scored ticket for. Candidates in the
    bounded set whose first score can reach the finalized top ten comes first.
    Other provisional rows do not outrank untouched submissions merely because
    they already have a score. ``completion_first`` instead makes benchmark-era
    FIFO primary so the oldest submission reaches quorum before the next
    submission is opened. A
    2-of-3 submission that can no longer reach this era's emission set sorts
    behind every other candidate rather than being withheld, so it still
    finalizes once the queue drains. A prior expired row is reissued only after
    its cooldown and only when an infrastructure or operator grant extends its
    budget for the same benchmark version. Returns the
    ticket, or ``None`` when there is no work for this validator ("no job for
    you"). Runs inside the caller's transaction.

    ``only_agent_ids`` narrows the candidate set to an explicit id list and, when
    set, suppresses ``submitted_at_or_after``. The two cannot both apply: the
    caller that names ids has already decided membership, and the arrival-time
    filter exists to express "this era's submissions only" -- which is precisely
    what a previous-generation carryover list is not. Every other eligibility
    rule (screening policy, versioned dataset, rollout admission, per-owner
    serialization, attempt caps) still applies unchanged, so a named agent that
    is not genuinely leasable still yields ``None``. Default ``None`` leaves
    every existing caller's behaviour untouched.

    ``owner_concurrent_submission_limit`` caps how many of one owner's
    submissions may hold live leases at once, and applies **only** after the
    ordinary selection above has come back empty. While any other owner has
    work this validator can take, the owner rails are unchanged: one live
    submission per owner fleet-wide, pinned to one generation. Only once this
    validator has walked its whole candidate set without finding anything does
    the loop re-offer the rows it refused on that ceiling alone -- so a second
    submission from one owner can consume a slot that would otherwise sit idle,
    but can never be served ahead of another owner. ``1`` disables the second
    pass entirely and restores strict serialization; see
    :func:`~ditto.db.queries.queue_order.owner_capacity_gate`.

    ``similarity_policy`` turns on the fairness rail that the owner ceiling
    cannot reach: near-identical submissions share one concurrency budget
    whichever key paid for them, because spreading one submission across many
    coldkeys defeats every ownership-derived rule the platform can verify.
    ``None`` (the default) leaves it off entirely -- no sketch is read and the
    allocator behaves exactly as it did before -- so the whole feature is inert
    until an operator enables it. Unlike the owner ceiling this rail applies on
    **both** passes, ordinary and last-resort: the monopoly it prevents is one
    family filling the fleet precisely when nothing else is leasable, which is
    the last-resort case. It never refuses a submission the owner has already
    started; see the gate's docstring for that exemption and its bound.
    """
    # No row exists to lock before a validator's first claim. Serialize that
    # gap explicitly on Postgres; the unique partial index remains the durable
    # backstop and SQLite test transactions are already single-writer.
    await lock_validator_slot(
        session, validator_hotkey=validator_hotkey, slot_id=slot_id
    )
    await expire_overdue_tickets(session, now=now)
    if (
        await live_v9_confirmation_slot_ticket(
            session,
            validator_hotkey=validator_hotkey,
            slot_id=slot_id,
            now=now,
        )
        is not None
    ):
        return None
    if bench_version is None:
        raise ValueError("benchmark version is required for ticket issuance")
    if bench_version == 13:
        from ditto.api_server.v13_scorer_cohort import pinned_validator_allowed

        if not await pinned_validator_allowed(
            session, hotkey=validator_hotkey, now=now
        ):
            return None
    activated_rollout = await activated_rollout_for_version(
        session, bench_version=bench_version
    )
    contract = benchmark_contract(bench_version)
    requires_screened = (
        contract.requires_screened_image or artifact_mode == "screened_only"
    )

    # A validator slot executes one benchmark at a time. Polling the same slot
    # again (including after a process restart) must resume that still-live
    # lease instead of allocating unrelated work and leaving it stranded.
    eligible_screened_image = eligible_screened_image_predicate(
        bench_version=bench_version
    )
    rollout_admitted = None
    if activated_rollout is not None:
        rollout_admitted = benchmark_admission_predicate(
            rollout=activated_rollout, bench_version=bench_version
        )
    existing_statement = (
        select(ValidatorTicket)
        .join(Agent, Agent.agent_id == ValidatorTicket.agent_id)
        .where(
            ValidatorTicket.validator_hotkey == validator_hotkey,
            ValidatorTicket.slot_id == slot_id,
            ValidatorTicket.bench_version == bench_version,
            ValidatorTicket.status == TicketStatus.ISSUED,
            ValidatorTicket.purpose == TicketPurpose.CANONICAL_QUORUM,
            ValidatorTicket.purpose_revision > 0,
            ValidatorTicket.deadline > now,
        )
        .order_by(ValidatorTicket.issued_at.asc(), ValidatorTicket.agent_id.asc())
        .limit(1)
        .with_for_update()
    )
    if requires_screened:
        existing_statement = existing_statement.where(eligible_screened_image)
    if rollout_admitted is not None:
        existing_statement = existing_statement.where(rollout_admitted)
    existing = await session.scalar(existing_statement)
    if existing is not None:
        return existing
    incompatible_existing = await session.scalar(
        select(ValidatorTicket)
        .where(
            ValidatorTicket.validator_hotkey == validator_hotkey,
            ValidatorTicket.slot_id == slot_id,
            ValidatorTicket.status == TicketStatus.ISSUED,
            ValidatorTicket.deadline > now,
        )
        .limit(1)
        .with_for_update()
    )
    if incompatible_existing is not None:
        if (
            incompatible_existing.purpose != TicketPurpose.CANONICAL_QUORUM
            or incompatible_existing.purpose_revision <= 0
        ):
            # Continual and deployment-transition leases own this slot until
            # their deadline. A canonical claim must neither serve nor cancel
            # work from another authorization lane.
            return None
        # A validator may only resume a lease from the requested benchmark era
        # and artifact contract. Release an *idle* incompatible assignment so a
        # retired benchmark cannot leak into the active queue after activation --
        # but only on positive, fresh evidence of idleness. ``not
        # validator_running_benchmark`` alone is absence of evidence: it is
        # derived from a stored capacity blob that silently freezes whenever
        # heartbeat ingest fails, and acting on it destroyed three healthy v7
        # runs mid-benchmark. When the lease is not proven idle the slot simply
        # keeps it until its deadline.
        if not await maybe_force_expire_lease(
            session,
            ticket=incompatible_existing,
            validator_hotkey=validator_hotkey,
            slot_id=slot_id,
            now=now,
            context="issue_ticket",
            running_benchmark_reported=validator_running_benchmark,
            requested_bench_version=bench_version,
        ):
            return None

    # Agents this validator must not receive right now: live/scored tickets,
    # same-version tickets cooling down after expiry, and same-version tickets
    # that already consumed the single-attempt base budget. A benchmark-version
    # bump resets the budget so repaired scoring software can revisit the artifact.
    already_mine = select(ValidatorTicket.agent_id).where(
        ValidatorTicket.validator_hotkey == validator_hotkey,
        ValidatorTicket.bench_version == bench_version,
        (
            ValidatorTicket.status.in_(_LIVE_TICKET_STATUSES)
            | (
                (ValidatorTicket.status == TicketStatus.EXPIRED)
                & ((ValidatorTicket.retry_after > now) | retry_budget_spent())
            )
        ),
    )
    skipped: list[UUID] = []

    def eligible_candidates() -> Select[tuple[UUID]]:
        """This validator's remaining candidate set, unordered and unlocked.

        The validator-independent half of the filter is shared with the queue
        preview, so "would the allocator even look at this row" has one answer.
        The per-validator half (``already_mine``) and this loop's ``skipped``
        set stay here: neither has a fleet-wide truth value.
        """
        statement = select(Agent.agent_id).where(
            *queue_candidate_predicate(
                bench_version=bench_version,
                artifact_mode=artifact_mode,
                rollout=activated_rollout,
                submitted_at_or_after=(
                    None if only_agent_ids is not None else submitted_at_or_after
                ),
            )
        )
        if not completion_first:
            statement = statement.where(Agent.agent_id.not_in(already_mine))
        if only_agent_ids is not None:
            statement = statement.where(Agent.agent_id.in_(set(only_agent_ids)))
        if skipped:
            statement = statement.where(Agent.agent_id.not_in(skipped))
        return statement

    # Cheap existence probe before the full-ledger priority-floor fold,
    # season-scope lookup, fleet capability scan, and dueling-slice probe.
    if score_quorum is None:
        from ditto.api_server import popi as popi_lane

        popi_settings, _ = await popi_lane.load_settings(session)
        effective_quorum = popi_lane.effective_agent_stage1_quorum(popi_settings)
    else:
        effective_quorum = max(1, min(SCORING_QUORUM, score_quorum))

    # Empty-queue polls execute inside the global rollout-dispatch lock, so
    # computing ranking floors only to find zero matching candidates stalls the
    # entire allocator.
    if await session.scalar(eligible_candidates().limit(1)) is None:
        return None

    if fifo_start_at is None:
        fifo_start_at = await resolve_fifo_start_at(
            session, bench_version=bench_version, rollout=activated_rollout
        )
    # Scoped to the era this ticket is for: a v2 fifth place says nothing about
    # whether a v4 two-score maximum is still in contention.
    score_continuation_floor, provisional_contender_floor = (
        (None, None)
        if completion_first
        else await get_score_priority_floors(
            session,
            bench_version=bench_version,
            efficiency_config=efficiency_config,
            now=now,
        )
    )
    score_season_scope = await queue_score_season_scope(
        session, bench_version=bench_version
    )
    # Every lane, tiebreak, and floor comparison below is built by
    # :func:`ditto.db.queries.queue_order.queue_order_terms`, which the public
    # queue preview composes from the same call. Restating the order here is
    # what produced three miner-visible divergences in one evening.
    queue_order = queue_order_terms(
        bench_version=bench_version,
        now=now,
        artifact_mode=artifact_mode,
        fifo_start_at=fifo_start_at,
        score_continuation_floor=score_continuation_floor,
        provisional_contender_floor=provisional_contender_floor,
        completion_first=completion_first,
        validator_hotkey=validator_hotkey,
        score_season_scope=score_season_scope,
    )
    # Lock one candidate Agent row before counting its tickets. The recount is a
    # separate statement after the lock is acquired, so under Postgres READ
    # COMMITTED it sees any ticket committed by the previous lock holder.
    # SKIP LOCKED lets unrelated agents continue allocating concurrently.

    # The fleet that could still score this version, read once per issuance.
    # Only used to decide whether a *pinned* owner generation is provably
    # finished; the preview reads the same fleet for the same predicate.
    capable_hotkeys = await quorum_capable_validator_hotkeys(
        session, bench_version=bench_version, now=now
    )
    # Both owner reads are properties of the owner, not of the row, and nothing
    # below writes until a winner is chosen, so they are stable for the whole
    # selection and are answered once per distinct owner rather than once per
    # candidate. That also makes the second pass free.
    owner_facts: dict[tuple[str, ...], tuple[UUID | None, set[UUID]]] = {}
    # The fleet's live-lease sketches, for the same reason and with the same
    # lifetime: a property of the fleet rather than of the row, read at most
    # once per issuance and only when the similarity rail is enabled at all.
    twin_sketches: tuple[SubmissionSketch, ...] | None = None
    # Rows this validator was refused purely by the owner ceiling, in the queue
    # order they were refused in. These -- and only these -- are what the
    # last-resort pass reconsiders; a row skipped because the submission is
    # already at quorum, or because this validator cannot contribute to it, is
    # not leasable at any ceiling and must never reappear here.
    owner_capacity_skips: list[UUID] = []
    last_resort = False
    reconsidered: set[UUID] | None = None

    # At dueling bench versions (v16+), probe the top of this validator's
    # eligible queue for already-prepared slices so a validator whose canonical
    # head is unreserved or pending/prewarm does not spin on 503 while another
    # eligible submission's slice is ready to score now. Any skipped head is
    # returned via ``deferred_dueling_slices`` so the caller enqueues/promotes
    # it to ``requested_by="lease"`` after committing the ready lease.
    ready_slice_agent_ids: set[UUID] = set()
    if is_dueling_bench_version(bench_version):
        probe_ids = list(
            await session.scalars(
                eligible_candidates()
                .where(Agent.agent_id.not_in(already_mine))
                .order_by(*queue_order)
                .limit(200)
            )
        )
        if probe_ids:
            (
                ready_slice_agent_ids,
                _pending_slice_agent_ids,
            ) = await dueling_slice_states_for_agents(
                session,
                bench_version=bench_version,
                validator_hotkey=validator_hotkey,
                agent_ids=probe_ids,
            )
    deferred_pending_agent_id: UUID | None = None
    deferred_pending_slice: DeferredDuelingSlice | None = None
    ready_only_pass = False
    if only_ready_dueling_slices and is_dueling_bench_version(bench_version):
        if not ready_slice_agent_ids:
            return None
        ready_only_pass = True

    while True:
        candidate = eligible_candidates()
        if reconsidered is not None:
            candidate = candidate.where(Agent.agent_id.in_(reconsidered))
        if ready_only_pass:
            candidate = candidate.where(Agent.agent_id.in_(ready_slice_agent_ids))
        candidate = (
            # The ordinary queue first advances the bounded set of strongest
            # scored provisional contenders, one best submission per miner. A
            # stronger 1-of-3 candidate can therefore receive its second score
            # before a weaker 2-of-3 candidate receives its third. The remaining
            # queue gives untouched work a coverage opportunity before weak
            # provisional rows. The fresh lane uses queue_order's FIFO-first
            # alternative.
            candidate.order_by(*queue_order)
            .limit(1)
            .with_for_update(of=Agent, skip_locked=not completion_first)
        )
        agent_id = (await session.execute(candidate)).scalar_one_or_none()
        if agent_id is None:
            if ready_only_pass and deferred_pending_agent_id is not None:
                # No ready-slice candidate cleared the owner/similarity/quorum
                # rails; fall back to the canonical pending head so the lease
                # answers 503 (slice pending) instead of a misleading 204.
                agent_id = deferred_pending_agent_id
                break
            if (
                last_resort
                or not owner_capacity_skips
                or owner_concurrent_submission_limit
                <= MIN_OWNER_CONCURRENT_SUBMISSION_LIMIT
            ):
                return None
            # Nothing else in the fleet is leasable by this validator. The loop
            # above did not sample capacity or guess at idleness -- it walked
            # the entire candidate set in queue order and every row that was
            # not refused by the owner ceiling was refused for a reason no
            # ceiling can lift. So the last-resort predicate is not a second
            # query that could disagree with the first; it is the first query
            # coming back empty, which is the only form of "no other owner has
            # eligible work" that cannot be wrong in the optimistic direction.
            #
            # This matters because the obvious implementation -- "is a slot
            # idle right now?" -- is the failure mode
            # ``desired_era_work_outstanding`` already shipped: it truthfully
            # reported drained while 84 rows waited, because a row that is one
            # tick from leasable is not an empty queue. Serving an owner's
            # second submission on that signal would put them ahead of another
            # owner. Serving it only here structurally cannot.
            #
            # With one exception, which is the same mistake wearing a different
            # hat: the selection above runs ``SKIP LOCKED``, so a row another
            # replica is mid-allocation on silently vanishes from it. An empty
            # result can therefore mean "the queue is empty" or "the only rows
            # left are momentarily locked", and relaxing on the second would
            # hand an owner a slot because of a lock. Re-ask without the lock
            # before committing to the fall-through; if anything eligible is
            # merely unavailable this instant, yield the poll and let the
            # validator come back. Conservative in the safe direction: the cost
            # is one skipped poll, and the alternative is a fairness bug that
            # only appears under concurrency.
            if await session.scalar(eligible_candidates().limit(1)) is not None:
                return None
            last_resort = True
            reconsidered = set(owner_capacity_skips)
            # Rows skipped for other reasons are absent from ``reconsidered``
            # anyway; clearing lets the ceiling be re-asked on the rows that
            # are, in the same queue order.
            skipped = []
            continue

        # One paid owner may have many generations, but only one generation may
        # occupy validator capacity at a time. Serialize by the immutable
        # payment-time coldkey (legacy rows fall back to hotkey), then re-check
        # for an issued sibling after taking the lock. Accepted scores are
        # history, not occupied capacity, but they keep the first progressing
        # generation selected until it settles. The post-lock checks close the
        # race where two platform replicas select different agents for the same
        # owner before either ticket exists.
        linkage = await resolve_owner_linkage(session, agent_id=agent_id)
        if session.get_bind().dialect.name == "postgresql":
            # A legacy row inherits every payment-time coldkey previously
            # observed for its hotkey. Lock those identities in sorted order,
            # so it also serializes with a paid generation submitted after a
            # hotkey rotation. A truly unlinked legacy row falls back to its
            # hotkey. The canonical ordering prevents multi-key deadlocks.
            await session.execute(
                text(
                    """
                    SELECT pg_advisory_xact_lock(hashtextextended(owner_key, 0))
                    FROM unnest(CAST(:owner_keys AS text[])) AS owner_key
                    ORDER BY owner_key
                    """
                ),
                {"owner_keys": list(linkage.advisory_lock_keys)},
            )
        # Both owner rails, in one expression the queue preview calls too, so
        # relaxing the rule cannot relax it for only one of them.
        #
        # ``selected_owner_agent_id`` keeps one current-era generation selected
        # across the gaps between its leases. Otherwise a validator that
        # already scored the selected row can open a sibling after the last
        # lease becomes SCORED, and that new lease diverts every eligible
        # validator away from finishing the first generation. Historical
        # overlaps converge deterministically on the generation whose
        # accepted/live progress began first. Expired-only attempts do not pin
        # an owner, so failed work can still drain.
        owner_key = linkage.advisory_lock_keys
        if owner_key not in owner_facts:
            owner_facts[owner_key] = (
                await selected_owner_agent_id(
                    session,
                    linkage=linkage,
                    bench_version=bench_version,
                    now=now,
                    provisional_contender_floor=provisional_contender_floor,
                    rollout=activated_rollout,
                    capable_validator_hotkeys=capable_hotkeys,
                    score_continuation_floor=score_continuation_floor,
                    score_season_scope=score_season_scope,
                ),
                await owner_live_lease_agent_ids(session, linkage=linkage, now=now),
            )
        owner_selected_agent_id, owner_live_leases = owner_facts[owner_key]
        # The fairness rail's inputs. Read inside the loop but cached across
        # it: the fleet's live-lease sketches are the same set for every
        # candidate this pass, and the per-candidate sketch is one projection
        # of a column the ticket path otherwise never touches.
        twins: tuple[SimilarityMatch, ...] = ()
        if similarity_policy is not None:
            if twin_sketches is None:
                twin_sketches = await live_lease_sketches(session, now=now)
            candidate_sketch = (
                await load_submission_sketches(session, agent_ids=[agent_id])
            ).get(agent_id)
            if candidate_sketch is not None:
                twins = similar_submissions(
                    candidate_sketch,
                    [sketch for sketch in twin_sketches if sketch.agent_id != agent_id],
                    policy=similarity_policy,
                )
        gate = owner_capacity_gate(
            agent_id=agent_id,
            selected_agent_id=owner_selected_agent_id,
            live_lease_agent_ids=owner_live_leases,
            concurrent_submission_limit=owner_concurrent_submission_limit,
            last_resort=last_resort,
            similar_lease_agent_ids=[twin.agent_id for twin in twins],
            similarity_concurrent_submission_limit=(
                similarity_concurrent_submission_limit
            ),
        )
        if gate is not None:
            if gate == "similarity_serialized":
                # Logged rather than silently skipped, because this is the one
                # refusal whose reason a miner cannot reconstruct from their own
                # submission -- it depends on a row belonging to someone else.
                logger.info(
                    "similarity budget holds agent %s: %s",
                    agent_id,
                    ", ".join(twin.describe() for twin in twins[:3]),
                )
            skipped.append(agent_id)
            if not last_resort and gate == "owner_serialized":
                # Only the owner ceiling is reconsidered on the last-resort
                # pass. The similarity rail applies on both, so re-offering a
                # row it refused would relax it in the one situation it exists
                # for.
                owner_capacity_skips.append(agent_id)
            continue
        occupied = await session.scalar(
            select(func.count()).where(
                ValidatorTicket.agent_id == agent_id,
                ValidatorTicket.bench_version == bench_version,
                ValidatorTicket.status.in_(_LIVE_TICKET_STATUSES),
                # A live round lease will never produce a quorum score.
                scoring_retry_ticket(),
            )
        )
        if (occupied or 0) >= effective_quorum:
            skipped.append(agent_id)
            continue
        if completion_first:
            # Completion-first admission is global, not per validator slot.
            # Every slot waits on the same FIFO head. Once the row lock is
            # acquired, re-check this validator against fresh committed state.
            # A validator that cannot claim the head -- for any reason, live
            # lease included -- advances to the next FIFO candidate instead of
            # idling behind work it can never take.
            same_validator_blocking_status = await session.scalar(
                select(ValidatorTicket.status)
                .where(
                    ValidatorTicket.agent_id == agent_id,
                    ValidatorTicket.validator_hotkey == validator_hotkey,
                    ValidatorTicket.bench_version == bench_version,
                    (
                        ValidatorTicket.status.in_(_LIVE_TICKET_STATUSES)
                        | (
                            (ValidatorTicket.status == TicketStatus.EXPIRED)
                            & (
                                (ValidatorTicket.retry_after > now)
                                | retry_budget_spent()
                            )
                        )
                    ),
                )
                .limit(1)
            )
            if same_validator_blocking_status is not None:
                # This validator cannot contribute another score to the FIFO
                # head: it already holds a live lease on it, already scored it,
                # is cooling down, or exhausted its retry budget. One ticket per
                # (agent, version, validator) is the composite primary key, so
                # none of those states can be advanced by trying again here --
                # the head's remaining quorum slots belong to OTHER validators
                # either way.
                #
                # The live-lease case used to return no job at all, which was
                # correct while a validator ran one benchmark at a time: there
                # was no sibling slot to serve. Since #433 a validator holds up
                # to ``max_concurrent_slots`` leases, and returning None parked
                # every sibling slot for the full ninety-minute lease of the
                # head. That is fleet capacity idling in front of a queue it is
                # allowed to serve, and it does not bring the head one score
                # closer.
                #
                # Skipping preserves FIFO among the work this validator can
                # actually claim, and the ordinary owner-serialization and
                # quorum-occupancy checks above still bound how much of the
                # queue one validator (or one miner) can hold at once.
                skipped.append(agent_id)
                continue
        # Under the agent row lock: a live lease at another bench version (a
        # generator round, a canary, a rollout era) would make this agent's
        # artifact fetch on this validator ambiguous. Serve other work.
        if (
            await live_ticket_for_agent_on_validator(
                session,
                agent_id=agent_id,
                validator_hotkey=validator_hotkey,
                now=now,
                other_than_bench_version=bench_version,
            )
            is not None
        ):
            skipped.append(agent_id)
            continue
        if (
            not ready_only_pass
            and ready_slice_agent_ids
            and agent_id not in ready_slice_agent_ids
        ):
            assert bench_version is not None
            head_status = await dueling_head_slice_status(
                session,
                bench_version=bench_version,
                validator_hotkey=validator_hotkey,
                agent_id=agent_id,
            )
            if head_status.state in ("pending", "unreserved"):
                # Canonical head's dueling slice is not ready yet (unreserved
                # or pending/leased, including ``prewarm``). Record it for
                # post-commit ``requested_by="lease"`` enqueue/promotion and
                # dispatch an eligible ready-slice candidate in canonical queue
                # order instead of returning 503 head-of-line; fall back here
                # if no ready candidate qualifies. Failed/pruned slices are
                # NOT skipped so they still fail fast with Retry-After: 300.
                deferred_pending_agent_id = agent_id
                if (
                    head_status.needs_lease_promotion
                    and head_status.run_seed is not None
                ):
                    deferred_pending_slice = DeferredDuelingSlice(
                        bench_version=bench_version,
                        run_seed=head_status.run_seed,
                        priority=False,
                    )
                ready_only_pass = True
                skipped.append(agent_id)
                continue
        break

    if (
        deferred_dueling_slices is not None
        and deferred_pending_slice is not None
        and agent_id != deferred_pending_agent_id
    ):
        deferred_dueling_slices.append(deferred_pending_slice)

    ticket = await session.get(
        ValidatorTicket, (agent_id, bench_version, validator_hotkey)
    )
    if ticket is None:
        ticket = ValidatorTicket(
            agent_id=agent_id,
            validator_hotkey=validator_hotkey,
            slot_id=slot_id,
            status=TicketStatus.ISSUED,
            purpose=TicketPurpose.CANONICAL_QUORUM,
            purpose_revision=1,
            issued_at=now,
            deadline=now + ttl,
            bench_version=bench_version,
            attempt_count=1,
            manual_retry_grants=0,
            retry_after=None,
        )
        session.add(ticket)
    else:
        # The composite PK preserves one validator slot per agent. Reuse the
        # expired row with a fresh lease rather than inserting a duplicate.
        was_canary = ticket.purpose == TicketPurpose.BENCHMARK_CANARY
        if was_canary:
            ticket.attempt_count = 0
            ticket.seed = None
            ticket.dataset_sha256 = None
            ticket.seed_block = None
            ticket.seed_block_hash = None
            ticket.provider_outage_epoch = None
            ticket.provider_outage_attempted_epoch = None
        else:
            # ``attempt_count`` already counts only scoring leases, so it
            # continues from its true value below.
            release_foreign_dataset_pin(ticket)
        ticket.status = TicketStatus.ISSUED
        ticket.purpose = TicketPurpose.CANONICAL_QUORUM
        ticket.purpose_revision += 1
        ticket.legacy_completion_allowed = False
        ticket.slot_id = slot_id
        ticket.issued_at = now
        next_deadline = now + ttl
        ticket.deadline = next_deadline
        parked_epoch = ticket.provider_outage_epoch
        if parked_epoch is None:
            ticket.attempt_count += 1
        else:
            # Preserve the exact grant row and all cumulative request, token,
            # embedding, and dollar counters across the no-fault resume.  A
            # fresh deadline is a credential/liveness rotation, not a fresh
            # spend lineage.
            grant = await session.scalar(
                select(InferenceGrant)
                .where(
                    InferenceGrant.agent_id == ticket.agent_id,
                    InferenceGrant.bench_version == ticket.bench_version,
                    InferenceGrant.validator_hotkey == ticket.validator_hotkey,
                )
                .order_by(InferenceGrant.created_at.desc())
                .with_for_update()
                .limit(1)
            )
            if grant is not None:
                grant.ticket_deadline = next_deadline
                grant.expires_at = next_deadline
                if grant.status != "exhausted":
                    grant.status = "pending"
                grant.bearer_digest = None
                grant.broker_public_key = None
                grant.active_requests = 0
                grant.embedding_active_requests = 0
                grant.decision_active_requests = 0
                grant.seed_active_requests = 0
                grant.updated_at = now
            ticket.provider_outage_attempted_epoch = parked_epoch
        ticket.provider_outage_epoch = None
        ticket.retry_after = None
        # A fresh lease has its own silence to account for. Carrying the old
        # stamp over would let the liveness gate weigh the *previous* lease's
        # testimony against this one and revoke it while it is still seeding.
        ticket.first_reported_at = None
    await session.flush()
    return ticket


async def issue_confirmation_ticket(
    session: AsyncSession,
    *,
    agent_id: UUID,
    validator_hotkey: str,
    now: datetime,
    ttl: timedelta,
    bench_version: int,
    seed: int | None = None,
    dataset_sha256: str | None = None,
    slot_id: str = "slot-0",
) -> ValidatorTicket | None:
    """Issue a fresh top-five maintenance lease for this validator and agent.

    The caller has already proven that ``agent_id`` is the one bounded KOTH
    confirmation target, and that ``slot_id`` is a healthy slot this validator
    is not already using -- the retest lane occupies one execution slot exactly
    like a canonical lease, and the operator slot cap is charged for it at the
    call site. Reusing the existing composite-key row keeps score submission on
    the dedicated append-only endpoint.

    This used to refuse a confirmation whenever the validator held **any** live
    lease, fleet-wide, "so this maintenance run cannot interrupt queue
    scoring". That was correct while a validator ran one benchmark at a time.
    Since #433 a validator holds up to ``max_concurrent_slots`` leases, and the
    fleet-wide test meant the lane could only ever fire on a completely idle
    validator -- so the continual retests an operator had explicitly enabled to
    consume *idle* capacity were the one thing that could never claim it. It is
    the same stale single-slot assumption ``issue_ticket`` already corrected in
    its ``same_validator_blocking_status`` branch. The rail that actually
    matters is per-slot, and it is enforced below: one live lease per
    ``(validator, slot)``, which is also the durable unique partial index.
    """
    await lock_validator_slot(
        session, validator_hotkey=validator_hotkey, slot_id=slot_id
    )
    await expire_overdue_tickets(session, now=now)
    # Maintenance leases must obey the same immutable V13 packet pin as
    # canonical leases. Otherwise a validator can start a costly retest that
    # score submission must later reject during a mixed-version rollout.
    if bench_version == 13:
        from ditto.api_server.v13_scorer_cohort import pinned_validator_allowed

        if not await pinned_validator_allowed(
            session, hotkey=validator_hotkey, now=now
        ):
            return None
    if (
        await live_v9_confirmation_slot_ticket(
            session,
            validator_hotkey=validator_hotkey,
            slot_id=slot_id,
            now=now,
        )
        is not None
    ):
        return None
    # Find this exact retest before the slot rail. A live ticket is already an
    # execution claim, even when the validator's latest heartbeat temporarily
    # omits its slot. Returning that ticket to a *second* local task on a
    # different slot lets it bind the same lease, rotate the active inference
    # grant, and restart the stateless 351-case run from zero — refuse that.
    # The same slot polling again, including after a process restart, must
    # resume: canonical ``issue_ticket`` already does, and refusing here is how
    # a 180-minute continual-retest ticket occupies a slot forever with nothing
    # executing.
    existing_retest = await session.scalar(
        select(ValidatorTicket)
        .where(
            ValidatorTicket.agent_id == agent_id,
            ValidatorTicket.validator_hotkey == validator_hotkey,
            ValidatorTicket.bench_version == bench_version,
            ValidatorTicket.status == TicketStatus.ISSUED,
            ValidatorTicket.deadline > now,
        )
        .limit(1)
        .with_for_update()
    )
    if existing_retest is not None:
        if (
            existing_retest.slot_id == slot_id
            and existing_retest.purpose == TicketPurpose.CONTINUAL_RETEST
        ):
            return existing_retest
        return None
    # One live lease per execution slot, whatever lane issued it. A canonical
    # benchmark on this slot owns it until its deadline; a retest must take a
    # different slot or wait. This is the rail the fleet-wide check was reaching
    # for, and it is the one the unique partial index enforces durably --
    # without it, stamping a slot on a confirmation ticket would start raising
    # integrity errors the moment the lane was unblocked.
    slot_occupied = await session.scalar(
        select(ValidatorTicket)
        .where(
            ValidatorTicket.validator_hotkey == validator_hotkey,
            ValidatorTicket.slot_id == slot_id,
            ValidatorTicket.status == TicketStatus.ISSUED,
            ValidatorTicket.deadline > now,
        )
        .limit(1)
        .with_for_update()
    )
    if slot_occupied is not None:
        return None

    agent = await session.scalar(
        select(Agent).where(Agent.agent_id == agent_id).with_for_update()
    )
    if agent is None or agent.status not in {AgentStatus.SCORED, AgentStatus.LIVE}:
        return None
    if (
        await live_ticket_for_agent_on_validator(
            session, agent_id=agent_id, validator_hotkey=validator_hotkey, now=now
        )
        is not None
    ):
        return None
    # Confirmation evidence is append-only and never changes the canonical k=3
    # Score rows, so any permitted validator may contribute the shared wave.
    # Restricting this to the original three scorers strands healthy validators
    # and can make a five-member wave impossible to finish during fleet churn.
    latest_retest = await get_latest_score_retest_event(
        session,
        agent_id=agent_id,
        validator_hotkey=validator_hotkey,
    )
    if (
        latest_retest is not None
        and latest_retest.event == EVENT_SCORE_RETEST_REQUESTED
    ):
        # An operator-authorized canonical replacement owns this validator/agent
        # lifecycle until it is completed or released. Continual maintenance
        # must never repurpose its expired mutable row.
        return None

    ticket = await session.get(
        ValidatorTicket, (agent_id, bench_version, validator_hotkey)
    )
    if ticket is not None and ticket.retry_after is not None:
        retry_after = ticket.retry_after
        if retry_after.tzinfo is None:
            retry_after = retry_after.replace(tzinfo=UTC)
        if retry_after > now:
            return None
    if ticket is None:
        ticket = ValidatorTicket(
            agent_id=agent_id,
            validator_hotkey=validator_hotkey,
            slot_id=slot_id,
            status=TicketStatus.ISSUED,
            purpose=TicketPurpose.CONTINUAL_RETEST,
            purpose_revision=1,
            issued_at=now,
            deadline=now + ttl,
            bench_version=bench_version,
            seed=seed,
            dataset_sha256=dataset_sha256,
            attempt_count=1,
            manual_retry_grants=0,
            retry_after=None,
        )
        session.add(ticket)
    else:
        same_version = ticket.bench_version == bench_version
        if ticket.purpose == TicketPurpose.BENCHMARK_CANARY:
            ticket.attempt_count = 0
            ticket.manual_retry_grants = 0
            ticket.failure_reason = None
            ticket.failure_detail = None
            ticket.failed_at = None
            ticket.provider_outage_epoch = None
            ticket.provider_outage_attempted_epoch = None
        ticket.status = TicketStatus.ISSUED
        ticket.purpose = TicketPurpose.CONTINUAL_RETEST
        ticket.purpose_revision += 1
        ticket.legacy_completion_allowed = False
        # The reused row carries whichever slot last leased this (agent,
        # version, validator) pair. Restamp it: the validator binds its
        # execution slot to the ticket's ``slot_id`` (ditto-subnet #270), so a
        # stale value sends every progress report to a slot with no matching
        # lease and the run is discarded at ingest.
        ticket.slot_id = slot_id
        ticket.issued_at = now
        ticket.deadline = now + ttl
        ticket.bench_version = bench_version
        ticket.seed = seed
        ticket.dataset_sha256 = dataset_sha256
        ticket.seed_block = None
        ticket.seed_block_hash = None
        if not same_version:
            ticket.attempt_count = 1
        elif ticket.provider_outage_epoch is None:
            ticket.attempt_count += 1
        else:
            ticket.provider_outage_attempted_epoch = ticket.provider_outage_epoch
        ticket.provider_outage_epoch = None
        ticket.manual_retry_grants = ticket.manual_retry_grants if same_version else 0
        ticket.retry_after = None
    await session.flush()
    return ticket


async def issue_generator_round_ticket(
    session: AsyncSession,
    *,
    agent_id: UUID,
    validator_hotkey: str,
    now: datetime,
    ttl: timedelta,
    seed: int,
    dataset_sha256: str,
    slot_id: str,
    bench_version: int,
) -> ValidatorTicket | None:
    """Lease a generator-round panel run, or a run of the built-in frontier
    oracle, on the agent's own ticket row.

    ``bench_version`` is the round's frozen contract; the lease uses the
    agent's ``(agent, bench_version, validator)`` row. Same rails as
    :func:`issue_confirmation_ticket`: one live lease per ``(validator,
    slot)``, the immutable V13 scorer pin for a v13 round (as every other v13
    lane applies it), never repurposing an operator-authorized replacement,
    and only finalized (scored or live) agents, whose canonical quorum is
    already complete, or the built-in oracle's reserved row
    (:mod:`ditto.db.builtin_oracle`), which no other lane leases. The purpose is
    ``generator_round``, so no agent-score endpoint will accept the lease.
    ``attempt_count`` and the retry grants are left untouched: a round run is
    not a scoring attempt and must never consume the agent's retry budget. A
    row this lane creates therefore starts at ``attempt_count = 0`` (no scoring
    lease yet), so a later canonical or continual-retest lease on it is that
    validator's first scoring attempt. See :func:`counts_toward_scoring_retry`.
    """
    await lock_validator_slot(
        session, validator_hotkey=validator_hotkey, slot_id=slot_id
    )
    await expire_overdue_tickets(session, now=now)
    if bench_version == 13:
        from ditto.api_server.v13_scorer_cohort import pinned_validator_allowed

        if not await pinned_validator_allowed(
            session, hotkey=validator_hotkey, now=now
        ):
            return None
    if (
        await live_v9_confirmation_slot_ticket(
            session, validator_hotkey=validator_hotkey, slot_id=slot_id, now=now
        )
        is not None
    ):
        return None
    agent = await session.scalar(
        select(Agent).where(Agent.agent_id == agent_id).with_for_update()
    )
    if agent is None or (
        agent.status not in {AgentStatus.SCORED, AgentStatus.LIVE}
        and agent.agent_id != BUILTIN_ORACLE_AGENT_ID
    ):
        return None
    # Checked under the agent lock: two requests for this agent on different
    # slots both pass an earlier check, and the second would then overwrite
    # the first's freshly issued lease on the shared ticket row.
    live = await session.scalar(
        select(ValidatorTicket)
        .where(
            ValidatorTicket.validator_hotkey == validator_hotkey,
            ValidatorTicket.status == TicketStatus.ISSUED,
            ValidatorTicket.deadline > now,
            # Any live lease on this agent, whatever its version: a v14
            # rollout or canary lease beside a v13 round run makes the
            # validator's artifact fetch ambiguous
            # (live_ticket_for_agent_on_validator).
            (ValidatorTicket.slot_id == slot_id)
            | (ValidatorTicket.agent_id == agent_id),
        )
        .limit(1)
        .with_for_update()
    )
    if live is not None:
        return None
    latest_retest = await get_latest_score_retest_event(
        session, agent_id=agent_id, validator_hotkey=validator_hotkey
    )
    if (
        latest_retest is not None
        and latest_retest.event == EVENT_SCORE_RETEST_REQUESTED
    ):
        return None
    ticket = await session.get(
        ValidatorTicket, (agent_id, bench_version, validator_hotkey)
    )
    if ticket is not None and ticket.retry_after is not None:
        retry_after = ticket.retry_after
        if retry_after.tzinfo is None:
            retry_after = retry_after.replace(tzinfo=UTC)
        if retry_after > now:
            return None
    if ticket is None:
        ticket = ValidatorTicket(
            agent_id=agent_id,
            validator_hotkey=validator_hotkey,
            slot_id=slot_id,
            status=TicketStatus.ISSUED,
            purpose=TicketPurpose.GENERATOR_ROUND,
            purpose_revision=1,
            issued_at=now,
            deadline=now + ttl,
            bench_version=bench_version,
            seed=seed,
            dataset_sha256=dataset_sha256,
            # ``attempt_count`` counts scoring leases only. This row has had
            # none, so it carries no retry history: it reads as no row to
            # every retry and quorum surface until a scoring lane leases it.
            attempt_count=0,
            manual_retry_grants=0,
            retry_after=None,
            legacy_completion_allowed=False,
        )
        session.add(ticket)
    else:
        if ticket.purpose == TicketPurpose.BENCHMARK_CANARY:
            # A canary's attempt and failure evidence is not scoring history.
            # Carried onto a round lease, it would turn the row into one with
            # a spent scoring attempt that closes ``scored`` and fills a quorum
            # slot, so drop it the way the scoring lanes do on reuse.
            ticket.attempt_count = 0
            ticket.manual_retry_grants = 0
            ticket.failure_reason = None
            ticket.failure_detail = None
            ticket.failed_at = None
            ticket.provider_outage_epoch = None
            ticket.provider_outage_attempted_epoch = None
        ticket.status = TicketStatus.ISSUED
        ticket.purpose = TicketPurpose.GENERATOR_ROUND
        ticket.purpose_revision += 1
        ticket.legacy_completion_allowed = False
        ticket.slot_id = slot_id
        ticket.issued_at = now
        ticket.deadline = now + ttl
        ticket.seed = seed
        ticket.dataset_sha256 = dataset_sha256
        ticket.seed_block = None
        ticket.seed_block_hash = None
        ticket.retry_after = None
    await session.flush()
    return ticket


async def get_open_ticket(
    session: AsyncSession,
    *,
    agent_id: UUID,
    validator_hotkey: str,
    now: datetime,
    deadline: datetime,
    bench_version: int | None = MIN_SCOREABLE_BENCH_VERSION,
    slot_id: str | None = None,
    for_update: bool = False,
) -> ValidatorTicket | None:
    """Return the validator's live ticket matching the signed lease.

    ``bench_version=None`` is the cross-version lookup used by signed heartbeat
    progress and ``fail_job``, which name a lease only by agent and deadline.
    Nothing in the schema makes that unique: ``(agent, bench_version,
    validator)`` is the primary key and
    ``validator_tickets_one_issued_per_validator_slot_idx`` is unique on
    ``(validator_hotkey, slot_id)``, so one validator can hold issued rows at
    two versions on two slots (an unswept overdue lease beside a fresh one, or
    any pair that predates the issuer-side refusal). The signed deadline is
    therefore part of the SQL predicate, not a check on whichever row the
    database happened to return first, and a lookup that still matches more
    than one row resolves to nothing rather than to an arbitrary lease.
    """
    statement = select(ValidatorTicket).where(
        ValidatorTicket.agent_id == agent_id,
        ValidatorTicket.validator_hotkey == validator_hotkey,
        ValidatorTicket.status == TicketStatus.ISSUED,
        ValidatorTicket.deadline == _as_utc(deadline).astimezone(UTC),
        ValidatorTicket.deadline > _as_utc(now).astimezone(UTC),
    )
    if bench_version is not None:
        statement = statement.where(ValidatorTicket.bench_version == bench_version)
    if slot_id is not None:
        statement = statement.where(ValidatorTicket.slot_id == slot_id)
    if for_update:
        statement = statement.with_for_update()
    matches = (await session.scalars(statement.limit(2))).all()
    if len(matches) != 1:
        return None
    return matches[0]


async def get_live_slot_ticket(
    session: AsyncSession,
    *,
    agent_id: UUID,
    validator_hotkey: str,
    slot_id: str,
    now: datetime,
    for_update: bool = False,
    skip_locked: bool = False,
) -> ValidatorTicket | None:
    """Return the live lease occupying one validator slot, by identity alone.

    Deliberately *not* deadline-stamped, unlike :func:`get_open_ticket`. This is
    for confirming a heartbeat's per-slot occupancy claim, where an exact
    deadline match is the wrong test: the platform re-issues a lease in place
    (``deadline = now + ttl``), and the validator keeps signing progress with the
    deadline it was handed at claim time. That drift is normal and says nothing
    about whether a run is alive, but matching on it evicts a healthy slot from
    the stored capacity — which blanks its progress in the fleet view and, worse,
    hands the revoker a false idle verdict.

    ``(validator_hotkey, slot_id)`` is unique among issued tickets, so pinning
    the agent as well makes this unambiguous without the deadline. Scoring still
    goes through the exact-deadline path; nothing here accepts a score.
    """
    statement = select(ValidatorTicket).where(
        ValidatorTicket.agent_id == agent_id,
        ValidatorTicket.validator_hotkey == validator_hotkey,
        ValidatorTicket.slot_id == slot_id,
        ValidatorTicket.status == TicketStatus.ISSUED,
    )
    if skip_locked and not for_update:
        raise ValueError("skip_locked requires for_update")
    if for_update:
        statement = statement.with_for_update(skip_locked=skip_locked)
    ticket = await session.scalar(statement)
    if ticket is None or _as_utc(ticket.deadline) <= now:
        return None
    return ticket


async def list_live_slot_tickets(
    session: AsyncSession,
    *,
    validator_hotkey: str,
    slots: Collection[tuple[str, UUID]],
    now: datetime,
    first_report_unstamped_only: bool = False,
    for_update_skip_locked: bool = False,
) -> dict[tuple[str, UUID], ValidatorTicket]:
    """Batch one heartbeat's bounded slot claims into one ledger read."""
    identities = list(slots)
    if not identities:
        return {}
    statement = select(ValidatorTicket).where(
        ValidatorTicket.validator_hotkey == validator_hotkey,
        ValidatorTicket.status == TicketStatus.ISSUED,
        ValidatorTicket.deadline > now,
        tuple_(ValidatorTicket.slot_id, ValidatorTicket.agent_id).in_(identities),
    )
    if first_report_unstamped_only:
        statement = statement.where(ValidatorTicket.first_reported_at.is_(None))
    if for_update_skip_locked:
        statement = statement.with_for_update(skip_locked=True)
    tickets = list(await session.scalars(statement))
    return {(ticket.slot_id, ticket.agent_id): ticket for ticket in tickets}


async def list_validator_live_leases(
    session: AsyncSession,
    *,
    validator_hotkey: str,
    now: datetime,
) -> list[ValidatorTicket]:
    """Return every lease this validator holds, as the ledger sees it.

    This is the *assignment* truth the platform owes a reporter, and it infers
    nothing about validator liveness — it is the exact complement of
    :mod:`ditto.db.queries.lease_liveness`, which infers whether a validator is
    still working a lease. A lease is here iff it is ``issued`` and not yet past
    its deadline, which is the same predicate that lets a score be accepted in
    :func:`get_open_ticket`. Anything revoked, expired, or scored is absent by
    construction, so a reporter comparing its running slots against this list
    learns exactly which of its runs the platform no longer wants.

    Read-only and lock-free on purpose: it must never be able to block, stall,
    or fail the heartbeat write it rides along with.
    """
    rows = await session.scalars(
        select(ValidatorTicket)
        .where(
            ValidatorTicket.validator_hotkey == validator_hotkey,
            ValidatorTicket.status == TicketStatus.ISSUED,
            ValidatorTicket.deadline > now,
        )
        .order_by(ValidatorTicket.slot_id)
    )
    return list(rows)


async def mark_ticket_scored(
    session: AsyncSession,
    *,
    agent_id: UUID,
    validator_hotkey: str,
    bench_version: int = MIN_SCOREABLE_BENCH_VERSION,
) -> None:
    """Mark the validator's ticket for the agent ``scored`` (slot spent). No-op
    if there is no ticket row (e.g. a legacy score predating ticketing)."""
    ticket = await session.get(
        ValidatorTicket, (agent_id, bench_version, validator_hotkey)
    )
    if ticket is not None:
        ticket.status = TicketStatus.SCORED
