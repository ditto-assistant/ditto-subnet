"""Queries against the ``agents`` table.

Writes (``insert_agent``) and reads (``get_latest_agent_by_hotkey``,
``get_agent_by_id``) sit together because the table is small and the
two surfaces share their dispatch on the ORM model.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

from sqlalchemy import (
    ColumnElement,
    Text,
    case,
    cast,
    false,
    func,
    literal,
    or_,
    select,
    text,
    true,
)
from sqlalchemy.exc import IntegrityError as SAIntegrityError
from sqlalchemy.orm import aliased, undefer_group

from ditto.api_models.agent_status import AgentStatus
from ditto.db.builtin_oracle import is_submission
from ditto.db.errors import IntegrityError as DbIntegrityError
from ditto.db.models import (
    Agent,
    BenchmarkRollout,
    EvaluationPayment,
    Score,
    ScreeningAttempt,
    SubmissionRetirement,
    ValidatorQueueWithdrawal,
)
from ditto.db.queries.benchmark_admission import (
    admission_rollout_for_active_version,
    benchmark_admission_predicate,
    previous_era_scored_agent_ids,
    previous_era_scored_predicate,
    validator_queue_admission_predicate,
)
from ditto.db.queries.owner_submission_cooldown import (
    OwnerCooldownNotice,
    latest_readmission_at,
    lock_owner_cooldown_hotkey,
    owner_override_retry_at,
)
from ditto.db.queries.screening_retry import failed_screening_retry_authorized
from ditto.screener_policy_state import (
    lease_screening_policy_floor,
)

if TYPE_CHECKING:
    from uuid import UUID

    from sqlalchemy.ext.asyncio import AsyncSession


class SubmissionCooldownError(Exception):
    """A miner owner submitted again before its cooldown expired.

    ``owner_override`` is set when an operator per-owner override, not the
    global coldkey cooldown, decides ``retry_at``; the miner-facing message
    says so (without the operator's internal reason).
    """

    def __init__(
        self,
        retry_at: datetime,
        *,
        owner_override: OwnerCooldownNotice | None = None,
    ) -> None:
        self.retry_at = retry_at
        self.owner_override = owner_override
        super().__init__(f"submission cooldown active until {retry_at.isoformat()}")


@dataclass(frozen=True)
class SubmissionCooldownDecision:
    """The binding cooldown for one upload: global, or an owner override."""

    retry_at: datetime
    owner_override: OwnerCooldownNotice | None = None

    def error(self) -> SubmissionCooldownError:
        return SubmissionCooldownError(
            self.retry_at, owner_override=self.owner_override
        )


def _as_aware(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value


# Avoid importing ``queries.scores`` back into the agents module it already
# imports. The public projection is the same fixed k=3 contract as the API.
_PUBLIC_SCORE_QUORUM = 3


async def latest_coldkey_submission_at(
    session: AsyncSession, *, miner_coldkey: str
) -> datetime | None:
    """The coldkey's newest paid upload or admitted readmission (UTC)."""
    latest = await session.scalar(
        select(func.max(Agent.created_at))
        .join(EvaluationPayment, EvaluationPayment.agent_id == Agent.agent_id)
        .where(EvaluationPayment.miner_coldkey == miner_coldkey)
    )
    readmitted = await latest_readmission_at(session, miner_coldkey=miner_coldkey)
    if latest is not None:
        latest = _as_aware(latest)
    if readmitted is not None and (latest is None or readmitted > latest):
        latest = readmitted
    return latest


async def submission_since_reservation_error(
    session: AsyncSession,
    *,
    miner_coldkey: str,
    reserved_at: datetime,
    cooldown: timedelta,
    now: datetime | None = None,
) -> SubmissionCooldownError | None:
    """The cooldown a reservation no longer covers, if any.

    A live reservation was granted while the cooldown was clear, so consuming
    it normally skips the check. But another submission by the same coldkey
    that landed *after* the reservation was issued (an upload, or a
    readmission through the other lane) starts a new cooldown the reservation
    cannot have accounted for. Returns that cooldown's error, or ``None``.
    """
    latest = await latest_coldkey_submission_at(session, miner_coldkey=miner_coldkey)
    if latest is None or latest <= _as_aware(reserved_at):
        return None
    current = _as_aware(now or datetime.now(UTC))
    retry_at = latest + cooldown
    return SubmissionCooldownError(retry_at) if retry_at > current else None


async def get_submission_retry_at(
    session: AsyncSession,
    *,
    miner_coldkey: str,
    cooldown: timedelta,
    now: datetime | None = None,
) -> datetime | None:
    """Return the next allowed submission time, or ``None`` when eligible.

    Measured from the coldkey's newest paid upload or admitted readmission:
    a readmission counts toward, and starts, the same cooldown (SN-485).
    """
    latest = await latest_coldkey_submission_at(session, miner_coldkey=miner_coldkey)
    if latest is None:
        return None

    # SQLite drops timezone metadata while Postgres preserves it. Normalize both
    # before comparing so this query has one contract in tests and production.
    if latest.tzinfo is None:
        latest = latest.replace(tzinfo=UTC)
    current = now or datetime.now(UTC)
    if current.tzinfo is None:
        current = current.replace(tzinfo=UTC)
    retry_at = latest + cooldown
    return retry_at if retry_at > current else None


async def submission_cooldown_decision(
    session: AsyncSession,
    *,
    miner_coldkey: str,
    miner_hotkey: str | None,
    cooldown: timedelta,
    now: datetime | None = None,
) -> SubmissionCooldownDecision | None:
    """The later of the global coldkey cooldown and any owner override.

    ``None`` when the owner may submit now. An operator override (see
    :mod:`ditto.db.queries.owner_submission_cooldown`) can only lengthen the
    wait, never shorten the global one.
    """
    current = now or datetime.now(UTC)
    if current.tzinfo is None:
        current = current.replace(tzinfo=UTC)
    global_retry = await get_submission_retry_at(
        session, miner_coldkey=miner_coldkey, cooldown=cooldown, now=current
    )
    override = await owner_override_retry_at(
        session, miner_coldkey=miner_coldkey, miner_hotkey=miner_hotkey, now=current
    )
    if override is not None and (global_retry is None or override[0] > global_retry):
        return SubmissionCooldownDecision(
            retry_at=override[0], owner_override=override[1]
        )
    if global_retry is not None:
        return SubmissionCooldownDecision(retry_at=global_retry)
    return None


async def enforce_submission_cooldown(
    session: AsyncSession,
    *,
    miner_coldkey: str,
    cooldown: timedelta,
    miner_hotkey: str | None = None,
) -> None:
    """Atomically reserve a coldkey's next submission slot on PostgreSQL.

    The caller must insert the new agent in the same transaction. The
    transaction-scoped advisory lock serializes even the no-existing-row case,
    where a row lock cannot protect two concurrent first submissions.
    """
    if session.get_bind().dialect.name == "postgresql":
        await session.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:coldkey, 0))"),
            {"coldkey": miner_coldkey},
        )
    if miner_hotkey is not None:
        await lock_owner_cooldown_hotkey(session, miner_hotkey)
    decision = await submission_cooldown_decision(
        session,
        miner_coldkey=miner_coldkey,
        miner_hotkey=miner_hotkey,
        cooldown=cooldown,
    )
    if decision is not None:
        raise decision.error()


async def insert_agent(
    session: AsyncSession,
    *,
    agent_id: UUID,
    miner_hotkey: str,
    name: str,
    sha256: str,
    size_bytes: int,
    content_fingerprint: dict | None = None,
    normalized_source_hash: str | None = None,
    prompt_fingerprint: dict | None = None,
    structural_fingerprint: dict | None = None,
    code_embedding: list | None = None,
    code_embed_model: str | None = None,
    shadow: bool = False,
) -> int:
    """Insert one ``agents`` row inside the caller-owned transaction.

    Status is omitted so the schema default ``'uploaded'`` applies; screening
    moves it forward through the state machine. The caller
    runs this together with :func:`insert_evaluation_payment` inside one
    ``async with session.begin():`` block so both rows commit atomically
    (a PK violation on the payment insert rolls the agent insert back).

    ``size_bytes`` is the actual streamed tarball size; it feeds the
    anti-copy near-dup signal (a lightly-tweaked copy has a near-identical
    size + score) and is surfaced in the validator ledger.
    ``content_fingerprint`` (:mod:`ditto.api_server.fingerprint`) is the
    shingle MinHash sketch feeding the gate's content-level signal; ``None``
    when the tarball was unreadable/empty at upload.
    ``normalized_source_hash`` (same module) is the exact-repack hash of the
    canonicalized source feeding the gate's equality signal; ``None`` on the same
    unreadable/empty condition. ``prompt_fingerprint`` (same module) is the
    prompt-surface sketch, stored in shadow mode; ``None`` when the crate carries no
    prompt-length literal or the tarball is unreadable. ``code_embedding`` /
    ``code_embed_model`` are the code-embedding vector and its ``model@revision`` tag
    (see
    :mod:`ditto.api_server.embedding`), stored in shadow mode; ``None`` when the
    embedder is disabled or the embed failed.

    ``shadow`` opts this submission into *shadow mode*: it is graded and screened
    exactly like any other but is forced ineligible, so it never ranks on the
    public board, never earns validator weight, and never counts toward a
    bench-version authority quorum (see :attr:`ditto.db.models.Agent.shadow`).
    Defaults to ``False`` so ordinary uploads are unaffected; a caller that wants
    an unproven or opt-in router graded-without-displacing passes ``True``.

    Raises:
        DbIntegrityError: Any constraint violation on ``agents``
            (UNIQUE ``(agent_id, miner_hotkey)``, NOT NULL violations,
            invalid enum value, etc.). No agents-level constraint is a
            miner-facing action, so the envelope catch-all maps every
            case to HTTP 500.

    Returns:
        The immutable version assigned within this hotkey-and-name series.
    """
    # Serialize one logical agent series on Postgres so concurrent uploads with
    # the same hotkey + name cannot claim the same revision. SQLite tests run
    # single-process; the UNIQUE constraint remains the final invariant on both.
    if session.get_bind().dialect.name == "postgresql":
        series_key = f"{miner_hotkey}:{len(name)}:{name}"
        await session.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:series_key, 0))"),
            {"series_key": series_key},
        )
    version = int(
        (
            await session.scalar(
                select(func.coalesce(func.max(Agent.version), 0) + 1).where(
                    Agent.miner_hotkey == miner_hotkey,
                    Agent.name == name,
                )
            )
        )
        or 1
    )

    row = Agent(
        agent_id=agent_id,
        miner_hotkey=miner_hotkey,
        name=name,
        version=version,
        sha256=sha256,
        size_bytes=size_bytes,
        content_fingerprint=content_fingerprint,
        normalized_source_hash=normalized_source_hash,
        prompt_fingerprint=prompt_fingerprint,
        structural_fingerprint=structural_fingerprint,
        code_embedding=code_embedding,
        code_embed_model=code_embed_model,
        shadow=shadow,
    )
    session.add(row)
    try:
        await session.flush()
    except SAIntegrityError as e:
        raise DbIntegrityError(f"agents insert violated constraint: {e.orig}") from e
    return version


async def resolve_review(
    session: AsyncSession,
    *,
    agent_id: UUID,
    decision: AgentStatus,
) -> Agent | None:
    """Resolve an ``ath_pending_review`` hold, returning the updated agent.

    The anti-copy gate parks a suspicious high-scorer in
    ``ath_pending_review`` (see :mod:`ditto.api_server.scoring_gate`); this
    is the human-review exit that un-holds it. ``decision`` is either
    :attr:`AgentStatus.SCORED` (cleared — the agent re-enters the ledger and
    the validator fold can crown it) or :attr:`AgentStatus.BANNED` (rejected
    — a confirmed copy). Clearing wipes the ``duplicate_of`` / ``review_reason``
    moderation record; banning preserves it as the audit trail.

    Winner-take-all makes a false-positive hold catastrophic (a legitimate
    miner earns nothing while held), so this exit is deliberately manual —
    there is intentionally no auto-timeout release, which a real copy could
    simply wait out.

    Returns ``None`` if no agent has that id. Raises ``ValueError`` if the
    agent is not currently held, or ``decision`` is not one of the two
    allowed targets. Runs inside the caller-owned transaction.
    """
    if decision not in (AgentStatus.SCORED, AgentStatus.BANNED):
        raise ValueError(
            f"resolve_review decision must be scored or banned, got {decision}"
        )
    banning = decision == AgentStatus.BANNED
    if banning:
        from ditto.db.queries.terminal_quarantine_reconciliation import (
            lock_active_quarantines,
        )

        # Screening resolvers lock the quarantine before the agent; keep that
        # order so this ban cannot deadlock against one (ditto-subnet#2038).
        await lock_active_quarantines(session, agent_id=agent_id)
    agent = await session.get(
        Agent, agent_id, with_for_update=True if banning else None
    )
    if agent is None:
        return None
    if agent.status != AgentStatus.ATH_PENDING_REVIEW:
        raise ValueError(f"agent {agent_id} is {agent.status}, not ath_pending_review")
    if banning:
        from ditto.db.queries.benchmark_rollout import preserve_desired_authority

        await preserve_desired_authority(session, now=datetime.now(UTC))
    agent.status = decision
    if decision == AgentStatus.SCORED:
        agent.duplicate_of = None
        agent.review_reason = None
    if banning:
        from ditto.db.queries.terminal_quarantine_reconciliation import (
            TerminalRuling,
            close_quarantines_for_terminal_ruling,
        )

        # A ban must not leave an actionable-looking screening quarantine. This
        # legacy exit never resolves an ath_reviews row, so the ruling it cites
        # is the ban itself on this exact agent and artifact.
        await close_quarantines_for_terminal_ruling(
            session,
            agent=agent,
            ruling=TerminalRuling(
                agent_status=agent.status.value,
                artifact_sha256=agent.sha256,
                ath_review_id=None,
                ath_action_id=None,
                ath_resolved_at=None,
            ),
            source="cli_ban",
            actor="cli:scripts/resolve_review.py",
            reason="Closed by the terminal ban recorded by scripts/resolve_review.py",
            now=datetime.now(UTC),
        )
    await session.flush()
    return agent


async def get_latest_agent_by_hotkey(
    session: AsyncSession,
    *,
    miner_hotkey: str,
) -> Agent | None:
    """Return the most recent ``agents`` row for the given hotkey, or ``None``.

    Orders by ``created_at DESC`` and takes one. Status is unfiltered;
    callers see banned or failed rows if they are the most recent. The
    ``/retrieval/agent-by-hotkey`` endpoint additionally consults
    :func:`ditto.db.queries.bans.is_hotkey_banned` to surface a hotkey-level
    ban (distinct from a per-agent ``banned`` status).
    """
    stmt = (
        select(Agent)
        .where(Agent.miner_hotkey == miner_hotkey, is_submission())
        .order_by(Agent.created_at.desc())
        .limit(1)
    )
    result = await session.execute(stmt)
    return result.scalar_one_or_none()


async def get_agent_by_id(
    session: AsyncSession,
    *,
    agent_id: UUID,
    for_update: bool = False,
    include_anticopy: bool = False,
) -> Agent | None:
    """Return the ``agents`` row for the given id, or ``None``.

    ``for_update=True`` takes a row lock (``SELECT ... FOR UPDATE``) so a
    read-then-conditional-write transition (screener promotion, score finalize)
    serializes against a concurrent writer instead of last-writer-wins. The lock
    is a no-op on the SQLite unit-test fallback and a real row lock on Postgres.

    ``include_anticopy=True`` also loads the deferred anti-copy sketch columns
    (fingerprints + code embedding); only the scoring-gate path reads them.
    """
    return await session.get(
        Agent,
        agent_id,
        with_for_update=True if for_update else None,
        options=[undefer_group("anticopy")] if include_anticopy else None,
    )


async def list_agents_by_status(
    session: AsyncSession,
    *,
    statuses: Sequence[AgentStatus],
    limit: int,
) -> list[Agent]:
    """Return agents whose status is in ``statuses``, oldest first.

    Backs the validator work queue. The default caller passes
    ``[AgentStatus.EVALUATING]``, which is served by the partial index
    ``agents_status_evaluating_idx`` (``WHERE status = 'evaluating'``).
    Ordering by ``created_at`` ascending drains the queue in arrival order.
    """
    stmt = (
        select(Agent)
        .where(Agent.status.in_(statuses))
        .order_by(Agent.created_at.asc())
        .limit(limit)
    )
    result = await session.execute(stmt)
    return list(result.scalars().all())


@dataclass(frozen=True)
class PublicActivityRow:
    """One public activity entry plus its safe aggregate score progress."""

    agent: Agent
    score_count: int
    provisional_composite: float | None
    first_composite: float | None
    highest_composite: float | None
    last_scored_at: datetime | None
    screening_attempt: ScreeningAttempt | None
    score_composite: float | None = None
    miner_coldkey: str | None = None
    public_status: str | None = None
    """Payment-time owner identity, ``None`` for rows that predate payments.

    Carried so the public queue-rank preview can group contenders by the same
    owner the validator ticket allocator partitions on
    (:func:`ditto.db.queries.scores.emission_owner_key`) instead of by hotkey.
    Moderation-only, never exposed on the wire."""


@dataclass(frozen=True)
class PublicActivityPage:
    """SQL-bounded activity rows plus independently aggregated totals."""

    rows: list[PublicActivityRow]
    total: int
    status_counts: dict[str, int]
    downloadable_count: int
    waiting_agent_ids: list[UUID]
    admission_rollout: BenchmarkRollout | None


# Status filters whose result changes when a finalized previous-era row reads
# ``era_changed`` rather than its stored ``scored``/``live``.
_PREVIOUS_ERA_SCORED_FILTER_STATUSES = frozenset({"era_changed", "scored", "live"})


async def _relabel_previous_era_scored(
    session: AsyncSession,
    *,
    rows: list[PublicActivityRow],
    rollout: BenchmarkRollout | None,
    bench_version: int,
) -> list[PublicActivityRow]:
    """Relabel the page's finalized previous-era rows ``era_changed``.

    One query, keyed by the page's own ``scored``/``live`` rows that hold no
    active-version score, through the same predicate as the stranded listing.
    A page with no such row, or an era with no previous version, costs nothing.
    """
    candidates = [
        row.agent.agent_id
        for row in rows
        if row.public_status in ("scored", "live") and row.score_count == 0
    ]
    stranded = await previous_era_scored_agent_ids(
        session, agent_ids=candidates, bench_version=bench_version, rollout=rollout
    )
    if not stranded:
        return rows
    return [
        replace(row, public_status="era_changed")
        if row.agent.agent_id in stranded
        else row
        for row in rows
    ]


async def query_public_activity_page(
    session: AsyncSession,
    *,
    bench_version: int,
    page: int,
    limit: int,
    requested_statuses: set[str],
    downloadable_only: bool,
    downloadable_agent_ids: set[UUID],
    query: str | None,
    reserved_name_stems: set[str] | None = None,
    query_miner_hotkeys: set[str] | None = None,
    miner_hotkey: str | None = None,
    ath_only: bool,
    active_validation_agent_ids: set[UUID],
    active_assignment_agent_ids: set[UUID],
    score_continuation_floor: float | None,
    operations_terminal_history_limit: int | None = None,
) -> PublicActivityPage:
    """Filter, aggregate, and paginate the public activity projection in SQL.

    Only the selected page (or operations board population) hydrates ``Agent``
    entities. Status totals and fleet-wide queue membership are narrow scalar
    queries over the same derived status expression, so adding a filter cannot
    quietly restore the previous all-submission ORM materialization.
    """
    rollout = await admission_rollout_for_active_version(
        session, bench_version=bench_version
    )
    score_counts = (
        select(
            Score.agent_id.label("agent_id"),
            func.count(Score.validator_hotkey).label("score_count"),
            func.avg(Score.composite).label("provisional_composite"),
            func.max(Score.composite).label("highest_composite"),
            func.max(Score.updated_at).label("last_scored_at"),
        )
        .where(Score.bench_version == bench_version)
        .group_by(Score.agent_id)
        .cte("public_activity_scores")
    )
    score_count = func.coalesce(score_counts.c.score_count, 0)
    has_active_attempt = (
        select(ScreeningAttempt.agent_id)
        .where(
            ScreeningAttempt.agent_id == Agent.agent_id,
            ScreeningAttempt.status == "running",
        )
        .correlate(Agent)
        .exists()
    )
    retired = (
        select(SubmissionRetirement.agent_id)
        .where(SubmissionRetirement.agent_id == Agent.agent_id)
        .correlate(Agent)
        .exists()
    )
    # An in-force withdrawal that names the agent's own terminal failure. The
    # submission cannot finish scoring on this version, which is a more
    # specific answer than the neutral ``not_queued`` the withdrawal would
    # otherwise project as.
    terminal_failure = (
        select(ValidatorQueueWithdrawal.agent_id)
        .where(
            ValidatorQueueWithdrawal.agent_id == Agent.agent_id,
            ValidatorQueueWithdrawal.bench_version == bench_version,
            ValidatorQueueWithdrawal.terminal_failure_code.is_not(None),
            ValidatorQueueWithdrawal.reinstated_at.is_(None),
        )
        .correlate(Agent)
        .exists()
    )
    queue_open = validator_queue_admission_predicate(bench_version=bench_version)
    era_admitted: ColumnElement[bool] = (
        benchmark_admission_predicate(rollout=rollout, bench_version=bench_version)
        if rollout is not None
        else true()
    )
    admitted = queue_open & era_admitted
    # A finalized previous-era row the active era never admits (the stranded
    # listing's population) reads ``era_changed`` (SN-485). Activity polls every
    # eight seconds, so the projection does not test every scored row for it:
    # the returned page is relabelled after pagination with one bounded lookup
    # (below). Only a status filter that can include or exclude such a row
    # needs the SQL form, so that the filtered page and its total are exact.
    previous_era_scored: ColumnElement[bool] = false()
    era_filtered = bool(requested_statuses & _PREVIOUS_ERA_SCORED_FILTER_STATUSES)
    if era_filtered and rollout is not None and rollout.from_version < bench_version:
        stranded = aliased(Agent)
        previous_era_scored = (score_count == 0) & Agent.agent_id.in_(
            select(stranded.agent_id).where(
                previous_era_scored_predicate(
                    rollout=rollout, bench_version=bench_version, agent=stranded
                )
            )
        )
    active_validation = (
        Agent.agent_id.in_(active_validation_agent_ids)
        if active_validation_agent_ids
        else false()
    )
    live_assignment = (
        Agent.agent_id.in_(active_assignment_agent_ids)
        if active_assignment_agent_ids
        else false()
    )
    # A stale policy version only puts an active evaluation back in the
    # screening queue if it is admitted to the active benchmark era. Terminal
    # rejections stay terminal until an operator requests an exact rescreen;
    # a policy bump must never silently consume another review or re-open the
    # submission on the public board.
    needs_rescreen = (
        (Agent.status == AgentStatus.EVALUATING)
        & (Agent.screening_policy_version < lease_screening_policy_floor())
        & admitted
    )
    failed_retry_authorized = failed_screening_retry_authorized()
    below_floor = (
        (Agent.status == AgentStatus.EVALUATING)
        & ~live_assignment
        & (score_count == _PUBLIC_SCORE_QUORUM - 1)
        & score_counts.c.highest_composite.is_not(None)
        & (
            score_counts.c.highest_composite < score_continuation_floor
            if score_continuation_floor is not None
            else false()
        )
    )
    waiting_state = Agent.status.in_(
        (AgentStatus.SCREENING_PASSED, AgentStatus.EVALUATING)
    )
    public_status = case(
        (
            has_active_attempt | (Agent.status == AgentStatus.SCREENING),
            literal(AgentStatus.SCREENING.value),
        ),
        (
            (Agent.status == AgentStatus.UPLOADED)
            | ((Agent.status == AgentStatus.SCREENING_FAILED) & failed_retry_authorized)
            | needs_rescreen,
            literal("waiting_screening"),
        ),
        (
            Agent.status == AgentStatus.SCREENING_FAILED,
            literal("screening_failed"),
        ),
        (waiting_state & retired, literal("retired")),
        (waiting_state & terminal_failure, literal("scoring_failed")),
        # An operator withdrawal is named first, as before: it is the reason
        # an otherwise admitted row is out of the queue. Every other refusal
        # is the era boundary, and that reads ``era_changed`` (SN-485).
        (
            waiting_state & ~queue_open & ~active_validation & ~live_assignment,
            literal("not_queued"),
        ),
        (
            waiting_state & ~era_admitted & ~active_validation & ~live_assignment,
            literal("era_changed"),
        ),
        (waiting_state & below_floor, literal("below_score_floor")),
        (waiting_state & active_validation, literal("evaluating")),
        (waiting_state, literal("waiting_validator")),
        (previous_era_scored, literal("era_changed")),
        (
            Agent.status.in_((AgentStatus.ATH_PENDING_REVIEW, AgentStatus.QUARANTINED)),
            literal("under_review"),
        ),
        (Agent.status == AgentStatus.BANNED, literal("rejected")),
        else_=cast(Agent.status, Text),
    ).label("public_status")
    projected = (
        select(
            Agent.agent_id.label("agent_id"),
            Agent.created_at.label("created_at"),
            public_status,
            score_count.label("score_count"),
            score_counts.c.provisional_composite,
            score_counts.c.highest_composite,
            score_counts.c.last_scored_at,
        )
        .outerjoin(score_counts, score_counts.c.agent_id == Agent.agent_id)
        .where(is_submission())
        .cte("public_activity_projected")
    )

    base_filters = []
    if miner_hotkey:
        base_filters.append(Agent.miner_hotkey == miner_hotkey)
    if ath_only:
        base_filters.append(Agent.status == AgentStatus.ATH_PENDING_REVIEW)
    normalized_query = query.strip().casefold() if query else ""
    if normalized_query:
        from ditto.api_server.name_claim import STRICKEN_PUBLIC_NAME

        stems = reserved_name_stems or set()
        query_hits_stricken = normalized_query in STRICKEN_PUBLIC_NAME.casefold()
        haystack = func.lower(
            func.concat_ws(
                " ",
                Agent.name,
                cast(Agent.agent_id, Text),
                Agent.miner_hotkey,
                projected.c.public_status,
            )
        ).contains(normalized_query)
        # A miner UID is chain state, not a column here, so the caller resolves
        # the typed UID against the registration snapshot and passes the
        # hotkeys holding it. Searching "42" therefore finds that miner's
        # submissions without this query having to read the chain.
        if query_miner_hotkeys:
            haystack = haystack | Agent.miner_hotkey.in_(query_miner_hotkeys)
        if query_hits_stricken and stems:
            stem_match = or_(*[func.lower(Agent.name).contains(stem) for stem in stems])
            base_filters.append(haystack | stem_match)
        else:
            base_filters.append(haystack)

    base = (
        select(projected)
        .join(Agent, Agent.agent_id == projected.c.agent_id)
        .where(*base_filters)
        .subquery("public_activity_base")
    )
    status_rows = (
        await session.execute(
            select(base.c.public_status, func.count())
            .group_by(base.c.public_status)
            .order_by(base.c.public_status)
        )
    ).all()
    # Unfiltered, a finalized previous-era row still counts under its stored
    # ``scored``/``live``: only the returned page is relabelled ``era_changed``.
    status_counts = {str(status): int(count) for status, count in status_rows}

    filtered_statement = select(base)
    if requested_statuses:
        filtered_statement = filtered_statement.where(
            base.c.public_status.in_(requested_statuses)
        )
    if downloadable_only:
        filtered_statement = filtered_statement.where(
            base.c.agent_id.in_(downloadable_agent_ids)
            if downloadable_agent_ids
            else false()
        )
    filtered = filtered_statement.subquery("public_activity_filtered")
    total, downloadable_count = (
        await session.execute(
            select(
                select(func.count()).select_from(filtered).scalar_subquery(),
                select(func.count())
                .select_from(base)
                .where(
                    base.c.agent_id.in_(downloadable_agent_ids)
                    if downloadable_agent_ids
                    else false()
                )
                .scalar_subquery(),
            )
        )
    ).one()

    if operations_terminal_history_limit is None:
        selected_ids = (
            select(*filtered.c, literal(0).label("board_group"))
            .order_by(filtered.c.created_at.desc(), filtered.c.agent_id.desc())
            .offset((page - 1) * limit)
            .limit(limit)
            .subquery("public_activity_selected")
        )
    else:
        board_statuses = (
            "waiting_screening",
            "screening_failed",
            "screening",
            "waiting_validator",
            "below_score_floor",
            "evaluating",
            "under_review",
        )
        actionable = select(*filtered.c, literal(0).label("board_group")).where(
            or_(
                filtered.c.public_status.in_(board_statuses),
                filtered.c.agent_id.in_(active_validation_agent_ids)
                if active_validation_agent_ids
                else false(),
            )
        )
        terminal = (
            select(*filtered.c, literal(1).label("board_group"))
            .where(
                filtered.c.public_status.in_(("scored", "live")),
                ~filtered.c.agent_id.in_(active_validation_agent_ids)
                if active_validation_agent_ids
                else true(),
            )
            .order_by(filtered.c.created_at.desc(), filtered.c.agent_id.desc())
            .limit(operations_terminal_history_limit)
        )
        selected_ids = actionable.union_all(terminal).subquery(
            "public_activity_selected"
        )

    first_composite = (
        select(Score.composite)
        .where(
            Score.agent_id == Agent.agent_id,
            Score.bench_version == bench_version,
        )
        .order_by(Score.created_at.asc(), Score.validator_hotkey.asc())
        .limit(1)
        .correlate(Agent)
        .scalar_subquery()
    )
    detail_rows = (
        await session.execute(
            select(
                Agent,
                selected_ids.c.score_count,
                selected_ids.c.provisional_composite,
                first_composite,
                selected_ids.c.highest_composite,
                selected_ids.c.last_scored_at,
                ScreeningAttempt,
                EvaluationPayment.miner_coldkey,
                selected_ids.c.public_status,
                selected_ids.c.board_group,
            )
            .join(selected_ids, selected_ids.c.agent_id == Agent.agent_id)
            .outerjoin(
                ScreeningAttempt,
                (ScreeningAttempt.agent_id == Agent.agent_id)
                & (ScreeningAttempt.status == "running"),
            )
            .outerjoin(EvaluationPayment, EvaluationPayment.agent_id == Agent.agent_id)
            .order_by(
                selected_ids.c.board_group,
                Agent.created_at.desc(),
                Agent.agent_id.desc(),
            )
        )
    ).all()
    rows = [
        PublicActivityRow(
            agent=agent,
            score_count=int(row_score_count),
            provisional_composite=(
                float(provisional_composite)
                if provisional_composite is not None
                else None
            ),
            first_composite=(
                float(first_composite_value)
                if first_composite_value is not None
                else None
            ),
            highest_composite=(
                float(highest_composite) if highest_composite is not None else None
            ),
            last_scored_at=last_scored_at,
            screening_attempt=screening_attempt,
            miner_coldkey=miner_coldkey,
            public_status=str(row_public_status),
        )
        for (
            agent,
            row_score_count,
            provisional_composite,
            first_composite_value,
            highest_composite,
            last_scored_at,
            screening_attempt,
            miner_coldkey,
            row_public_status,
            _board_group,
        ) in detail_rows
    ]
    if not era_filtered:
        rows = await _relabel_previous_era_scored(
            session, rows=rows, rollout=rollout, bench_version=bench_version
        )
    waiting_agent_ids = list(
        await session.scalars(
            select(projected.c.agent_id)
            .where(
                projected.c.public_status.in_(
                    ("waiting_validator", "below_score_floor")
                )
            )
            .order_by(projected.c.created_at.desc(), projected.c.agent_id.desc())
        )
    )
    return PublicActivityPage(
        rows=rows,
        total=int(total),
        status_counts=status_counts,
        downloadable_count=int(downloadable_count),
        waiting_agent_ids=waiting_agent_ids,
        admission_rollout=rollout,
    )


async def get_public_activity_by_id(
    session: AsyncSession,
    *,
    agent_id: UUID,
    bench_version: int,
) -> PublicActivityRow | None:
    """Return the compact public projection inputs for one exact submission.

    The paginated activity endpoint derives filters after loading the whole
    activity population because its public statuses depend on shared queue
    state. Agent deep links do not need that population: their hot path needs
    identity, current score progress, and an active screening attempt only.
    Keep the agent predicate inside the score aggregate so opening one card does
    not group every score row in the ledger.
    """
    score_counts = (
        select(
            Score.agent_id,
            func.count(Score.validator_hotkey).label("score_count"),
            func.avg(Score.composite).label("provisional_composite"),
            func.percentile_cont(0.5)
            .within_group(Score.composite)
            .label("score_composite"),
            func.max(Score.composite).label("highest_composite"),
            func.max(Score.updated_at).label("last_scored_at"),
        )
        .where(
            Score.agent_id == agent_id,
            Score.bench_version == bench_version,
        )
        .group_by(Score.agent_id)
        .subquery()
    )
    first_composite = (
        select(Score.composite)
        .where(
            Score.agent_id == agent_id,
            Score.bench_version == bench_version,
        )
        .order_by(Score.created_at.asc(), Score.validator_hotkey.asc())
        .limit(1)
        .scalar_subquery()
    )
    result = await session.execute(
        select(
            Agent,
            func.coalesce(score_counts.c.score_count, 0),
            score_counts.c.provisional_composite,
            score_counts.c.score_composite,
            first_composite,
            score_counts.c.highest_composite,
            score_counts.c.last_scored_at,
            ScreeningAttempt,
        )
        .outerjoin(score_counts, score_counts.c.agent_id == Agent.agent_id)
        .outerjoin(
            ScreeningAttempt,
            (ScreeningAttempt.agent_id == Agent.agent_id)
            & (ScreeningAttempt.status == "running"),
        )
        .where(Agent.agent_id == agent_id, is_submission())
    )
    values = result.first()
    if values is None:
        return None
    (
        agent,
        score_count,
        provisional_composite,
        score_composite,
        first_composite_value,
        highest_composite,
        last_scored_at,
        screening_attempt,
    ) = values
    return PublicActivityRow(
        agent=agent,
        score_count=int(score_count),
        provisional_composite=(
            float(provisional_composite) if provisional_composite is not None else None
        ),
        first_composite=(
            float(first_composite_value) if first_composite_value is not None else None
        ),
        highest_composite=(
            float(highest_composite) if highest_composite is not None else None
        ),
        last_scored_at=last_scored_at,
        screening_attempt=screening_attempt,
        score_composite=(
            float(score_composite) if score_composite is not None else None
        ),
    )


async def list_public_activity(
    session: AsyncSession,
    *,
    bench_version: int,
    limit: int | None = None,
    offset: int = 0,
) -> tuple[list[PublicActivityRow], int]:
    """Return recent submissions and active-benchmark score progress.

    ``limit=None`` lets callers that must filter on the derived public status
    inspect the complete dataset before applying their own pagination.

    Scores from different benchmark eras are not comparable. Keep the public
    count, provisional composite, continuation-floor projection, and queue
    rank pinned to the same active version used by validator tickets.
    """
    total = int(
        await session.scalar(select(func.count(Agent.agent_id)).where(is_submission()))
        or 0
    )
    score_counts = (
        select(
            Score.agent_id,
            func.count(Score.validator_hotkey).label("score_count"),
            func.avg(Score.composite).label("provisional_composite"),
            func.max(Score.composite).label("highest_composite"),
            func.max(Score.updated_at).label("last_scored_at"),
        )
        .where(Score.bench_version == bench_version)
        .group_by(Score.agent_id)
        .subquery()
    )
    first_composite = (
        select(Score.composite)
        .where(
            Score.agent_id == Agent.agent_id,
            Score.bench_version == bench_version,
        )
        .order_by(Score.created_at.asc(), Score.validator_hotkey.asc())
        .limit(1)
        .correlate(Agent)
        .scalar_subquery()
    )
    stmt = (
        select(
            Agent,
            func.coalesce(score_counts.c.score_count, 0),
            score_counts.c.provisional_composite,
            first_composite,
            score_counts.c.highest_composite,
            score_counts.c.last_scored_at,
            ScreeningAttempt,
            EvaluationPayment.miner_coldkey,
        )
        .outerjoin(score_counts, score_counts.c.agent_id == Agent.agent_id)
        .outerjoin(
            ScreeningAttempt,
            (ScreeningAttempt.agent_id == Agent.agent_id)
            & (ScreeningAttempt.status == "running"),
        )
        # ``evaluation_payments`` is UNIQUE on ``agent_id``, so this cannot fan
        # a submission out into several activity rows.
        .outerjoin(
            EvaluationPayment,
            EvaluationPayment.agent_id == Agent.agent_id,
        )
        .where(is_submission())
        .order_by(Agent.created_at.desc(), Agent.agent_id.desc())
    )
    if offset:
        stmt = stmt.offset(offset)
    if limit is not None:
        stmt = stmt.limit(limit)
    result = await session.execute(stmt)
    return (
        [
            PublicActivityRow(
                agent=agent,
                score_count=int(score_count),
                provisional_composite=(
                    float(provisional_composite)
                    if provisional_composite is not None
                    else None
                ),
                first_composite=(
                    float(first_composite_value)
                    if first_composite_value is not None
                    else None
                ),
                highest_composite=(
                    float(highest_composite) if highest_composite is not None else None
                ),
                last_scored_at=last_scored_at,
                screening_attempt=screening_attempt,
                miner_coldkey=miner_coldkey,
            )
            for (
                agent,
                score_count,
                provisional_composite,
                first_composite_value,
                highest_composite,
                last_scored_at,
                screening_attempt,
                miner_coldkey,
            ) in result.all()
        ],
        total,
    )
