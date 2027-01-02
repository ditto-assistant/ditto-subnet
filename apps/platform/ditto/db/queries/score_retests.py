"""Append-only score re-tests with slot-scoped execution ownership.

The score stays canonical while an operator request waits in the audit log.
Ordinary re-tests remain single-flight. Activation-critical v9 contract repair
may use several distinct free slots on one validator; the validator advisory
lock still serializes queue promotion and preserves deterministic FIFO order.
"""

from __future__ import annotations

from collections.abc import Callable, Collection
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid5

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ditto.api_models.agent_status import AgentStatus
from ditto.api_models.scoring_lease_settings import DEFAULT_SCORING_TICKET_TTL
from ditto.api_models.ticket_status import TicketPurpose, TicketStatus
from ditto.db.models import (
    Agent,
    BenchmarkRollout,
    BenchmarkRolloutMember,
    ConfirmationBundleTicket,
    InferenceGrant,
    Score,
    ScoreAuditEntry,
    ValidatorTicket,
)
from ditto.db.queries.audit import (
    EVENT_SCORE_INVALIDATED,
    EVENT_SCORE_RETEST_QUEUED,
    EVENT_SCORE_RETEST_RELEASED,
    EVENT_SCORE_RETEST_REQUESTED,
    append_audit_entry,
    get_latest_score_retest_event,
    score_retest_event_filter,
)
from ditto.db.queries.benchmark_rollout import (
    MIN_SCOREABLE_BENCH_VERSION,
    ActivationBlockingQuorum,
    activation_blocking_quorum,
    blocking_quorum_lease_available,
)
from ditto.db.queries.lease_liveness import (
    LeaseLiveness,
    lease_liveness,
    record_declined_force_expiry,
    record_lease_revocation,
)
from ditto.db.queries.tickets import release_foreign_dataset_pin
from ditto.db.queries.validator_slot_occupancy import try_lock_validator_slot

# Default only: paired with the canonical scoring TTL and, since #1156, both
# come from the operator's scoring lease revision. Callers pass the resolved
# value as ``ttl``; a promoted replacement stamps it onto its NEW deadline.
REPLACEMENT_TICKET_TTL = DEFAULT_SCORING_TICKET_TTL
V9_CONTRACT_RETEST_BASIS = "v9_contract_mismatch"
DUELING_ROTATION_RETEST_BASIS = "dueling_season_rotation"
"""Bench v16+: a season rotation re-runs the champion and the retest cohort on
the new generator set (``dueling-bench.md`` section 3, "Rotation is a
mini-rollout"). Queued by Platform at season open, champion first, then by
rank; promoted ahead of every other re-test, on any free slot. During an open
rollout a re-score that cannot add a quorum score waits while the validator
can lease an activation-blocking member's missing score instead."""
OUTAGE_VOID_RETEST_BASIS = "provider_outage_void"
"""SN-489: a canonical score whose serving grant shows provider-outage
evidence (:mod:`ditto.db.queries.canonical_outage_voids`). Queued by the
post-outage sweep or an operator void, re-run on the same validator ahead of
ordinary quorum work on any free slot, and never charged to the miner's
attempt budget: the outage was the platform's provider path, not the agent."""
PARALLEL_RETEST_BASES = frozenset(
    {V9_CONTRACT_RETEST_BASIS, DUELING_ROTATION_RETEST_BASIS, OUTAGE_VOID_RETEST_BASIS}
)
"""Typed bases that may run beside ordinary work on otherwise-free slots."""
REPAIR_RETEST_BASES = frozenset({V9_CONTRACT_RETEST_BASIS, OUTAGE_VOID_RETEST_BASIS})
"""Bases that repair one known-bad accepted score rather than re-buy evidence.
The accepted score and its exact run are the authority, so they may run
before quorum (evaluating or ATH-held agents), may re-lease a row a continual
retest left ``expired``, and a failed replacement restores the consumed ticket
and closes instead of stranding the lifecycle."""
EXPIRED_ROW_RELEASE_BASES = REPAIR_RETEST_BASES | {DUELING_ROTATION_RETEST_BASIS}
"""Queued bases that may re-lease a shared ticket row another lane's lapsed
lease left ``expired`` (SN-497). The continual retest lane leases the same
``(agent, version, validator)`` row as the accepted score; when that lease
lapses the row reads ``expired`` although the accepted score and its run are
untouched. Closing a season rotation re-test there left that validator's row
in an older season while the others moved on, splitting a valid quorum across
non-adjacent seasons so no two-season window held it. A rotation re-test
waits out the row's ``retry_after`` cooldown instead of closing."""
MAX_AUTOMATIC_CONTRACT_RETEST_ATTEMPTS = 1
_FINALIZED_STATUSES = (AgentStatus.SCORED, AgentStatus.LIVE)


def _utc(value: datetime) -> datetime:
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


def _agent_retestable(agent: Agent | None, entry: ScoreAuditEntry) -> bool:
    if agent is None:
        return False
    if agent.status in _FINALIZED_STATUSES:
        return True
    # Contract repair is also necessary while a rollout candidate is still
    # accumulating its quorum or held for source review. Statistical outliers
    # require a finalized three-score set, but one already-accepted shadow
    # score is independently known to be non-authoritative and may be replaced
    # without waiting for the other validators or the human review to finish.
    # An outage void is the same: re-issuing the ticket keeps an agent still
    # accumulating its quorum from finalizing on a provider-outage run.
    return entry.payload.get("basis") in REPAIR_RETEST_BASES and agent.status in {
        AgentStatus.EVALUATING,
        AgentStatus.ATH_PENDING_REVIEW,
    }


async def try_lock_validator(session: AsyncSession, validator_hotkey: str) -> bool:
    """Try to serialize ticket ownership changes for one validator.

    Job issuance can reach this queue after it has already locked ordinary
    ticket rows. Waiting here for a transaction that owns this advisory lock
    and is itself waiting for one of those rows creates a classic lock-order
    cycle. A busy queue lock is not lost work: the queued re-test remains
    append-only and the next poll retries promotion.
    """
    if session.get_bind().dialect.name != "postgresql":
        return True
    locked = await session.scalar(
        select(
            func.pg_try_advisory_xact_lock(func.hashtextextended(validator_hotkey, 0))
        )
    )
    return bool(locked)


async def latest_retest_events_for_validator(
    session: AsyncSession, *, validator_hotkey: str
) -> dict[UUID, ScoreAuditEntry]:
    """Return the latest lifecycle entry for every queued/recent agent.

    One row per agent, selected in PostgreSQL: the audit log is append-only,
    and re-reading a validator's whole re-test history on every job poll cost
    the API up to 1.1 MB/s of decoded payloads. Entries come back in ``seq``
    order; every consumer orders by ``seq`` itself.
    """
    entries = (
        await session.scalars(
            select(ScoreAuditEntry)
            .where(
                ScoreAuditEntry.validator_hotkey == validator_hotkey,
                score_retest_event_filter(),
            )
            .distinct(ScoreAuditEntry.agent_id)
            .order_by(ScoreAuditEntry.agent_id, ScoreAuditEntry.seq.desc())
        )
    ).all()
    return {entry.agent_id: entry for entry in sorted(entries, key=lambda e: e.seq)}


async def score_retest_queue_positions(
    session: AsyncSession, *, validator_hotkey: str
) -> dict[UUID, int]:
    latest = await latest_retest_events_for_validator(
        session, validator_hotkey=validator_hotkey
    )
    queued = await _ordered_queued_retests(
        session,
        latest=latest,
        required_basis=None,
    )
    return {entry.agent_id: index for index, entry in enumerate(queued, start=1)}


async def _close_unserviceable(
    session: AsyncSession,
    *,
    entry: ScoreAuditEntry,
    now: datetime,
    reason: str,
) -> None:
    await append_audit_entry(
        session,
        agent_id=entry.agent_id,
        validator_hotkey=entry.validator_hotkey,
        event=EVENT_SCORE_RETEST_RELEASED,
        payload={
            "request_id": entry.payload.get("request_id"),
            "retest_request_id": entry.payload.get("request_id"),
            "actor": "platform:score-retest-queue",
            "reason": reason,
            "bench_version": entry.payload.get("bench_version"),
            "preserved_run_id": entry.payload.get("run_id"),
            "automatic": True,
        },
        recorded_at=now,
    )


async def _requeue_failed_contract_retests(
    session: AsyncSession,
    *,
    validator_hotkey: str,
    latest: dict[UUID, ScoreAuditEntry],
    now: datetime,
) -> bool:
    """Return failed v9 contract and outage-void replacements to their queue.

    A replacement reuses the consumed score ticket. ``fail_job`` therefore
    changes that row to ``expired`` while the append-only lifecycle remains
    ``score_retest_requested``. Without a matching transition the promoter sees
    neither an issued replacement nor a queued one, so the repair disappears
    forever. Restore the accepted score's consumed-ticket state and append a
    fresh queue event. Fail-once policy closes the first failed replacement and
    requires a new operator decision.

    Returns ``True`` when at least one row/audit entry was mutated.
    """
    mutated = False
    for entry in tuple(latest.values()):
        if (
            entry.event != EVENT_SCORE_RETEST_REQUESTED
            or entry.payload.get("basis") not in REPAIR_RETEST_BASES
        ):
            continue
        bench_version = int(entry.payload.get("bench_version", -1))
        ticket = await session.get(
            ValidatorTicket,
            (entry.agent_id, bench_version, validator_hotkey),
            with_for_update=True,
        )
        if ticket is None or ticket.status != TicketStatus.EXPIRED:
            continue
        mutated = True
        # The accepted score is still canonical while its repair is retried or
        # released. Restore the consumed-ticket shape before either transition;
        # leaving it expired would make the preserved score impossible to queue
        # again through the guarded operator endpoint.
        ticket.status = TicketStatus.SCORED
        ticket.retry_after = None
        score = await session.get(
            Score, (entry.agent_id, bench_version, validator_hotkey)
        )
        agent = await session.get(Agent, entry.agent_id)
        if (
            not _agent_retestable(agent, entry)
            or score is None
            or score.run_id != entry.payload.get("run_id")
        ):
            await _close_unserviceable(
                session,
                entry=entry,
                now=now,
                reason="accepted score changed after replacement failure",
            )
            continue

        request_id = entry.payload.get("request_id")
        if request_id is None:
            await _close_unserviceable(
                session,
                entry=entry,
                now=now,
                reason="replacement lifecycle is missing its request id",
            )
            continue
        attempts = int(
            await session.scalar(
                select(func.count(ScoreAuditEntry.seq)).where(
                    ScoreAuditEntry.agent_id == entry.agent_id,
                    ScoreAuditEntry.validator_hotkey == validator_hotkey,
                    ScoreAuditEntry.event == EVENT_SCORE_RETEST_REQUESTED,
                    ScoreAuditEntry.payload["bench_version"].as_integer()
                    == bench_version,
                    ScoreAuditEntry.payload["request_id"].as_string()
                    == str(request_id),
                )
            )
            or 0
        )
        if attempts >= MAX_AUTOMATIC_CONTRACT_RETEST_ATTEMPTS:
            await _close_unserviceable(
                session,
                entry=entry,
                now=now,
                reason="replacement failed once; operator retry required",
            )
            continue

        payload = dict(entry.payload)
        payload.pop("replacement_deadline", None)
        payload["automatic_requeue"] = True
        payload["failed_replacement_attempts"] = attempts
        await append_audit_entry(
            session,
            agent_id=entry.agent_id,
            validator_hotkey=validator_hotkey,
            event=EVENT_SCORE_RETEST_QUEUED,
            payload=payload,
            recorded_at=now,
        )
    return mutated


async def _has_lapsed_replacement(
    session: AsyncSession,
    *,
    validator_hotkey: str,
    latest: dict[UUID, ScoreAuditEntry],
) -> bool:
    """Whether an active re-test's replacement row already reads ``expired``.

    An unlocked status read, made only for ``score_retest_requested``
    lifecycles (rare: an operator action). It lets every re-test lane on this
    validator settle the lapse, not only the lane of the re-test's own basis.
    """
    for entry in latest.values():
        if entry.event != EVENT_SCORE_RETEST_REQUESTED:
            continue
        status = await session.scalar(
            select(ValidatorTicket.status).where(
                ValidatorTicket.agent_id == entry.agent_id,
                ValidatorTicket.bench_version
                == int(entry.payload.get("bench_version", -1)),
                ValidatorTicket.validator_hotkey == validator_hotkey,
            )
        )
        if status == TicketStatus.EXPIRED:
            return True
    return False


def _lapsed_replacement_reason(entry: ScoreAuditEntry, ticket: ValidatorTicket) -> str:
    """Name how the replacement lease ended: its deadline, or a failure.

    The overdue sweep leaves the deadline the replacement was promoted with;
    ``fail_job`` moves it to the moment the validator reported the failure.
    """
    promoted = entry.payload.get("replacement_deadline")
    try:
        promoted_deadline = (
            None if promoted is None else _utc(datetime.fromisoformat(str(promoted)))
        )
    except ValueError:
        promoted_deadline = None
    if promoted_deadline is not None and _utc(ticket.deadline) < promoted_deadline:
        return "replacement run ended before completion"
    return "replacement ticket expired before completion"


async def _close_lapsed_replacements(
    session: AsyncSession,
    *,
    validator_hotkey: str,
    latest: dict[UUID, ScoreAuditEntry],
    now: datetime,
) -> bool:
    """Release ordinary re-tests whose replacement lease ended without a score.

    The repair bases are requeued by :func:`_requeue_failed_contract_retests`.
    Every other basis closes, exactly as the ``issued``-past-deadline branch of
    :func:`activate_next_score_retest` closes it. That branch sees the row only
    while it is still ``issued``. Every job request runs the fleet-wide
    ``expire_overdue_tickets`` sweep first, and ``fail_job`` also writes
    ``expired``, so the row usually reads ``expired`` before this validator's
    lane looks at it. Without this transition the lifecycle stayed
    ``score_retest_requested`` forever. That blocked confirmation and continual
    leases for the (agent, validator) pair, and Backroom kept showing an active
    re-test (#2965). The accepted score is untouched, so the row is restored to
    its consumed ``scored`` shape, as the manual ``release-ticket`` does.

    Returns ``True`` when at least one row/audit entry was mutated.
    """
    mutated = False
    for entry in tuple(latest.values()):
        if (
            entry.event != EVENT_SCORE_RETEST_REQUESTED
            or entry.payload.get("basis") in REPAIR_RETEST_BASES
        ):
            continue
        ticket = await session.get(
            ValidatorTicket,
            (
                entry.agent_id,
                int(entry.payload.get("bench_version", -1)),
                validator_hotkey,
            ),
            with_for_update=True,
        )
        if ticket is None or ticket.status != TicketStatus.EXPIRED:
            continue
        mutated = True
        ticket.status = TicketStatus.SCORED
        ticket.retry_after = None
        await _close_unserviceable(
            session,
            entry=entry,
            now=now,
            reason=_lapsed_replacement_reason(entry, ticket),
        )
    return mutated


async def _rollout_member_positions(
    session: AsyncSession, *, bench_version: int
) -> dict[UUID, int]:
    rollout = await session.scalar(
        select(BenchmarkRollout).where(
            BenchmarkRollout.desired_version == bench_version,
            BenchmarkRollout.status.in_(("collecting", "blocked_ineligible")),
        )
    )
    if rollout is None:
        return {}
    rows = await session.execute(
        select(BenchmarkRolloutMember.agent_id, BenchmarkRolloutMember.position).where(
            BenchmarkRolloutMember.rollout_id == rollout.rollout_id
        )
    )
    return dict(rows.tuples().all())


def _basis_allowed(
    basis: Any,
    *,
    required_basis: str | None,
    excluded_bases: Collection[str],
) -> bool:
    if required_basis is not None and basis != required_basis:
        return False
    return not (excluded_bases and basis in excluded_bases)


def _queued_entries(
    latest: dict[UUID, ScoreAuditEntry],
    *,
    required_basis: str | None,
    excluded_bases: Collection[str] = (),
) -> list[ScoreAuditEntry]:
    return [
        entry
        for entry in latest.values()
        if entry.event == EVENT_SCORE_RETEST_QUEUED
        and _basis_allowed(
            entry.payload.get("basis"),
            required_basis=required_basis,
            excluded_bases=excluded_bases,
        )
    ]


async def _rotation_blocking_quorums(
    session: AsyncSession, entries: list[ScoreAuditEntry]
) -> dict[int, ActivationBlockingQuorum]:
    """The open rollout's blocking members, keyed by its desired version when
    rotation re-tests wait at it; empty outside an open rollout (ordering
    unchanged)."""
    blocking = await activation_blocking_quorum(
        session,
        bench_versions={
            int(entry.payload.get("bench_version", -1))
            for entry in entries
            if entry.payload.get("basis") == DUELING_ROTATION_RETEST_BASIS
        },
    )
    if blocking is None:
        return {}
    return {blocking.rollout.desired_version: blocking}


def _rotation_supplies_missing_score(
    entry: ScoreAuditEntry,
    blocking: dict[int, ActivationBlockingQuorum],
    *,
    score_season_id: UUID | None,
) -> bool:
    """Whether a rotation re-test restores a blocking member's quorum score."""
    quorum = blocking.get(int(entry.payload.get("bench_version", -1)))
    return quorum is not None and quorum.supplies_missing_score(
        entry.agent_id, score_season_id=score_season_id
    )


def _queued_score_season(entry: ScoreAuditEntry) -> UUID | None:
    """The accepted score's season when the rotation re-test was queued (a
    score that changed since closes the re-test stale at promotion)."""
    raw = entry.payload.get("previous_dueling_season_id")
    return None if raw is None else UUID(str(raw))


async def _ordered_queued_retests(
    session: AsyncSession,
    *,
    latest: dict[UUID, ScoreAuditEntry],
    required_basis: str | None,
    excluded_bases: Collection[str] = (),
    blocking: dict[int, ActivationBlockingQuorum] | None = None,
) -> list[ScoreAuditEntry]:
    """Use one ordering contract for issuance and operator-visible positions.

    ``blocking`` (:func:`_rotation_blocking_quorums` of the same entries) is
    read when omitted; issuance passes the one it also defers against.
    """
    queued = _queued_entries(
        latest, required_basis=required_basis, excluded_bases=excluded_bases
    )
    contract_versions = {
        int(entry.payload.get("bench_version", -1))
        for entry in queued
        if entry.payload.get("basis") == V9_CONTRACT_RETEST_BASIS
    }
    rollout_positions: dict[UUID, int] = {}
    for bench_version in contract_versions:
        rollout_positions.update(
            await _rollout_member_positions(session, bench_version=bench_version)
        )
    if blocking is None:
        blocking = await _rotation_blocking_quorums(session, queued)

    def order(entry: ScoreAuditEntry) -> tuple[int, int, int, int]:
        # A season rotation re-test goes first, champion (rank 0) first --
        # except that, during an open rollout, a rotation re-score that
        # restores an activation-blocking member's missing quorum score goes
        # ahead of re-scores that only re-buy evidence.
        if entry.payload.get("basis") == DUELING_ROTATION_RETEST_BASIS:
            return (
                0,
                0
                if _rotation_supplies_missing_score(
                    entry, blocking, score_season_id=_queued_score_season(entry)
                )
                else 1,
                int(entry.payload.get("rotation_rank", 0)),
                entry.seq,
            )
        if entry.agent_id in rollout_positions:
            return (1, 0, rollout_positions[entry.agent_id], entry.seq)
        return (2, 0, entry.seq, entry.seq)

    return sorted(queued, key=order)


def retest_probe_may_enter_lock(
    latest: dict[UUID, ScoreAuditEntry],
    *,
    required_basis: str | None = None,
    excluded_bases: Collection[str] = (),
    skip_agent_ids: Collection[UUID] = (),
) -> bool:
    """Whether an unlocked probe snapshot can enter the locked retest path.

    ``True`` when ``latest`` has any ``score_retest_requested`` entry (any
    basis, because ``_has_lapsed_replacement`` settles lapsed replacements from
    whichever lane polls first) or any non-skipped ``score_retest_queued``
    entry matching ``required_basis`` and not in ``excluded_bases``. Terminal
    entries (``score_invalidated`` and ``score_retest_released``) never enter
    the locked path.
    """
    skip_set = frozenset(skip_agent_ids)
    excluded_set = frozenset(excluded_bases)
    return any(
        entry.event == EVENT_SCORE_RETEST_REQUESTED
        or (
            entry.event == EVENT_SCORE_RETEST_QUEUED
            and agent_id not in skip_set
            and _basis_allowed(
                entry.payload.get("basis"),
                required_basis=required_basis,
                excluded_bases=excluded_set,
            )
        )
        for agent_id, entry in latest.items()
    )


def slot_can_adopt_retest(
    *,
    polling_slot_id: str,
    ticket_slot_id: str,
    eligible_non_reserved_slots: Collection[str],
    funded_slots: Collection[str] | None = None,
) -> bool:
    """Whether ``polling_slot_id`` may adopt a stranded unstarted re-test.

    Only tickets stranded outside ``eligible_non_reserved_slots`` (for example
    a historical ``slot-2`` that is now ``reserved_round``, or ``slot-5``
    outside ``healthy_slots``) are adoptable, so healthy non-reserved slots
    never steal a freshly delivered lease from one another. A polling
    non-reserved slot may adopt any stranded ticket; a funded reserved slot may
    only rescue a ticket stranded outside ``funded_slots`` altogether (such as
    a host-memory unusable slot).
    """
    if ticket_slot_id == polling_slot_id:
        return False
    non_reserved = frozenset(eligible_non_reserved_slots)
    if ticket_slot_id in non_reserved:
        return False
    if polling_slot_id in non_reserved:
        return True
    if funded_slots is not None:
        funded = frozenset(funded_slots)
        return polling_slot_id in funded and ticket_slot_id not in funded
    return False


def _agent_has_complete_screened_image(agent: Agent | None) -> bool:
    return (
        agent is not None
        and agent.screened_image_sha256 is not None
        and agent.screened_image_size_bytes is not None
        and agent.screened_image_id is not None
        and agent.screened_image_ref is not None
        and agent.screened_image_upload_id is not None
        and agent.screened_image_verified_at is not None
    )


async def _find_adoptable_retest(
    session: AsyncSession,
    *,
    validator_hotkey: str,
    slot_id: str,
    now: datetime,
    issued_rows: list[ValidatorTicket],
    issued_retests: list[ValidatorTicket],
    latest: dict[UUID, ScoreAuditEntry],
    supports_version: Callable[[int], bool],
    eligible_non_reserved_slots: Collection[str],
    funded_slots: Collection[str] | None = None,
    active_slots: Collection[str] = (),
    active_agent_ids: Collection[UUID] = (),
    require_screened_image: bool = False,
) -> ValidatorTicket | None:
    """Rebind one unstarted stranded re-test ticket onto ``slot_id`` if safe.

    Caller must already hold ``try_lock_validator`` and ``FOR UPDATE`` on
    ``issued_rows``. Acquires ``try_lock_validator_slot`` (non-blocking, so it
    cannot invert ``issue_ticket``'s slot->row lock order) and re-checks both
    ordinary and confirmation slot occupancy before mutating ``slot_id`` so
    ``validator_tickets_one_issued_per_validator_slot_idx`` is never violated.
    """
    if any(ticket.slot_id == slot_id for ticket in issued_rows):
        return None
    active_slot_set = frozenset(active_slots)
    active_agent_set = frozenset(active_agent_ids)
    candidates = sorted(
        (
            ticket
            for ticket in issued_retests
            if ticket.first_reported_at is None
            and ticket.slot_id not in active_slot_set
            and ticket.agent_id not in active_agent_set
            and slot_can_adopt_retest(
                polling_slot_id=slot_id,
                ticket_slot_id=ticket.slot_id,
                eligible_non_reserved_slots=eligible_non_reserved_slots,
                funded_slots=funded_slots,
            )
        ),
        key=lambda item: (_utc(item.issued_at), item.agent_id),
    )
    if not candidates:
        return None
    if not await try_lock_validator_slot(
        session, validator_hotkey=validator_hotkey, slot_id=slot_id
    ):
        return None
    # Re-check slot occupancy after acquiring the slot advisory lock in case a
    # concurrent generator-round, canary, or confirmation allocator committed a
    # lease on ``slot_id`` right before we took it.
    if (
        await session.scalar(
            select(ValidatorTicket.agent_id)
            .where(
                ValidatorTicket.validator_hotkey == validator_hotkey,
                ValidatorTicket.slot_id == slot_id,
                ValidatorTicket.status == TicketStatus.ISSUED,
            )
            .limit(1)
        )
        is not None
    ):
        return None
    if (
        await session.scalar(
            select(ConfirmationBundleTicket.ticket_id)
            .where(
                ConfirmationBundleTicket.validator_hotkey == validator_hotkey,
                ConfirmationBundleTicket.slot_id == slot_id,
                ConfirmationBundleTicket.status == "issued",
                ConfirmationBundleTicket.deadline > now,
            )
            .limit(1)
        )
        is not None
    ):
        return None
    for candidate in candidates:
        lifecycle = latest.get(candidate.agent_id)
        if (
            lifecycle is None
            or lifecycle.event != EVENT_SCORE_RETEST_REQUESTED
            or int(lifecycle.payload.get("bench_version", -1))
            != candidate.bench_version
        ):
            continue
        deadline = _utc(candidate.deadline)
        if deadline <= now or not supports_version(candidate.bench_version):
            continue
        # An InferenceGrant for this exact lease deadline is minted only when
        # ``request_job`` actually delivers the lease to a validator slot.
        # Refusing adoption once a grant exists prevents stealing a lease from
        # a slot that already claimed it and has not yet sent its first progress
        # heartbeat.
        grant_exists = (
            await session.scalar(
                select(InferenceGrant.grant_id)
                .where(
                    InferenceGrant.agent_id == candidate.agent_id,
                    InferenceGrant.bench_version == candidate.bench_version,
                    InferenceGrant.validator_hotkey == validator_hotkey,
                    InferenceGrant.ticket_deadline == deadline,
                )
                .limit(1)
            )
            is not None
        )
        if grant_exists:
            continue
        if require_screened_image:
            agent = await session.get(Agent, candidate.agent_id)
            if not _agent_has_complete_screened_image(agent):
                continue
        candidate.slot_id = slot_id
        await session.flush()
        return candidate
    return None


async def adopt_stranded_score_retest(
    session: AsyncSession,
    *,
    validator_hotkey: str,
    now: datetime,
    supports_version: Callable[[int], bool],
    slot_id: str,
    eligible_non_reserved_slots: Collection[str],
    funded_slots: Collection[str] | None = None,
    active_slots: Collection[str] = (),
    active_agent_ids: Collection[UUID] = (),
    require_screened_image: bool = False,
    required_basis: str | None = None,
    excluded_bases: Collection[str] = (),
    prefetched_latest: dict[UUID, ScoreAuditEntry] | None = None,
) -> ValidatorTicket | None:
    """Adopt an already-issued unstarted re-test stranded on an ineligible slot.

    Never promotes a queued re-test (keeping queued statistical outliers behind
    ordinary quorum work) and returns ``None`` with zero locks when no active
    ``score_retest_requested`` lifecycle exists for ``validator_hotkey``.
    """
    probe = (
        prefetched_latest
        if prefetched_latest is not None
        else await latest_retest_events_for_validator(
            session, validator_hotkey=validator_hotkey
        )
    )
    excluded_set = frozenset(excluded_bases)
    if not any(
        entry.event == EVENT_SCORE_RETEST_REQUESTED
        and _basis_allowed(
            entry.payload.get("basis"),
            required_basis=required_basis,
            excluded_bases=excluded_set,
        )
        for entry in probe.values()
    ):
        return None
    if not await try_lock_validator(session, validator_hotkey):
        return None
    latest = await latest_retest_events_for_validator(
        session, validator_hotkey=validator_hotkey
    )
    issued_rows = list(
        (
            await session.scalars(
                select(ValidatorTicket)
                .where(
                    ValidatorTicket.validator_hotkey == validator_hotkey,
                    ValidatorTicket.status == TicketStatus.ISSUED,
                )
                .with_for_update()
            )
        ).all()
    )
    issued_retests = [
        ticket
        for ticket in issued_rows
        if ticket.purpose == TicketPurpose.CANONICAL_QUORUM
        and ticket.purpose_revision > 0
        if (lifecycle := latest.get(ticket.agent_id)) is not None
        and lifecycle.event == EVENT_SCORE_RETEST_REQUESTED
        and _basis_allowed(
            lifecycle.payload.get("basis"),
            required_basis=required_basis,
            excluded_bases=excluded_set,
        )
    ]
    return await _find_adoptable_retest(
        session,
        validator_hotkey=validator_hotkey,
        slot_id=slot_id,
        now=now,
        issued_rows=issued_rows,
        issued_retests=issued_retests,
        latest=latest,
        supports_version=supports_version,
        eligible_non_reserved_slots=eligible_non_reserved_slots,
        funded_slots=funded_slots,
        active_slots=active_slots,
        active_agent_ids=active_agent_ids,
        require_screened_image=require_screened_image,
    )


async def activate_next_score_retest(
    session: AsyncSession,
    *,
    validator_hotkey: str,
    now: datetime,
    supports_version: Callable[[int], bool],
    validator_running_benchmark: bool = False,
    slot_id: str = "slot-0",
    required_basis: str | None = None,
    excluded_bases: Collection[str] = (),
    allow_parallel_ordinary: bool = False,
    allow_parallel_contract_retests: bool = False,
    ttl: timedelta = REPLACEMENT_TICKET_TTL,
    skip_agent_ids: Collection[UUID] = (),
    prefetched_latest: dict[UUID, ScoreAuditEntry] | None = None,
    eligible_non_reserved_slots: Collection[str] | None = None,
    funded_slots: Collection[str] | None = None,
    active_slots: Collection[str] = (),
    active_agent_ids: Collection[UUID] = (),
    require_screened_image: bool = False,
) -> ValidatorTicket | None:
    """Resume the active re-test or promote the oldest runnable queued item.

    Must be called inside a transaction. Stale requests close append-only and
    never mutate the accepted score. By default an unrelated live assignment
    keeps all queued requests waiting. Activation-critical contract repair may
    explicitly use otherwise-free slots alongside ordinary rollout work and
    other contract repairs. Each slot still owns at most one lease, and the
    advisory lock serializes promotion so one queue entry cannot be claimed
    twice by concurrent slot polls.
    """
    if (
        allow_parallel_ordinary or allow_parallel_contract_retests
    ) and required_basis not in PARALLEL_RETEST_BASES:
        raise ValueError(
            "parallel execution is reserved for v9 contract, dueling "
            "rotation and provider-outage void retests"
        )
    # Look before locking. A validator with no re-test lifecycle at all cannot
    # reach any mutating branch below -- `issued` needs a REQUESTED entry and
    # `queued` needs a QUEUED one, so an empty history returns None down every
    # path -- and this is the overwhelmingly common case: re-tests are an
    # operator action, and on prod exactly one hotkey has ever had one.
    #
    # It is not a free no-op, though, and that is the point. Taking the locks
    # first meant every score submission ended by widening its lock footprint
    # from "my one ticket" to a validator-wide `SELECT ... FOR UPDATE` over
    # every issued ticket that hotkey holds, acquired LAST -- after the
    # transaction already held the agent row and its own ticket row. The
    # issuance path guards a *narrower* key (`validator:slot`, not `validator`),
    # so the two do not exclude each other and the orders invert. Postgres broke
    # the resulting cycle the only way it can: by aborting one side, which on
    # this path is a 500 that throws away a finished 90-minute run and bills the
    # miner a `scoring_error` for it.
    #
    # This read is unlocked, so a re-test queued concurrently may be missed.
    # That is safe by construction: the queueing transaction runs its own
    # activation under the lock, and any later job request or score submission
    # picks it up. Losing a lock a caller cannot use is not a lost re-test.
    probe = (
        prefetched_latest
        if prefetched_latest is not None
        else await latest_retest_events_for_validator(
            session, validator_hotkey=validator_hotkey
        )
    )
    # A replacement whose row the overdue sweep or ``fail_job`` already
    # expired is settled by whichever lane polls first. The ordinary lane runs
    # only on an idle validator outside a rollout, so waiting for the
    # re-test's own lane could strand the lifecycle indefinitely.
    # ``_has_lapsed_replacement`` checks all REQUESTED entries across all bases
    # and short-circuits with zero DB queries when none are REQUESTED.
    lapsed = await _has_lapsed_replacement(
        session, validator_hotkey=validator_hotkey, latest=probe
    )
    skip_set = frozenset(skip_agent_ids)
    excluded_set = frozenset(excluded_bases)
    active_probe = {
        agent_id: entry
        for agent_id, entry in probe.items()
        if (
            entry.event == EVENT_SCORE_RETEST_REQUESTED
            or (entry.event == EVENT_SCORE_RETEST_QUEUED and agent_id not in skip_set)
        )
        and _basis_allowed(
            entry.payload.get("basis"),
            required_basis=required_basis,
            excluded_bases=excluded_set,
        )
    }
    if not active_probe and not lapsed:
        return None

    if not await try_lock_validator(session, validator_hotkey):
        return None
    # Re-read under the lock; the unlocked probe above decides only whether
    # there is anything worth locking for, never what to do with it.
    latest = await latest_retest_events_for_validator(
        session, validator_hotkey=validator_hotkey
    )
    # Lock every issued ticket BEFORE either cleanup below appends to the audit
    # chain. ``submit_score`` holds its own ticket row and then takes the
    # transaction-scoped audit-chain lock, so taking the audit lock first and
    # the issued rows after would wait on a scorer that is waiting on us, and
    # Postgres would abort one side (a 500 that discards a finished run). The
    # cleanups only move ``expired`` rows back to ``scored``, so they never
    # change which rows are ``issued``: this set is still exact afterwards.
    issued_rows = list(
        (
            await session.scalars(
                select(ValidatorTicket)
                .where(
                    ValidatorTicket.validator_hotkey == validator_hotkey,
                    ValidatorTicket.status == TicketStatus.ISSUED,
                )
                .with_for_update()
            )
        ).all()
    )
    requeued = await _requeue_failed_contract_retests(
        session,
        validator_hotkey=validator_hotkey,
        latest=latest,
        now=now,
    )
    closed = await _close_lapsed_replacements(
        session,
        validator_hotkey=validator_hotkey,
        latest=latest,
        now=now,
    )
    if requeued or closed:
        latest = await latest_retest_events_for_validator(
            session, validator_hotkey=validator_hotkey
        )

    issued_retests = [
        ticket
        for ticket in issued_rows
        if ticket.purpose == TicketPurpose.CANONICAL_QUORUM
        and ticket.purpose_revision > 0
        if (lifecycle := latest.get(ticket.agent_id)) is not None
        and lifecycle.event == EVENT_SCORE_RETEST_REQUESTED
        and _basis_allowed(
            lifecycle.payload.get("basis"),
            required_basis=required_basis,
            excluded_bases=excluded_set,
        )
    ]
    issued = next(
        (ticket for ticket in issued_retests if ticket.slot_id == slot_id), None
    )
    if issued is None and eligible_non_reserved_slots is not None:
        issued = await _find_adoptable_retest(
            session,
            validator_hotkey=validator_hotkey,
            slot_id=slot_id,
            now=now,
            issued_rows=issued_rows,
            issued_retests=issued_retests,
            latest=latest,
            supports_version=supports_version,
            eligible_non_reserved_slots=eligible_non_reserved_slots,
            funded_slots=funded_slots,
            active_slots=active_slots,
            active_agent_ids=active_agent_ids,
            require_screened_image=require_screened_image,
        )
    # Retests remain serialized behind every live ticket by default. A typed,
    # activation-critical caller may share the validator with ordinary work and
    # other contract repairs. Ownership stays slot-scoped: a poll resumes only
    # the repair already bound to its own slot and can never displace another
    # live lease.
    if issued_rows and issued is None and not allow_parallel_ordinary:
        return None
    if issued_retests and issued is None and not allow_parallel_contract_retests:
        return None
    if issued is None and any(ticket.slot_id == slot_id for ticket in issued_rows):
        return None
    if issued is not None:
        if issued.slot_id != slot_id:
            return None
        lifecycle = latest.get(issued.agent_id)
        if (
            lifecycle is not None
            and lifecycle.event == EVENT_SCORE_RETEST_REQUESTED
            and int(lifecycle.payload.get("bench_version", -1)) == issued.bench_version
        ):
            deadline = issued.deadline
            if deadline.tzinfo is None:
                deadline = deadline.replace(tzinfo=UTC)
            if deadline > now and supports_version(issued.bench_version):
                return issued
            liveness = LeaseLiveness(idle=True, reason="lease_deadline_passed")
            if deadline > now:
                # The lease has not expired; the validator merely stopped
                # advertising this benchmark version. Closing it here ends a run
                # that may still be scoring, so it needs the same positive proof
                # of idleness the issuance lanes now require -- an absent slot in
                # a capacity blob that can silently freeze is not proof.
                liveness = await lease_liveness(
                    session,
                    ticket=issued,
                    validator_hotkey=validator_hotkey,
                    slot_id=slot_id,
                    now=now,
                    running_benchmark_reported=validator_running_benchmark,
                )
                if not liveness.idle:
                    record_declined_force_expiry(
                        ticket=issued, liveness=liveness, context="score_retest"
                    )
                    return None
            await record_lease_revocation(
                session,
                ticket=issued,
                now=now,
                liveness=liveness,
                context="score_retest",
                action="closed_unserviceable",
                requested_bench_version=issued.bench_version,
            )
            issued.status = TicketStatus.SCORED
            issued.retry_after = None
            await _close_unserviceable(
                session,
                entry=lifecycle,
                now=now,
                reason=(
                    "replacement ticket expired before completion"
                    if deadline <= now
                    else "validator no longer advertises this benchmark version"
                ),
            )
            await session.flush()
        else:
            return None

    blocking = await _rotation_blocking_quorums(
        session,
        _queued_entries(
            latest, required_basis=required_basis, excluded_bases=excluded_set
        ),
    )
    queued = await _ordered_queued_retests(
        session,
        latest=latest,
        required_basis=required_basis,
        excluded_bases=excluded_set,
        blocking=blocking,
    )
    # Per open-rollout version: may this validator lease a blocking member's
    # missing quorum score right now? Read once, only if a re-score asks.
    blocking_lease_here: dict[int, bool] = {}
    skip_set = frozenset(skip_agent_ids)
    for entry in queued:
        if entry.agent_id in skip_set:
            continue
        bench_version = int(entry.payload.get("bench_version", -1))
        # The floor comes first, and it is a different KIND of check from the
        # one below it. ``supports_version`` asks what this validator says it
        # can run; that is capability, and it happened to keep retired eras out
        # only because no modern validator advertises v6. Capability is not
        # policy: a validator that did advertise it would have re-leased a dead
        # era through this path, which is an UPDATE and so was never seen by
        # the ticket INSERT guard. The database refuses the re-lease now; this
        # skips it before it gets there.
        if bench_version < MIN_SCOREABLE_BENCH_VERSION:
            await _close_unserviceable(
                session,
                entry=entry,
                now=now,
                reason=f"benchmark v{bench_version} is retired",
            )
            continue
        if not supports_version(bench_version):
            continue
        agent = await session.get(Agent, entry.agent_id)
        ticket = await session.get(
            ValidatorTicket,
            (entry.agent_id, bench_version, validator_hotkey),
            with_for_update=True,
        )
        score = await session.get(
            Score, (entry.agent_id, bench_version, validator_hotkey)
        )
        stale_reason = None
        if not _agent_retestable(agent, entry):
            stale_reason = "submission is no longer scoreable for this re-test"
        elif ticket is None:
            stale_reason = "accepted score ticket is no longer reusable"
        elif (
            ticket.status == TicketStatus.ISSUED
            and entry.payload.get("basis") in PARALLEL_RETEST_BASES
        ):
            # Continual evidence reuses the same (agent, version, validator)
            # ticket row as the accepted canonical score. A contract repair
            # queued while that work is live must wait for the lease instead
            # of closing merely because the mutable row no longer says
            # ``scored``. The accepted score and exact run below remain the
            # authority for whether this repair is still valid.
            continue
        elif ticket.status != TicketStatus.SCORED and not (
            ticket.status == TicketStatus.EXPIRED
            and entry.payload.get("basis") in EXPIRED_ROW_RELEASE_BASES
        ):
            stale_reason = "accepted score ticket is no longer reusable"
        elif score is None or score.run_id != entry.payload.get("run_id"):
            stale_reason = "accepted score changed while the request was queued"
        elif entry.payload.get("basis") == DUELING_ROTATION_RETEST_BASIS:
            stale_reason = await _rotation_retest_stale_reason(
                session, entry=entry, score=score
            )
        if stale_reason is not None:
            await _close_unserviceable(
                session, entry=entry, now=now, reason=stale_reason
            )
            continue
        assert ticket is not None
        if (
            ticket.status == TicketStatus.EXPIRED
            and entry.payload.get("basis") == DUELING_ROTATION_RETEST_BASIS
            and ticket.retry_after is not None
            and _utc(ticket.retry_after) > now
        ):
            # SN-497: another lane's lease on this shared row just lapsed.
            # Keep the rotation re-test queued through that lease's cooldown;
            # the season boundary closes it if the season ends first.
            continue
        if (
            entry.payload.get("basis") == DUELING_ROTATION_RETEST_BASIS
            and bench_version in blocking
            and not _rotation_supplies_missing_score(
                entry,
                blocking,
                score_season_id=None if score is None else score.dueling_season_id,
            )
        ):
            # An open rollout's activation waits on priority members that
            # still lack a quorum score. A re-score of a member whose row
            # already counts cannot move that gate, so it never takes a slot
            # this validator could give a blocking member's missing score:
            # it stays queued and runs once that lease is out (the rollout
            # lane issues it on this same poll).
            if bench_version not in blocking_lease_here:
                blocking_lease_here[
                    bench_version
                ] = await blocking_quorum_lease_available(
                    session,
                    blocking=blocking[bench_version],
                    validator_hotkey=validator_hotkey,
                    now=now,
                )
            if blocking_lease_here[bench_version]:
                continue

        assert ticket is not None
        deadline = now + ttl
        release_foreign_dataset_pin(ticket)
        if entry.payload.get("basis") == DUELING_ROTATION_RETEST_BASIS:
            # The row still pins the last season's slice for this run seed;
            # a rotation re-test must take the open season's slice instead.
            ticket.dueling_season_id = None
            ticket.slice_sha256 = None
        ticket.status = TicketStatus.ISSUED
        ticket.purpose = TicketPurpose.CANONICAL_QUORUM
        ticket.purpose_revision += 1
        ticket.legacy_completion_allowed = False
        ticket.slot_id = slot_id
        ticket.issued_at = now
        ticket.deadline = deadline
        parked_epoch = ticket.provider_outage_epoch
        if parked_epoch is not None:
            ticket.provider_outage_attempted_epoch = parked_epoch
        elif entry.payload.get("basis") != OUTAGE_VOID_RETEST_BASIS:
            # An outage void's replacement is not charged: the voided run
            # measured the platform's provider outage, not the agent.
            ticket.attempt_count += 1
        ticket.provider_outage_epoch = None
        ticket.retry_after = None
        ticket.first_reported_at = None
        payload = dict(entry.payload)
        payload["replacement_deadline"] = deadline.isoformat()
        await append_audit_entry(
            session,
            agent_id=entry.agent_id,
            validator_hotkey=validator_hotkey,
            event=EVENT_SCORE_RETEST_REQUESTED,
            payload=payload,
            recorded_at=now,
        )
        await session.flush()
        return ticket
    await session.flush()
    return None


async def _rotation_retest_stale_reason(
    session: AsyncSession, *, entry: ScoreAuditEntry, score: Score
) -> str | None:
    """Why a queued season rotation re-test no longer applies, or None."""
    from ditto.api_server.dueling_seasons import open_season

    season = await open_season(session, int(entry.payload.get("bench_version", -1)))
    if season is None or str(season.id) != entry.payload.get("dueling_season_id"):
        return "the dueling season it was queued for is no longer open"
    if score.dueling_season_id == season.id:
        return ROTATION_ALREADY_CURRENT_REASON
    return None


ROTATION_ALREADY_CURRENT_REASON = "the score is already from the open dueling season"
"""The one automatic close of a rotation re-test that is not a missed
re-score: the validator's accepted score is already from the open season."""


CATCH_UP_SOURCE_BOARD = "board"
"""A paid or public top-five agent within ``season_catchup_max_agents``."""
CATCH_UP_SOURCE_BOARD_OVERFLOW = "board_overflow"
"""A board agent past ``season_catchup_max_agents``, within the catch-up budget."""
CATCH_UP_SOURCE_OFF_BOARD = "off_board"
"""A scored agent off the board whose in-window scores expire (or expired),
within the catch-up budget; at most once per agent and bench version."""
CATCH_UP_SOURCE_ATH_CLEAR = "ath_clear"
"""An ATH hold was cleared while the agent's scores sat outside the open
season: the hold kept it off the board, so the platform re-scores it."""
CATCH_UP_SOURCE_STALE_QUORUM = "stale_quorum"
"""An agent finalized evaluating->scored with 1-2 scores from already-expired
dueling seasons, leaving it below quorum in the active season window; the
platform refreshes only the expired-season score(s) into the open season."""
CATCH_UP_SOURCES = frozenset(
    {
        CATCH_UP_SOURCE_BOARD,
        CATCH_UP_SOURCE_BOARD_OVERFLOW,
        CATCH_UP_SOURCE_OFF_BOARD,
        CATCH_UP_SOURCE_ATH_CLEAR,
        CATCH_UP_SOURCE_STALE_QUORUM,
    }
)
_CATCH_UP_ACTOR_REASON = {
    CATCH_UP_SOURCE_BOARD: (
        "platform:dueling-season-catchup",
        "dueling season catch-up: no score in the closed season",
    ),
    CATCH_UP_SOURCE_BOARD_OVERFLOW: (
        "platform:dueling-season-catchup",
        "dueling season catch-up: board agent past the catch-up cap, within budget",
    ),
    CATCH_UP_SOURCE_OFF_BOARD: (
        "platform:dueling-season-catchup",
        "dueling season catch-up: off-board agent whose window scores expire",
    ),
    CATCH_UP_SOURCE_ATH_CLEAR: (
        "platform:ath-clear-retest",
        "ATH hold cleared: re-score on the open season so the hold cannot expire it",
    ),
    CATCH_UP_SOURCE_STALE_QUORUM: (
        "platform:stale-quorum-retest",
        "finalized across an expired dueling season: refresh expired score(s) "
        "into the open season",
    ),
}


def rotation_request_id(season_id: UUID, agent_id: UUID, validator_hotkey: str) -> UUID:
    """The deterministic request id of one season's rotation re-test."""
    return uuid5(season_id, f"dueling-rotation:{agent_id}:{validator_hotkey}")


async def queue_dueling_rotation_retests(
    session: AsyncSession,
    *,
    season_id: UUID,
    bench_version: int,
    cohort: list[UUID],
    now: datetime,
    catch_up: bool = False,
    first_rank: int = 0,
    catch_up_source: str | None = None,
    extra_payload: dict[str, Any] | None = None,
    keep_season_ids: Collection[UUID] | None = None,
) -> dict[str, int]:
    """Queue one rotation re-test per accepted score of every cohort member.

    ``cohort`` is the champion first, then the retest cohort by rank. With
    ``catch_up`` the members are a season-boundary catch-up
    (:func:`ditto.api_server.dueling_seasons.queue_catchup_retests`), ranked
    from ``first_rank`` so they queue behind the opening cohort, and tagged
    ``catch_up`` so their spend is told apart. ``catch_up_source`` says why
    (:data:`CATCH_UP_SOURCES`; ``board`` when omitted); ``extra_payload`` is
    merged into each queued entry (the ATH review that cleared a hold). Every
    ``(agent, validator)`` score at ``bench_version`` from another season is
    queued behind nothing (:func:`_ordered_queued_retests` puts rotation work
    first); a score already in ``season_id``, a live ticket, or an open
    re-test of another basis is left alone. A rotation re-test still waiting
    from an earlier season is closed and replaced. Idempotent per season: the
    request id is derived from ``(season, agent, validator)``. Caller commits.
    """
    source = (catch_up_source or CATCH_UP_SOURCE_BOARD) if catch_up else None
    if source is not None and source not in CATCH_UP_SOURCES:
        raise ValueError(f"unknown catch-up source {source!r}")
    actor, reason = (
        _CATCH_UP_ACTOR_REASON[source]
        if source is not None
        else (
            "platform:dueling-season-rotation",
            "dueling season rotation: re-score on the new set",
        )
    )
    counts = {"queued": 0, "already_current": 0, "busy": 0, "replaced": 0}
    keep_seasons = (
        {season_id} if keep_season_ids is None else (set(keep_season_ids) | {season_id})
    )
    for rank, agent_id in enumerate(dict.fromkeys(cohort), start=first_rank):
        rows = list(
            (
                await session.execute(
                    select(
                        Score.validator_hotkey,
                        Score.run_id,
                        Score.dueling_season_id,
                    ).where(
                        Score.agent_id == agent_id,
                        Score.bench_version == bench_version,
                    )
                )
            ).all()
        )
        for validator_hotkey, run_id, scored_season in sorted(rows):
            if scored_season in keep_seasons:
                counts["already_current"] += 1
                continue
            request_id = rotation_request_id(season_id, agent_id, validator_hotkey)
            latest = await get_latest_score_retest_event(
                session, agent_id=agent_id, validator_hotkey=validator_hotkey
            )
            if latest is not None and latest.payload.get("request_id") == str(
                request_id
            ):
                continue  # already queued (or run) for this season
            if retest_is_open(latest):
                assert latest is not None
                ticket = await session.get(
                    ValidatorTicket, (agent_id, bench_version, validator_hotkey)
                )
                running = (
                    latest.event == EVENT_SCORE_RETEST_REQUESTED
                    and ticket is not None
                    and ticket.status == TicketStatus.ISSUED
                )
                if (
                    latest.payload.get("basis") != DUELING_ROTATION_RETEST_BASIS
                    or running
                ):
                    counts["busy"] += 1
                    continue
                # An earlier season's rotation re-test still queued, or one
                # whose lease already ended without a score: replace it.
                await _close_unserviceable(
                    session,
                    entry=latest,
                    now=now,
                    reason="a newer dueling season rotation replaced this re-test",
                )
                counts["replaced"] += 1
            await append_audit_entry(
                session,
                agent_id=agent_id,
                validator_hotkey=validator_hotkey,
                event=EVENT_SCORE_RETEST_QUEUED,
                payload={
                    # Caller metadata first: it can never replace the
                    # deterministic idempotency key or any core field.
                    **(extra_payload or {}),
                    "request_id": str(request_id),
                    "actor": actor,
                    "reason": reason,
                    "basis": DUELING_ROTATION_RETEST_BASIS,
                    "bench_version": bench_version,
                    "run_id": run_id,
                    "dueling_season_id": str(season_id),
                    "previous_dueling_season_id": (
                        None if scored_season is None else str(scored_season)
                    ),
                    "rotation_rank": rank,
                    "catch_up": catch_up,
                    **({"catch_up_source": source} if source is not None else {}),
                    "automatic": True,
                },
                recorded_at=now,
            )
            counts["queued"] += 1
    return counts


def retest_is_open(entry: ScoreAuditEntry | None) -> bool:
    return entry is not None and entry.event in {
        EVENT_SCORE_RETEST_QUEUED,
        EVENT_SCORE_RETEST_REQUESTED,
    }


def retest_is_active(entry: ScoreAuditEntry | None) -> bool:
    return entry is not None and entry.event == EVENT_SCORE_RETEST_REQUESTED


def retest_is_queued(entry: ScoreAuditEntry | None) -> bool:
    return entry is not None and entry.event == EVENT_SCORE_RETEST_QUEUED


__all__ = [
    "EVENT_SCORE_INVALIDATED",
    "REPLACEMENT_TICKET_TTL",
    "REPAIR_RETEST_BASES",
    "EXPIRED_ROW_RELEASE_BASES",
    "ROTATION_ALREADY_CURRENT_REASON",
    "MAX_AUTOMATIC_CONTRACT_RETEST_ATTEMPTS",
    "OUTAGE_VOID_RETEST_BASIS",
    "V9_CONTRACT_RETEST_BASIS",
    "activate_next_score_retest",
    "adopt_stranded_score_retest",
    "latest_retest_events_for_validator",
    "retest_probe_may_enter_lock",
    "slot_can_adopt_retest",
    "try_lock_validator",
    "retest_is_active",
    "retest_is_open",
    "retest_is_queued",
    "score_retest_queue_positions",
]
