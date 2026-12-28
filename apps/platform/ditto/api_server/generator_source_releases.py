"""Publish every paid or pinned generator's exact source after its embargo.

All of this holds while the source release policy is public. Under
``disclosure = never`` no row is ever marked released and the public route
serves no miner archive, not even one released before. The rows and their
clocks are still kept (they record payments and pins), but no public read shows
a clock. A row already released keeps ``released_at``: that source really was
public, which is what copy checks need to know.

The rule under a public policy: **a generator whose source was paid or pinned
goes public after the embargo; one that was neither stays private.** Generator
pay itself does not change.

*Pinned* means it held a column in a bench v16+ dueling season.
``dueling-bench.md`` section 2 ("Delayed reproducibility"): a v16 slice is
reproducible once the season is revealed and every generator that held one of
its columns has its exact pinned archive published. Under ``disclosure =
never`` that last input is missing: seasons still run, and the public can check
the commitment, seeds and signed digests but cannot regenerate a miner column.

*Paid* means a ledger epoch paid it generator weight: the epoch's pin served
a generator track share, the generator competition was in ``enforce`` mode,
and the generator ledger's entry for its owner was this submission, qualified
and not copy-held (:func:`first_paid_generators`). The ledger pays each owner
its most recently scored round column, so a generator can be paid without
ever holding a dueling column -- a superseded version is the usual case --
and its source would otherwise never become auditable
(``generator-competition.md``, "Privacy").

For one submission:

* ``pinned_release_at = max(revealed_at of the first season that pinned it,
  closed_at of the first season that pinned it + embargo_hours)``
* ``paid_release_at = first_paid_at + embargo_hours``
* ``notice_release_at = created_at + embargo_hours``, where ``created_at`` is
  when the row (the public countdown) first existed, or when publishing last
  resumed after ``disclosure = never`` if that is later (no countdown shows
  while source is withheld)
* ``release_at = max(the earlier of the pinned and paid clocks that exist,
  notice_release_at)``.

The notice clock is one general rule: **no source goes public less than the
embargo after its countdown first became visible.** A generator paid long
before its row existed (the backfill when paid release shipped) gets a row at
T and releases at T + embargo, not at T. A pinned row is created when its first
season opens, before that season closes, so its notice clock never binds.

A generator that holds a column for a long time still becomes auditable once
the embargo runs out after its first season (or its first payment), even
while it remains pinned in later open seasons (whose own ``secret_s`` and
slice seeds stay private until those seasons reveal).
:func:`sync_generator_source_releases` recomputes every row on each season
tick and marks a row released the first tick at or after ``release_at`` while
the source release policy publishes; a released row never un-releases. A paid
generator that is now rejected or copy-held keeps its row and its
``first_paid_at`` but gets no paid clock while it stays so: publishing a
suspected copy would leak the source it copied. The public default generator
is already public and never gets a row; it is always downloadable for
reproducing substituted columns.

Also here: the reproduce pins a revealed slice needs (the
``challenge-scorer reproduce-slice -pins`` JSON shape).
"""

from __future__ import annotations

import bisect
import functools
import logging
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any, Literal
from uuid import UUID

from sqlalchemy import func, literal_column, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import defer

from ditto.api_server.ledger_pin import pin_generator_fraction
from ditto.db.models import (
    DuelingSeason,
    DuelingSeasonBattery,
    DuelingSlicePreparation,
    GeneratorCompetitionSettingsRevision,
    GeneratorOperatorAction,
    GeneratorPaymentReplayState,
    GeneratorRound,
    GeneratorSourceRelease,
    GeneratorSubmission,
    LedgerEpochSnapshot,
)
from ditto.db.queries.artifact_release_settings import (
    ArtifactReleasePolicyPeriod,
    artifact_release_policy,
    artifact_release_policy_periods,
)
from ditto_screening_protocol.dueling import DUELING_MIN_BENCH_VERSION, slice_seed

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

    from sqlalchemy.ext.asyncio import AsyncSession
    from sqlalchemy.sql.elements import ColumnClause

    from ditto.api_models.generator import GeneratorCompetitionSettings

logger = logging.getLogger(__name__)

PINNING_STATUSES = ("open", "closed", "revealed")
"""Season statuses whose frozen columns were served to agent runs."""

ReleaseReason = Literal["pinned", "paid", "pinned_and_paid"]
ReleaseBasis = Literal["pinned", "paid", "notice"]

_SCORED_COLUMN_IDS: ColumnClause[Any] = literal_column(
    "'$.columns[*] ? (exists(@.pack)).column_id'::jsonpath"
)
"""The column ids a round's score carries a pack for (never the cases)."""

MAX_LEDGER_WINDOW = timedelta(days=30)
"""The generator ledger's widest freshness window (``window_days`` le 30): a
round scored earlier than this before a pin can never be paid by it."""

SLICE_SCORE_DISPUTE_WINDOW = timedelta(days=7)
"""How long a revealed season keeps its slice bytes after the last of its
generators' sources is released, so an operator can still reproduce a
disputed score from Platform's own copy before relying on public sources."""
MAX_PRUNED_SLICES_PER_TICK = 500
"""Bounded work per season tick; a backlog drains over later ticks."""


def release_time(
    *,
    first_closed_at: datetime | None,
    first_revealed_at: datetime | None,
    embargo_hours: int,
) -> datetime | None:
    """The pinned clock: ``max(first reveal, first close + embargo)``, or None
    while either is unknown."""
    if first_closed_at is None or first_revealed_at is None:
        return None
    return max(first_revealed_at, first_closed_at + timedelta(hours=embargo_hours))


def paid_release_time(
    first_paid_at: datetime | None, *, embargo_hours: int
) -> datetime | None:
    """The paid clock: ``first_paid_at + embargo``, or None if never paid."""
    if first_paid_at is None:
        return None
    return first_paid_at + timedelta(hours=embargo_hours)


def earliest_release(*candidates: datetime | None) -> datetime | None:
    """The earliest known release time, or None when none is known."""
    known = [c for c in candidates if c is not None]
    return min(known) if known else None


def notice_release_time(created_at: datetime, *, embargo_hours: int) -> datetime:
    """The notice clock: ``created_at + embargo``, when the public countdown
    has run for a full embargo."""
    return created_at + timedelta(hours=embargo_hours)


def publishing_resumed_at(
    periods: Sequence[ArtifactReleasePolicyPeriod],
) -> datetime | None:
    """When the policy last left ``disclosure = never``; None if it never
    withheld source, or withholds it now."""
    for period in reversed(periods):
        if not period.policy.releases_publicly:
            return period.end
    return None


def effective_release(
    *,
    pinned_release_at: datetime | None,
    paid_release_at: datetime | None,
    notice_release_at: datetime | None,
) -> datetime | None:
    """``max(earliest of the pinned and paid clocks, notice clock)``; None
    while neither the pinned nor the paid clock is known."""
    earliest = earliest_release(pinned_release_at, paid_release_at)
    if earliest is None or notice_release_at is None:
        return earliest
    return max(earliest, notice_release_at)


def release_reason(*, pinned: bool, paid: bool) -> ReleaseReason | None:
    if pinned and paid:
        return "pinned_and_paid"
    if pinned:
        return "pinned"
    if paid:
        return "paid"
    return None


def clock_basis(
    *,
    release_at: datetime | None,
    pinned_release_at: datetime | None,
    paid_release_at: datetime | None,
    notice_release_at: datetime | None,
) -> ReleaseBasis | None:
    """Which clock set ``release_at`` (pinned, then paid, wins a tie)."""
    if release_at is None:
        return None
    for basis, clock in (
        ("pinned", pinned_release_at),
        ("paid", paid_release_at),
        ("notice", notice_release_at),
    ):
        if clock is not None and clock == release_at:
            return basis  # type: ignore[return-value]
    return None


def release_basis(row: GeneratorSourceRelease) -> ReleaseBasis | None:
    """Which clock set the row's ``release_at``."""
    return clock_basis(
        release_at=row.release_at,
        pinned_release_at=row.pinned_release_at,
        paid_release_at=row.paid_release_at,
        notice_release_at=row.notice_release_at,
    )


def paid_clock_held(sub: Any) -> bool:
    """A rejected or copy-held generator gets no paid clock: its source may be
    someone else's unreleased work."""
    return sub.status == "rejected" or sub.copy_held_at is not None


@dataclass(frozen=True)
class FirstPaid:
    """The first ledger epoch pin that paid one generator."""

    paid_at: datetime
    round_index: int


@dataclass(frozen=True)
class _Column:
    scored_at: datetime
    round_index: int


async def _paying_pins(
    session: AsyncSession, *, now: datetime, after: datetime | None = None
) -> tuple[list[datetime], datetime | None]:
    """When each ledger epoch pin in ``(after, now]`` served validators a
    generator track share, and the latest pin examined (paying or not).

    Only the share is read (a JSON path), never the frozen entries. A pin
    validators would fold without a generator slice (an absent, zero or
    malformed split) pays no generator.
    """
    shares = LedgerEpochSnapshot.context[("served", "track_shares_bps")]
    query = select(LedgerEpochSnapshot.pinned_at, shares).where(
        LedgerEpochSnapshot.pinned_at <= now
    )
    if after is not None:
        query = query.where(LedgerEpochSnapshot.pinned_at > after)
    paying: list[datetime] = []
    latest: datetime | None = None
    for pinned_at, split in await session.execute(
        query.order_by(LedgerEpochSnapshot.pinned_at)
    ):
        latest = pinned_at
        if pin_generator_fraction({"track_shares_bps": split}) > 0.0:
            paying.append(pinned_at)
    return paying, latest


async def _settings_history(
    session: AsyncSession,
) -> list[tuple[datetime, GeneratorCompetitionSettings]]:
    from ditto.api_server.generator_competition import settings_from_row

    return [
        (row.created_at, settings_from_row(row)[0])
        for row in await session.scalars(
            select(GeneratorCompetitionSettingsRevision).order_by(
                GeneratorCompetitionSettingsRevision.revision
            )
        )
    ]


_HISTORY_FINGERPRINT = text(
    """
    SELECT
      (SELECT count(*) FROM ledger_epoch_snapshots WHERE pinned_at <= :w),
      (SELECT count(*) || ':' || coalesce(md5(string_agg(
           round_index::text || '|' || extract(epoch FROM scored_at)::text,
           ',' ORDER BY round_index)), '')
         FROM generator_rounds WHERE status = 'scored' AND scored_at <= :w),
      (SELECT count(*) || ':' || coalesce(md5(string_agg(
           round_index::text || '|' || extract(epoch FROM closed_at)::text,
           ',' ORDER BY round_index)), '')
         FROM generator_rounds WHERE status = 'skipped' AND closed_at <= :w),
      (SELECT count(*) || ':' || coalesce(max(revision), 0)
         FROM generator_competition_settings_revisions WHERE created_at <= :w),
      (SELECT count(*) || ':' || coalesce(md5(string_agg(
           submission_id::text || '|' || owner_key || '|' || public_default::text
           || '|' || coalesce(extract(epoch FROM
                CASE WHEN qualified_at <= :w THEN qualified_at END)::text, '')
           || '|' || coalesce(extract(epoch FROM
                CASE WHEN copy_held_at <= :w THEN copy_held_at END)::text, ''),
           ',' ORDER BY submission_id)), '')
         FROM generator_submissions
         WHERE qualified_at <= :w OR copy_held_at <= :w),
      (SELECT count(*) || ':' || coalesce(md5(string_agg(
           subject || '|' || action || '|' || extract(epoch FROM created_at)::text,
           ',' ORDER BY id)), '')
         FROM generator_operator_actions
         WHERE action IN ('hold_for_review', 'clear_copy_hold')
           AND created_at <= :w)
    """
)


async def _history_fingerprint(session: AsyncSession, through: datetime) -> str:
    """Every replay input that could change a pin at or before ``through``.

    Pins and settings revisions are appended at their own timestamps, so a
    count per kind notices a late or backdated one; rounds are digested with
    their timestamps, so a round re-dated in place is noticed too. A
    submission can pay at such a pin only if it qualified by then, and a
    superseded one only while its replacement was not copy-held then, so only
    qualifications and copy holds dated by then are digested: a hold placed
    later changes nothing. A status change (a rejection, a restore, a newer
    upload) only ever removes past payments, which the sync never un-records,
    so it needs no replay. One row of aggregates; nothing is detoasted.
    """
    row = (await session.execute(_HISTORY_FINGERPRINT, {"w": through})).one()
    return "/".join(str(value) for value in row)


async def first_paid_generators(
    session: AsyncSession, *, now: datetime
) -> dict[UUID, FirstPaid]:
    """When each miner generator was first paid generator weight: the full
    replay of every paying pin at or before ``now``.

    Platform does not freeze the generator ledger with a pin, so this replays
    it: for every ledger epoch pin that served a generator track share, in
    order, the generator ledger as :func:`~ditto.api_server.generator_rounds.
    build_round_ledger` would have served it at ``pinned_at`` under the
    settings revision then in force -- each owner's most recently scored
    round column within ``window_days`` (a skipped round's carry refreshes
    it), ``weight_eligible`` only in ``enforce`` mode for a qualified,
    non-copy-held generator. The first such pin that carried a submission's
    entry is when it was first paid.

    A generator rejected since is still found: it was paid then (the sync
    keeps the payment but runs no paid clock for it). A generator is paid as
    active until its hotkey's next upload supersedes it, and from then on only
    under the live ledger's bounded single-hop upgrade grace
    (:class:`_SupersededGrace`, #3747). Payment needs a served share and an
    ``enforce`` policy, so eligibility in ``shadow`` never counts.

    The season tick does not call this: :func:`new_first_payments` replays
    only the pins it has not processed yet.
    """
    pins, _ = await _paying_pins(session, now=now)
    return await _replay_first_paid(session, pins)


async def _replay_state(session: AsyncSession) -> GeneratorPaymentReplayState:
    """The replay watermark row, locked for this transaction (created empty
    on first use)."""
    await session.execute(
        pg_insert(GeneratorPaymentReplayState)
        .values(id=1)
        .on_conflict_do_nothing(index_elements=["id"])
    )
    state = await session.scalar(
        select(GeneratorPaymentReplayState)
        .where(GeneratorPaymentReplayState.id == 1)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    assert state is not None
    return state


async def new_first_payments(
    session: AsyncSession, *, now: datetime
) -> dict[UUID, FirstPaid]:
    """Payments from the pins the durable watermark has not processed yet.

    Each pin's ledger depends only on data dated at or before it, so the
    first payment of a submission is the earliest pin that paid it, and pins
    can be replayed in batches: the sync records each payment on the
    submission's release row (``first_paid_at``, never moved later) in the
    same transaction that advances ``processed_through``. A tick therefore
    reads only the pins after the watermark and the rounds that can pay them.

    The full replay (:func:`first_paid_generators`) runs only when there is no
    watermark yet (the one-time backfill) or when :func:`_history_fingerprint`
    shows that data at or before the watermark changed since it was recorded
    -- a late-committed pin or round, a backdated qualification, a cleared copy
    hold -- so the recorded payments always match the full replay's.
    """
    state = await _replay_state(session)
    started = time.perf_counter()
    reason: str | None = None
    if state.processed_through is None:
        reason = "initial"
    elif state.history_fingerprint != await _history_fingerprint(
        session, state.processed_through
    ):
        reason = "history_changed"
    after = None if reason is not None else state.processed_through
    _, latest = await _paying_pins(session, now=now, after=after)
    if latest is None and (reason is None or state.processed_through is None):
        # Nothing new (or no pin at all yet): no work and no write.
        return {}
    # Fingerprint before reading any replay input, the pins included: a row
    # committed after this is either read below (a pin up to ``latest``) or
    # differs from the stored fingerprint, so the next tick replays the whole
    # history instead of treating that row as already processed.
    through = latest if latest is not None else state.processed_through
    fingerprint = (
        None if through is None else await _history_fingerprint(session, through)
    )
    pins: list[datetime] = []
    if latest is not None:
        pins, _ = await _paying_pins(session, now=latest, after=after)
    paid = await _replay_first_paid(session, pins)
    if latest is not None:
        state.processed_through = latest
    if fingerprint is not None:
        state.history_fingerprint = fingerprint
    elapsed_ms = int((time.perf_counter() - started) * 1000)
    if reason is not None:
        state.full_replays += 1
        state.last_full_replay_at = now
        state.last_full_replay_reason = reason
        state.last_full_replay_pins = len(pins)
        state.last_full_replay_ms = elapsed_ms
        state.paying_pins = len(pins)
        logger.info(
            "generator payment replay: full (%s) over %d paying pin(s), %d ms",
            reason,
            len(pins),
            elapsed_ms,
        )
    else:
        state.paying_pins += len(pins)
    state.last_advanced_at = now
    state.last_advance_pins = len(pins)
    state.last_advance_ms = elapsed_ms
    state.updated_at = now
    return paid


async def _review_holds(
    session: AsyncSession,
) -> dict[UUID, list[tuple[datetime, datetime | None]]]:
    """Every review hold ever set, by submission, from the operator audit: when
    it was set and when it was cleared (None while it lasts). The submission
    keeps no trace of a cleared one, and it earned nothing meanwhile. Operators
    set these by hand, so they are few."""
    holds: dict[UUID, list[tuple[datetime, datetime | None]]] = {}
    for action, subject, at in await session.execute(
        select(
            GeneratorOperatorAction.action,
            GeneratorOperatorAction.subject,
            GeneratorOperatorAction.created_at,
        )
        .where(
            GeneratorOperatorAction.action.in_(("hold_for_review", "clear_copy_hold"))
        )
        .order_by(GeneratorOperatorAction.id)
    ):
        held = holds.setdefault(UUID(subject), [])
        if action == "hold_for_review":
            held.append((at, None))
        elif held and held[-1][1] is None:
            held[-1] = (held[-1][0], at)
    return holds


def _held_at(
    at: datetime,
    copy_held_at: datetime | None,
    holds: Sequence[tuple[datetime, datetime | None]],
) -> bool:
    """Whether a submission was held, and so unpaid, at ``at``."""
    return (copy_held_at is not None and copy_held_at <= at) or any(
        start <= at and (end is None or at < end) for start, end in holds
    )


@dataclass(frozen=True)
class _Upload:
    submission_id: UUID
    submitted_at: datetime
    status: str
    copy_held_at: datetime | None
    holds: tuple[tuple[datetime, datetime | None], ...] = ()


@dataclass
class _SupersededGrace:
    """The live ledger's superseded grace (#3747), evaluated as of one pin.

    :func:`~ditto.api_server.generator_rounds.build_round_ledger` pays a
    superseded generator ``S`` only through a direct single-hop upgrade: the
    hotkey's newest upload ``A`` is its immediate successor, active and not
    copy-held, ``S``'s ``status_reason`` names ``A``, the owner has no later
    scored round, and at most one completed round has finished after ``S``'s
    effective scored round and after ``A`` was uploaded
    (:func:`~ditto.api_server.generator_rounds._has_superseded_grace`).

    Platform keeps no status history, so the state at a pin is rebuilt from
    upload order. ``S`` became superseded when the hotkey's next upload
    arrived (:func:`~ditto.db.queries.generator.supersede_active`), so before
    that upload it was paid as an active generator, and from then on only
    under the grace. A replacement that is rejected now, or a superseded row
    with no later upload, has no knowable timeline: it gets no grace, the
    direction that never releases a source early. A row restored to active
    (its replacement rejected) re-qualifies from scratch, which its
    ``qualified_at`` already gates.
    """

    successor: dict[UUID, _Upload]
    """Each upload's next upload on the same hotkey, in upload order."""
    completed: list[tuple[int, datetime]]
    """(round index, completed at) of every scored or skipped round."""
    scored: list[tuple[int, datetime]]
    skips: list[tuple[datetime, int, int]]
    _first: dict[tuple[datetime, datetime], int | None]

    @classmethod
    async def load(
        cls,
        session: AsyncSession,
        *,
        subs: dict[UUID, Any],
        rounds: list[tuple[int, datetime]],
        skips: list[tuple[datetime, int, int]],
        holds: Mapping[UUID, Sequence[tuple[datetime, datetime | None]]],
        through: datetime,
    ) -> _SupersededGrace:
        hotkeys = {
            sub.miner_hotkey
            for sub in subs.values()
            if sub.status in ("superseded", "rejected")
        }
        successor: dict[UUID, _Upload] = {}
        if hotkeys:
            by_hotkey: dict[str, list[_Upload]] = {}
            uploaded = (
                await session.execute(
                    select(
                        GeneratorSubmission.miner_hotkey,
                        GeneratorSubmission.submission_id,
                        GeneratorSubmission.submitted_at,
                        GeneratorSubmission.status,
                        GeneratorSubmission.copy_held_at,
                    )
                    .where(
                        GeneratorSubmission.miner_hotkey.in_(hotkeys),
                        GeneratorSubmission.public_default.is_(False),
                    )
                    .order_by(
                        GeneratorSubmission.submitted_at,
                        GeneratorSubmission.submission_id,
                    )
                )
            ).all()
            for row in uploaded:
                by_hotkey.setdefault(row.miner_hotkey, []).append(
                    _Upload(
                        submission_id=row.submission_id,
                        submitted_at=row.submitted_at,
                        status=row.status,
                        copy_held_at=row.copy_held_at,
                        holds=tuple(holds.get(row.submission_id, ())),
                    )
                )
            for uploads in by_hotkey.values():
                for prior, nxt in zip(uploads, uploads[1:], strict=False):
                    successor[prior.submission_id] = nxt
        completed: list[tuple[int, datetime]] = []
        if hotkeys and rounds:
            low = min(index for index, _ in rounds)
            if skips:
                low = min(low, min(source for _, _, source in skips))
            completed_at = func.coalesce(
                GeneratorRound.scored_at, GeneratorRound.closed_at
            )
            completed = [
                (int(index), at)
                for index, at in await session.execute(
                    select(GeneratorRound.round_index, completed_at).where(
                        GeneratorRound.status.in_(("scored", "skipped")),
                        GeneratorRound.round_index >= low,
                        completed_at.is_not(None),
                        completed_at <= through,
                    )
                )
            ]
        return cls(
            successor=successor,
            completed=completed,
            scored=rounds,
            skips=skips,
            _first={},
        )

    def _window_first(self, at: datetime, since: datetime) -> int | None:
        """The ledger's ``first`` round at ``at``: the earliest scored round in
        the window or the earliest source a skip in the window carried."""
        key = (at, since)
        if key not in self._first:
            candidates = [
                index for index, scored_at in self.scored if since <= scored_at <= at
            ]
            candidates += [
                source
                for closed_at, _, source in self.skips
                if since <= closed_at <= at
            ]
            self._first[key] = min(candidates) if candidates else None
        return self._first[key]

    def paid_at(
        self,
        sub: Any,
        *,
        round_index: int,
        owner_rounds: Callable[[], list[int]],
        at: datetime,
        since: datetime,
    ) -> bool:
        """Whether the ledger at ``at`` paid ``sub``'s column (scored in
        ``round_index``), given only its superseded state then.
        ``owner_rounds`` lists the rounds of every scored column of the owner
        by ``at``, stale ones included: like the ledger, the owner's latest
        round counts every scored round from the window's ``first`` on."""
        from ditto.api_server.generator_rounds import (
            _DirectReplacement,
            _has_superseded_grace,
        )

        if sub.status == "active":
            return True
        replacement = self.successor.get(sub.submission_id)
        if replacement is None:
            # Rejected without a later upload was never superseded; a
            # superseded row without one has no knowable supersede time.
            return sub.status != "superseded"
        if replacement.submitted_at > at:
            return True  # Still the hotkey's newest upload at this pin.
        trailing = self.successor.get(replacement.submission_id)
        if (
            replacement.submitted_at <= sub.submitted_at
            or (trailing is not None and trailing.submitted_at <= at)
            or replacement.status == "rejected"
            or _held_at(at, replacement.copy_held_at, replacement.holds)
            or (
                sub.status_reason is not None
                and sub.status_reason != f"superseded by {replacement.submission_id}"
            )
        ):
            return False
        first = self._window_first(at, since)
        if first is None:
            return False
        carried: dict[int, int] = {}
        for closed_at, skip_index, source in self.skips:
            if closed_at <= at and skip_index >= first:
                carried[source] = max(carried.get(source, skip_index), skip_index)
        return _has_superseded_grace(
            submission_id=sub.submission_id,
            miner_hotkey=sub.miner_hotkey,
            owner_key=sub.owner_key,
            scored_round_index=round_index,
            direct={
                sub.miner_hotkey: _DirectReplacement(
                    superseded_id=sub.submission_id,
                    replacement_id=replacement.submission_id,
                    replacement_submitted_at=replacement.submitted_at,
                )
            },
            completed_rounds=[
                (index, done)
                for index, done in self.completed
                if index >= first and done <= at
            ],
            carried_round_index=carried,
            owner_latest_scored_round={
                sub.owner_key: max(
                    (index for index in owner_rounds() if index >= first),
                    default=round_index,
                )
            },
        )


async def _replay_first_paid(
    session: AsyncSession, pins: list[datetime]
) -> dict[UUID, FirstPaid]:
    from ditto.api_server.generator_rounds import skipped_round_source

    if not pins:
        return {}
    history = await _settings_history(session)
    if not any(s.mode == "enforce" for _, s in history):
        return {}
    revision_times = [created_at for created_at, _ in history]
    floor = pins[0] - MAX_LEDGER_WINDOW
    # A skip carries its source round's scores forward, so an older round a
    # recent skip refreshed is still payable: load those sources too.
    carries: dict[int, list[datetime]] = {}
    skips: list[tuple[datetime, int, int]] = []
    """(closed_at, skip round index, carried source) of every carrying skip."""
    for skip_index, generation, closed_at in await session.execute(
        select(
            GeneratorRound.round_index,
            GeneratorRound.generation,
            GeneratorRound.closed_at,
        ).where(
            GeneratorRound.status == "skipped",
            GeneratorRound.closed_at.is_not(None),
            GeneratorRound.closed_at >= floor,
            GeneratorRound.closed_at <= pins[-1],
        )
    ):
        source = skipped_round_source(generation)
        if source is not None:
            carries.setdefault(source, []).append(closed_at)
            skips.append((closed_at, int(skip_index), source))
    for stamps in carries.values():
        stamps.sort()
    in_scope = GeneratorRound.scored_at >= floor
    if carries:
        in_scope = in_scope | GeneratorRound.round_index.in_(list(carries))
    # Only the seated columns and the scored column ids: a round's score
    # carries every case verdict, which this never needs.
    rounds = (
        await session.execute(
            select(
                GeneratorRound.round_index,
                GeneratorRound.columns,
                func.jsonb_path_query_array(GeneratorRound.score, _SCORED_COLUMN_IDS),
                GeneratorRound.scored_at,
            ).where(
                GeneratorRound.status == "scored",
                GeneratorRound.scored_at.is_not(None),
                GeneratorRound.scored_at <= pins[-1],
                in_scope,
            )
        )
    ).all()
    # Only scored columns count, as in the live ledger (whose latest round per
    # generator comes from its case verdicts): an unscored newer column never
    # hides the owner's last scored one.
    columns: dict[UUID, list[_Column]] = {}
    for round_index, seated, scored_columns, scored_at in rounds:
        scored_ids = {c for c in scored_columns or () if isinstance(c, str)}
        for column in seated or ():
            if (
                column.get("public_default")
                or column.get("column_id") not in scored_ids
            ):
                continue
            columns.setdefault(UUID(str(column["submission_id"])), []).append(
                _Column(scored_at=scored_at, round_index=int(round_index))
            )
    if not columns:
        return {}
    for seq in columns.values():
        seq.sort(key=lambda c: (c.scored_at, c.round_index))
    column_times = {sid: [c.scored_at for c in seq] for sid, seq in columns.items()}
    subs = {
        row.submission_id: row
        for row in (
            await session.execute(
                select(
                    GeneratorSubmission.submission_id,
                    GeneratorSubmission.owner_key,
                    GeneratorSubmission.qualified_at,
                    GeneratorSubmission.copy_held_at,
                    GeneratorSubmission.miner_hotkey,
                    GeneratorSubmission.status,
                    GeneratorSubmission.status_reason,
                    GeneratorSubmission.submitted_at,
                ).where(
                    GeneratorSubmission.submission_id.in_(list(columns)),
                    GeneratorSubmission.public_default.is_(False),
                )
            )
        ).all()
    }
    review_holds = await _review_holds(session)
    by_owner: dict[str, list[UUID]] = {}
    for sid, sub in subs.items():
        by_owner.setdefault(sub.owner_key, []).append(sid)
    grace = await _SupersededGrace.load(
        session,
        subs=subs,
        rounds=[(int(r[0]), r[3]) for r in rounds],
        skips=skips,
        holds=review_holds,
        through=pins[-1],
    )

    def fresh_at(column: _Column, at: datetime) -> datetime:
        stamps = carries.get(column.round_index, ())
        i = bisect.bisect_right(stamps, at)
        return max(column.scored_at, stamps[i - 1]) if i else column.scored_at

    def owner_rounds(owner_ids: list[UUID], at: datetime) -> list[int]:
        """Every round an owner had a scored column in by ``at``."""
        return [
            column.round_index
            for sid in owner_ids
            for column in columns[sid][: bisect.bisect_right(column_times[sid], at)]
        ]

    paid: dict[UUID, FirstPaid] = {}
    for at in pins:
        i = bisect.bisect_right(revision_times, at)
        if not i:
            continue
        settings = history[i - 1][1]
        if settings.mode != "enforce":
            continue
        since = at - timedelta(days=settings.window_days)
        for owner_ids in by_owner.values():
            best: tuple[int, str, UUID, _Column] | None = None
            for sid in owner_ids:
                j = bisect.bisect_right(column_times[sid], at)
                if not j:
                    continue
                latest = columns[sid][j - 1]
                if fresh_at(latest, at) < since:
                    continue
                key = (latest.round_index, str(sid))
                if best is None or key > best[:2]:
                    best = (*key, sid, latest)
            if best is None:
                continue
            sid, column = best[2], best[3]
            if sid in paid:
                continue
            sub = subs[sid]
            if sub.qualified_at is None or sub.qualified_at > at:
                continue
            if _held_at(at, sub.copy_held_at, review_holds.get(sid, ())):
                continue
            if not grace.paid_at(
                sub,
                round_index=column.round_index,
                owner_rounds=functools.partial(owner_rounds, owner_ids, at),
                at=at,
                since=since,
            ):
                continue
            paid[sid] = FirstPaid(paid_at=at, round_index=column.round_index)
    return paid


async def sync_generator_source_releases(
    session: AsyncSession, *, now: datetime
) -> list[str]:
    """Upsert one row per paid or pinned miner generator; release due ones.

    Idempotent; the caller commits. A released row keeps ``released_at``
    whatever later changes (policy, new pins, a hold): publication is a fact.
    A recorded ``first_paid_at`` never moves later or disappears. A new row's
    ``created_at`` is ``now``: its notice clock starts on this tick.
    """
    policy = await artifact_release_policy(session)
    resumed_at = publishing_resumed_at(await artifact_release_policy_periods(session))
    seasons = list(
        await session.scalars(
            select(DuelingSeason)
            .options(defer(DuelingSeason.secret))
            .where(
                DuelingSeason.status.in_(PINNING_STATUSES),
                DuelingSeason.columns.is_not(None),
                DuelingSeason.bench_version >= DUELING_MIN_BENCH_VERSION,
            )
            .order_by(DuelingSeason.season_index, DuelingSeason.created_at)
        )
    )
    pinned: dict[UUID, list[DuelingSeason]] = {}
    for season in seasons:
        ids = {
            UUID(str(column["submission_id"]))
            for column in season.columns or ()
            if not column.get("public_default")
        }
        for submission_id in ids:
            pinned.setdefault(submission_id, []).append(season)
    paid = await new_first_payments(session, now=now)
    existing = {
        row.submission_id: row
        for row in await session.scalars(
            select(GeneratorSourceRelease).where(
                GeneratorSourceRelease.submission_id.in_(set(pinned) | set(paid))
                | GeneratorSourceRelease.first_paid_at.is_not(None)
            )
        )
    }
    candidates = set(pinned) | set(paid) | set(existing)
    if not candidates:
        return []
    subs = {
        row.submission_id: row
        for row in await session.scalars(
            select(GeneratorSubmission)
            .options(defer(GeneratorSubmission.source_bytes))
            .where(
                GeneratorSubmission.submission_id.in_(candidates),
                GeneratorSubmission.public_default.is_(False),
            )
        )
    }
    notes: list[str] = []
    for submission_id in sorted(candidates, key=str):
        sub = subs.get(submission_id)
        if sub is None:
            continue
        row = existing.get(submission_id)
        history = pinned.get(submission_id, [])
        # A payment is a fact: keep the earliest one ever recorded.
        first_paid = paid.get(submission_id)
        first_paid_at = row.first_paid_at if row is not None else None
        first_paid_round = row.first_paid_round_index if row is not None else None
        if first_paid is not None and (
            first_paid_at is None or first_paid.paid_at < first_paid_at
        ):
            first_paid_at = first_paid.paid_at
            first_paid_round = first_paid.round_index
        reason = release_reason(pinned=bool(history), paid=first_paid_at is not None)
        if reason is None:
            continue
        if row is None:
            # The public countdown starts now: the notice clock's anchor.
            row = GeneratorSourceRelease(submission_id=submission_id, created_at=now)
            session.add(row)
        row.miner_hotkey = sub.miner_hotkey
        row.owner_key = sub.owner_key
        row.tree_sha256 = sub.tree_sha256
        row.source_sha256 = sub.source_sha256
        row.release_reason = reason
        row.first_paid_at = first_paid_at
        row.first_paid_round_index = first_paid_round
        row.embargo_hours = policy.embargo_hours
        row.disclosure = policy.disclosure.value
        row.updated_at = now
        pinned_release_at: datetime | None = None
        if history:
            first, last = history[0], history[-1]
            row.bench_version = first.bench_version
            row.first_season_id = first.id
            row.last_season_id = last.id
            row.seasons = len(history)
            row.first_closed_at = first.closed_at
            row.last_revealed_at = last.revealed_at
            pinned_release_at = release_time(
                first_closed_at=first.closed_at,
                first_revealed_at=first.revealed_at,
                embargo_hours=policy.embargo_hours,
            )
            if row.scorer_version is None:
                row.scorer_version = await session.scalar(
                    select(DuelingSeasonBattery.scorer_version).where(
                        DuelingSeasonBattery.season_id == first.id,
                        DuelingSeasonBattery.submission_id == submission_id,
                    )
                )
        else:
            row.bench_version = None
            row.first_season_id = None
            row.last_season_id = None
            row.seasons = 0
            row.first_closed_at = None
            row.last_revealed_at = None
        paid_release_at = (
            None
            if paid_clock_held(sub)
            else paid_release_time(first_paid_at, embargo_hours=policy.embargo_hours)
        )
        if row.released_at is None:
            row.pinned_release_at = pinned_release_at
            row.paid_release_at = paid_release_at
            visible_from = row.created_at
            if resumed_at is not None:
                visible_from = max(visible_from, resumed_at)
            row.notice_release_at = notice_release_time(
                visible_from, embargo_hours=policy.embargo_hours
            )
            release_at = effective_release(
                pinned_release_at=pinned_release_at,
                paid_release_at=paid_release_at,
                notice_release_at=row.notice_release_at,
            )
            row.release_at = release_at
            if (
                release_at is not None
                and release_at <= now
                and policy.releases_publicly
            ):
                row.released_at = now
                notes.append(f"generator {submission_id}: source released ({reason})")
    await session.flush()
    for note in notes:
        logger.info("generator source releases: %s", note)
    return notes


async def prune_released_slice_bytes(
    session: AsyncSession,
    *,
    now: datetime,
    limit: int = MAX_PRUNED_SLICES_PER_TICK,
) -> list[str]:
    """Drop slice bytes once anyone can regenerate them; keep every digest.

    A revealed season's slices become reproducible from public inputs when
    every miner generator it pinned has its source released (the public
    default generator is always public). Bytes are kept for
    :data:`SLICE_SCORE_DISPUTE_WINDOW` after the later of the reveal and the
    last of those releases, then pruned: ``slice_bytes`` cleared,
    ``bytes_pruned_at`` set, ``slice_sha256`` kept. Bounded per tick; the
    caller commits.
    """
    if not (await artifact_release_policy(session)).releases_publicly:
        # Miner sources are not downloadable under a withholding policy, so
        # Platform's copy is the only way to check a slice: keep every byte.
        return []
    cutoff = now - SLICE_SCORE_DISPUTE_WINDOW
    seasons = list(
        await session.scalars(
            select(DuelingSeason)
            .options(defer(DuelingSeason.secret))
            .where(
                DuelingSeason.status == "revealed",
                DuelingSeason.revealed_at <= cutoff,
                DuelingSeason.id.in_(
                    select(DuelingSlicePreparation.season_id).where(
                        DuelingSlicePreparation.slice_bytes.is_not(None)
                    )
                ),
            )
            .order_by(DuelingSeason.season_index)
        )
    )
    notes: list[str] = []
    budget = limit
    for season in seasons:
        if budget <= 0:
            break
        miners = {
            UUID(str(column["submission_id"]))
            for column in season.columns or ()
            if not column.get("public_default")
        }
        if miners:
            released = {
                row.submission_id: row.released_at
                for row in await session.scalars(
                    select(GeneratorSourceRelease).where(
                        GeneratorSourceRelease.submission_id.in_(miners)
                    )
                )
            }
            stamps = [released.get(sid) for sid in miners]
            if any(stamp is None or stamp > cutoff for stamp in stamps):
                continue
        ids = list(
            await session.scalars(
                select(DuelingSlicePreparation.id)
                .where(
                    DuelingSlicePreparation.season_id == season.id,
                    DuelingSlicePreparation.slice_bytes.is_not(None),
                )
                .order_by(DuelingSlicePreparation.id)
                .limit(budget)
            )
        )
        if not ids:
            continue
        # Re-checked in the UPDATE: a concurrent prune never re-stamps a row.
        pruned = len(
            list(
                await session.scalars(
                    update(DuelingSlicePreparation)
                    .where(
                        DuelingSlicePreparation.id.in_(ids),
                        DuelingSlicePreparation.slice_bytes.is_not(None),
                    )
                    .values(slice_bytes=None, bytes_pruned_at=now)
                    .returning(DuelingSlicePreparation.id)
                )
            )
        )
        budget -= pruned
        if pruned:
            notes.append(
                f"season {season.season_index} v{season.bench_version}: pruned "
                f"{pruned} slice(s); digests kept"
            )
    for note in notes:
        logger.info("dueling slice retention: %s", note)
    return notes


def season_pins(season: DuelingSeason) -> list[dict[str, Any]]:
    """The season's frozen columns in the reproduce-slice pin shape (no
    substitution)."""
    return [
        {
            "column_id": column["column_id"],
            "submission_id": str(column["submission_id"]),
            "owner_key": str(column.get("owner_key") or ""),
            "miner_hotkey": column["miner_hotkey"],
            "tree_sha256": column["tree_sha256"],
            "grading_bench_version": int(column["grading_bench_version"]),
            "public_default": bool(column.get("public_default")),
            "substituted": False,
        }
        for column in sorted(season.columns or (), key=lambda c: c["column_id"])
    ]


def slice_pins(
    season: DuelingSeason, preparation: DuelingSlicePreparation
) -> dict[str, Any]:
    """``challenge-scorer reproduce-slice -pins`` JSON for one revealed slice.

    A column the pinned generator failed on carries the public default
    generator (the season fallback) on the same slice seed: ``substituted``,
    ``public_default`` and an empty ``owner_key``.
    """
    assert season.season_seed is not None
    fallback = (season.detail or {}).get("fallback") or {}
    substituted = {
        str(column.get("column_id"))
        for column in preparation.columns or ()
        if isinstance(column, dict) and column.get("substituted")
    }
    columns: list[dict[str, Any]] = []
    for pin in season_pins(season):
        pin["slice_seed"] = slice_seed(
            season.season_seed, int(preparation.run_seed), pin["column_id"]
        )
        if pin["column_id"] in substituted:
            pin.update(
                submission_id=str(fallback.get("submission_id", "")),
                owner_key="",
                miner_hotkey=str(fallback.get("miner_hotkey", "")),
                tree_sha256=str(fallback.get("tree_sha256", "")),
                grading_bench_version=int(
                    fallback.get("grading_bench_version")
                    or pin["grading_bench_version"]
                ),
                public_default=True,
                substituted=True,
            )
        columns.append(pin)
    return {"season_id": str(season.id), "columns": columns}
