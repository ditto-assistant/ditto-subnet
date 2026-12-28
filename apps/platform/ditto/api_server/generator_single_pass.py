"""The single-pass generator scorer: a generator's first and only panel run.

The PoPI council considers a generator once its ``round_score`` reaches
``generator_gate_discrimination_floor``. Only multi-epoch rounds wrote a first
``round_score``, and rounds are paused while
``popi_settings.single_pass_generator_gate`` is set. This lane writes it from
one bounded pass instead.

**Same measurement as a round column.** A pass asks for ``cases_per_seed``
cases on a fresh secret seed, runs them on the round panel
(:func:`~ditto.api_server.generator_rounds.select_round_panel`), and is scored
by the same ``challenge.ScoreRound`` with the same ``score_params()``. So its
score is what a round's column would have scored on that seed before frontier
credit, and the existing floor keeps its meaning. A replay of past rounds
showed the panel is what fixes the scale: with four of five agents scores drop
by about 0.03, with three by about 0.07. A pass therefore never scores on
a short panel. An agent that is dropped, or whose runs keep failing, is
replaced by the next ranked owner (:func:`refill_panel`), and a batch that
cannot fill its panel is void.

**Always five agents of other owners.** The scorer never counts an agent of the
generator's own owner, so a miner who holds a panel seat used to be scored by
four. Such a generator runs alone, and the next ranked owner takes that seat
(:func:`independent_panel`). A sixth seat in a shared batch would cost one more
run of every column in it; running alone costs none. No replacement seat ever
goes to an owner of a generator in the batch.

**A score is provisional until its checks are done** (:func:`next_step`,
advanced by :func:`settle_scores`; ``single_pass_final_at``). Only a final
score is ever applied. The checks also run on scores recorded before they
existed. In order:

1. *Seats.* A pass that fewer than a full panel of other owners measured is set
   aside and run again. It spends no attempt.
2. *Oracle.* A case fewer than ``min_solver_owners`` owners solved is unsolved:
   too hard, or broken. If the generator is below the floor and would reach it
   with those cases attested (:attr:`Pass.ceiling`), the frontier oracle
   answers them, as it does for a round
   (:mod:`ditto.api_server.generator_frontier`), and the score is recomputed.
   A case it fails stays unsolved. One it has not answered (over
   ``single_pass_oracle_max_cases``, or faulted) counts as unsolved in the
   score and as attested in the ceiling. Nothing is extrapolated from a sample:
   the generator passes once the score alone reaches the floor, fails once the
   ceiling is below it, and otherwise waits. So neither a cap nor an outage can
   fail it. Nor can an oracle nobody should trust. Answers count only from the
   current built-in oracle (``ditto.db.builtin_oracle``): those of any other,
   an uploaded agent or an earlier version, are set aside, and the case is
   asked again. And an oracle that solved none of
   ``SUSPICIOUS_ORACLE_CASES`` or more fails nothing until an operator rules on
   it (:func:`rule_oracle`). No operator audit follows, unlike a round: this
   score pays nothing, and the council reads the generator next.
3. *Close call.* If the floor is within ``single_pass_close_margin`` of the
   first pass's score or ceiling, a second one runs on a fresh seed, in the
   normal queue and batches, and the score is the mean of the two. There is
   never a third.
   See ``docs/popi-migration.md`` for how the margin and the mean were chosen.

**Batches.** A pass is a ``generator_prescreens`` batch of kind
``single_pass`` and uses that lane's leases, tickets, integrity checks and
wire protocol (:mod:`ditto.api_server.generator_prescreens`); the scorer and
validators need no release. What differs is here.

**Order and retries.** Paid generators go first, then the oldest upload
(:func:`waiting_generators`).
An infrastructure failure (a void batch, or a case too few agents answered)
records no score. It returns the generator to the queue after
``retry_backoff_seconds``, alone in its next batch so that it cannot void
others, up to ``single_pass_max_attempts``.

A generator that itself fails on its seed gets no score either. A batch opened
in ``enforce`` rejects it with the reason, as a round does: a retry there would
let a program crash on seeds it does not like. A batch opened in ``shadow``
rejects nobody, whatever the mode is by then. Its failures are listed on the
status and wait; ``enforce`` gives each one more pass, on a fresh seed
(:func:`requeue_failed`), and that one counts.

**Frozen and live policy.** A batch is judged by the settings revision it opened
under: panel, params, run limits, and whether it rejects. The live settings
decide only what happens next: whether anything is leased or opened (the kill
switch), who still has attempts left, which checks a score still needs, and
whether final scores may be written to ``round_score``.

**Modes.** ``single_pass_mode`` is ``off`` (shipped), ``shadow`` (scores are
recorded on ``single_pass_score`` only) or ``enforce`` (final ones are also
copied to ``round_score``, :func:`apply_scores`, including those shadow
recorded, so none is measured again). Every check runs in both. It is the
lane's only switch: the competition's ``mode`` is not read. Leave that on, since
``mode=off`` also stops dueling seasons, and bench v16+ agent runs need a
dueling slice.

**Beside dueling.** Slices have their own scorer workers and leases, so a batch
never holds one up beyond the scorer host's four shared build places
(``single_pass_columns``). On validators a panel run takes the slot already
reserved for rounds, one at a time per host, and canonical agent work keeps
the rest. An oracle run takes the same slot, and only when no panel run needs
it.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any, Literal
from uuid import UUID

from sqlalchemy import func, select, update
from sqlalchemy.orm import defer

from ditto.api_server.generator_competition import settings_at
from ditto.api_server.generator_frontier import (
    SUSPICIOUS_ORACLE_CASES,
    apply_frontier,
    frontier_audit_sample,
)
from ditto.api_server.generator_rounds import select_round_panel
from ditto.db.builtin_oracle import BUILTIN_ORACLE_AGENT_ID, oracle_name
from ditto.db.models import (
    GeneratorPrescreen,
    GeneratorPrescreenAttempt,
    GeneratorPrescreenResult,
    GeneratorSubmission,
    GeneratorSubmissionPayment,
)

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from ditto.api_models.generator import GeneratorCompetitionSettings
    from ditto.api_models.generator_round_validator import GeneratorRoundCaseResult

logger = logging.getLogger(__name__)

KIND_PRESCREEN = "prescreen"
KIND_SINGLE_PASS = "single_pass"

SINGLE_PASS_TTL = timedelta(hours=4)
"""A batch not scored this long after it opened is void. Past rounds took up
to 41 minutes to generate and a panel run up to 90 (its ticket's life), so
this leaves room for one failed run to be leased again."""

MAX_RUNS_PER_AGENT = 3
"""Unfinished runs of one panel agent before the next ranked owner takes its
seat."""
MAX_RUNS_PER_SEAT = 3
"""Panel runs a batch may lease, per seat: its spend ceiling."""
MIN_ANSWERED_SHARE = 0.5
"""A run that faulted more of its cases than this leaves did not report. Past
runs faulted 4% of their cases at most."""

MAX_FAMILIES = 64
_LABEL_CHARS = re.compile(r"[^a-z0-9_.:-]+")
UNLABELED = "unlabeled"


def single_pass_active(settings: GeneratorCompetitionSettings) -> bool:
    """Whether batches may be leased: the lane's switch and the validators'."""
    return settings.single_pass_mode != "off" and settings.validator_rounds_enabled


# --- queue ------------------------------------------------------------------


@dataclass(frozen=True)
class WaitingGenerator:
    row: GeneratorSubmission
    paid: bool
    exhausted: bool
    """``single_pass_max_attempts`` infrastructure failures: raising that
    setting returns it to the queue."""


async def waiting_generators(
    session: AsyncSession, settings: GeneratorCompetitionSettings
) -> list[WaitingGenerator]:
    """Every generator with no first score and no batch in flight, in the
    order it is scored: paid first, then the oldest upload."""
    paid = GeneratorSubmissionPayment.submission_id.is_not(None)
    rows = await session.execute(
        select(GeneratorSubmission, paid)
        .outerjoin(
            GeneratorSubmissionPayment,
            GeneratorSubmissionPayment.submission_id
            == GeneratorSubmission.submission_id,
        )
        .options(defer(GeneratorSubmission.source_bytes, raiseload=True))
        .where(
            GeneratorSubmission.status == "active",
            GeneratorSubmission.qualified_at.is_not(None),
            GeneratorSubmission.copy_held_at.is_(None),
            GeneratorSubmission.public_default.is_(False),
            GeneratorSubmission.round_score.is_(None),
            GeneratorSubmission.single_pass_score.is_(None),
            GeneratorSubmission.single_pass_index.is_(None),
        )
        .order_by(
            paid.desc(),
            GeneratorSubmission.submitted_at,
            GeneratorSubmission.submission_id,
        )
    )
    return [
        WaitingGenerator(
            row=row,
            paid=bool(is_paid),
            exhausted=row.single_pass_attempts >= settings.single_pass_max_attempts,
        )
        for row, is_paid in rows
    ]


def pick_batch(
    waiting: Sequence[WaitingGenerator],
    settings: GeneratorCompetitionSettings,
    *,
    now: datetime,
    panel_owners: Collection[str] = (),
) -> list[GeneratorSubmission]:
    """The next batch, one generator per owner. A generator an earlier batch
    failed to measure runs alone, and so does one whose owner holds a panel
    seat: it needs another panel."""

    def alone(row: GeneratorSubmission) -> bool:
        return row.single_pass_attempts > 0 or row.owner_key in panel_owners

    ready = [
        entry.row
        for entry in waiting
        if not entry.exhausted
        and (
            entry.row.single_pass_retry_at is None
            or entry.row.single_pass_retry_at <= now
        )
    ]
    if ready and alone(ready[0]):
        return ready[:1]
    picked: dict[str, GeneratorSubmission] = {}
    for row in ready:
        if len(picked) >= settings.single_pass_columns:
            break
        if not alone(row):
            picked.setdefault(row.owner_key, row)
    return list(picked.values())


async def release_unmeasured(
    session: AsyncSession,
    row: GeneratorPrescreen,
    *,
    settings: GeneratorCompetitionSettings,
    now: datetime,
    failed: Collection[UUID] = (),
) -> None:
    """Return a batch's generators that got no score to the queue, one attempt
    spent. ``failed`` ones failed by themselves and stay out of it."""
    for sub in await session.scalars(
        select(GeneratorSubmission)
        .options(defer(GeneratorSubmission.source_bytes, raiseload=True))
        .where(
            GeneratorSubmission.single_pass_index == row.prescreen_index,
            GeneratorSubmission.single_pass_score.is_(None),
            GeneratorSubmission.submission_id.not_in(failed),
        )
        .with_for_update()
    ):
        sub.single_pass_index = None
        sub.single_pass_attempts += 1
        sub.single_pass_retry_at = now + timedelta(
            seconds=settings.retry_backoff_seconds
        )


async def failed_generators(
    session: AsyncSession, *, for_update: bool = False
) -> list[GeneratorSubmission]:
    """Active generators whose own build or pack failed in a finished batch
    that did not reject them: a shadow batch, or one an operator overruled by
    reinstating the generator. A generator with no score still bound to a
    scored batch is exactly that; an unmeasured one was unbound."""
    stmt = (
        select(GeneratorSubmission)
        .join(
            GeneratorPrescreen,
            GeneratorPrescreen.prescreen_index == GeneratorSubmission.single_pass_index,
        )
        .options(defer(GeneratorSubmission.source_bytes, raiseload=True))
        .where(
            GeneratorSubmission.status == "active",
            GeneratorSubmission.copy_held_at.is_(None),
            GeneratorSubmission.round_score.is_(None),
            GeneratorSubmission.single_pass_score.is_(None),
            GeneratorPrescreen.status == "scored",
        )
        .order_by(GeneratorSubmission.submitted_at)
    )
    if for_update:
        stmt = stmt.with_for_update(of=GeneratorSubmission)
    return list(await session.scalars(stmt))


async def requeue_failed(
    session: AsyncSession, settings: GeneratorCompetitionSettings
) -> int:
    """In ``enforce``, give each :func:`failed_generators` entry a pass that
    counts (caller commits). It cannot loop: an enforced failure rejects."""
    if settings.single_pass_mode != "enforce":
        return 0
    rows = await failed_generators(session, for_update=True)
    for row in rows:
        row.single_pass_index = None
    return len(rows)


async def apply_scores(
    session: AsyncSession, settings: GeneratorCompetitionSettings, *, now: datetime
) -> int:
    """In ``enforce``, copy every final pass score that is not yet a
    generator's first score to ``round_score`` (caller commits). A provisional
    one, however old, waits for :func:`settle_scores`.

    ``round_scored_index`` stays null: no round scored it. A generator held as
    a copy, superseded or rejected since its pass is skipped; it is applied if
    that is undone."""
    if settings.single_pass_mode != "enforce":
        return 0
    rows = list(
        await session.scalars(
            select(GeneratorSubmission)
            .options(defer(GeneratorSubmission.source_bytes, raiseload=True))
            .where(
                GeneratorSubmission.status == "active",
                GeneratorSubmission.copy_held_at.is_(None),
                GeneratorSubmission.public_default.is_(False),
                GeneratorSubmission.round_score.is_(None),
                GeneratorSubmission.single_pass_score.is_not(None),
                GeneratorSubmission.single_pass_final_at.is_not(None),
            )
            .order_by(GeneratorSubmission.submitted_at)
            .with_for_update()
        )
    )
    for row in rows:
        row.round_score = row.single_pass_score
        row.updated_at = now
    return len(rows)


# --- panel ------------------------------------------------------------------


def seated(panel: Sequence[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    return [slot for slot in panel if not slot.get("dropped_reason")]


def full_panel_size(settings: GeneratorCompetitionSettings) -> int:
    """Seats a pass must fill: a round's ranked agents plus its references."""
    return settings.panel_size + len(settings.reference_agent_ids)


async def independent_panel(
    session: AsyncSession,
    settings: GeneratorCompetitionSettings,
    owners: Collection[str] = (),
) -> list[dict[str, Any]]:
    """The round panel with no seat for ``owners``: each goes to the next
    ranked runnable owner. Nobody takes over a champion's title with its seat:
    the bonus is for beating the actual champion."""
    ranked = (
        await select_round_panel(
            session,
            settings.model_copy(
                update={"panel_size": settings.panel_size + len(owners)}
            ),
        )
    ).panel
    seats = [
        slot
        for slot in ranked
        if not slot.get("reference") and slot["owner_key"] not in owners
    ]
    return [
        *seats[: settings.panel_size],
        *(slot for slot in ranked if slot.get("reference")),
    ]


async def panel_seats(
    session: AsyncSession, settings: GeneratorCompetitionSettings
) -> tuple[set[str], bool]:
    """The owners who hold a ranked panel seat now, and whether another ranked
    agent can run in place of one of them."""
    wider = await independent_panel(
        session, settings.model_copy(update={"panel_size": settings.panel_size + 1})
    )
    ranked = [slot["owner_key"] for slot in wider if not slot.get("reference")]
    return set(ranked[: settings.panel_size]), len(ranked) > settings.panel_size


async def failed_run_agents(
    session: AsyncSession, row: GeneratorPrescreen, *, now: datetime
) -> dict[str, str]:
    """Seated agents with no result after :data:`MAX_RUNS_PER_AGENT` runs, and
    why they lose their seat."""
    spent = dict(
        (
            await session.execute(
                select(GeneratorPrescreenAttempt.agent_id, func.count())
                .where(
                    GeneratorPrescreenAttempt.prescreen_index == row.prescreen_index,
                    (GeneratorPrescreenAttempt.status == "failed")
                    | (
                        (GeneratorPrescreenAttempt.status == "leased")
                        & (GeneratorPrescreenAttempt.ticket_deadline <= now)
                    ),
                    ~select(GeneratorPrescreenResult.agent_id)
                    .where(
                        GeneratorPrescreenResult.prescreen_index
                        == GeneratorPrescreenAttempt.prescreen_index,
                        GeneratorPrescreenResult.agent_id
                        == GeneratorPrescreenAttempt.agent_id,
                    )
                    .exists(),
                )
                .group_by(GeneratorPrescreenAttempt.agent_id)
            )
        )
        .tuples()
        .all()
    )
    return {
        str(UUID(slot["agent_id"])): f"{spent[UUID(slot['agent_id'])]} runs failed"
        for slot in seated(row.panel)
        if spent.get(UUID(slot["agent_id"]), 0) >= MAX_RUNS_PER_AGENT
    }


async def runs_left(
    session: AsyncSession,
    row: GeneratorPrescreen,
    settings: GeneratorCompetitionSettings,
) -> int:
    """Panel runs the batch may still lease."""
    leased = await session.scalar(
        select(func.count())
        .select_from(GeneratorPrescreenAttempt)
        .where(GeneratorPrescreenAttempt.prescreen_index == row.prescreen_index)
    )
    return MAX_RUNS_PER_SEAT * full_panel_size(settings) - int(leased or 0)


async def refill_panel(
    session: AsyncSession,
    row: GeneratorPrescreen,
    settings: GeneratorCompetitionSettings,
) -> list[str]:
    """Seat the next ranked runnable owners in the batch's empty seats and
    return their agent ids. The dataset is the same for every seat, so a late
    one measures the same cases. An owner of a generator in the batch is passed
    over, since their agent would not count for it."""
    missing = full_panel_size(settings) - len(seated(row.panel))
    if missing <= 0:
        return []
    known_agents = {slot["agent_id"] for slot in row.panel}
    known_owners = {
        entry["owner_key"] for entries in (row.panel, row.columns) for entry in entries
    }
    ranked = await independent_panel(
        session,
        settings.model_copy(
            update={
                "panel_size": settings.panel_size + len(row.panel),
                "reference_agent_ids": [],
            }
        ),
        known_owners,
    )
    added = [
        {**slot, "champion": False, "replacement": True}
        for slot in ranked
        if slot["agent_id"] not in known_agents
    ][:missing]
    if added:
        row.panel = [*row.panel, *added]
    return [slot["agent_id"] for slot in added]


# --- evidence ---------------------------------------------------------------


def _label(case: Mapping[str, Any]) -> str:
    """A case's family as its generator labels it (``question_type``), reduced
    to a safe alphabet: the text is a miner's and operators read it."""
    raw = str(case.get("question_type") or "").strip().lower()
    return _LABEL_CHARS.sub("-", raw)[:64].strip("-") or UNLABELED


def dataset_families(dataset: bytes) -> dict[str, dict[str, str]]:
    """Each column's family label per round case id, from the generated
    dataset: what the generator emitted, not what its source declares. The
    labels are evidence only, so a dataset they cannot be read from has none."""
    try:
        return {
            column["column_id"]: {
                f"{column['column_id']}/{case['id']}": _label(case)
                for case in column["pack"]["cases"]
            }
            for column in json.loads(dataset)["columns"]
        }
    except (KeyError, TypeError, ValueError):
        logger.exception("generator single pass: family labels unreadable")
        return {}


CASE_STATUSES = (
    "discriminating",
    "trivial",
    "unsolved",
    "duplicate",
    "insufficient_panel",
)


def live_families(
    labels: Mapping[str, str], verdicts: Sequence[Mapping[str, Any]]
) -> list[dict[str, Any]]:
    """The families in one column's pack, largest first, with how the panel
    judged them. Before scoring only ``cases`` is filled in."""
    judged = {case["case_id"]: case for case in verdicts}
    out: dict[str, dict[str, Any]] = {}
    for case_id, family in labels.items():
        entry = out.setdefault(
            family,
            {
                "family": family,
                "cases": 0,
                "credit": 0.0,
                **dict.fromkeys(CASE_STATUSES, 0),
            },
        )
        entry["cases"] += 1
        case = judged.get(case_id)
        if case is not None and case["status"] in CASE_STATUSES:
            entry[case["status"]] += 1
            entry["credit"] += float(case["credit"])
    return sorted(out.values(), key=lambda e: (-e["cases"], e["family"]))[:MAX_FAMILIES]


# --- checks -----------------------------------------------------------------


@dataclass(frozen=True)
class Pass:
    """One measured pass of a generator, with the oracle's answers so far."""

    batch: GeneratorPrescreen
    column_id: str
    seats: int
    """Panel agents of other owners that measured it."""
    seats_needed: int
    base_score: float
    """The panel's score, before any oracle answer."""
    score: float
    """With the attested cases credited; an unanswered case is unsolved."""
    ceiling: float
    """If every case the oracle has not answered were attested as well, and
    every one it failed too while it is ``unbelieved``."""
    attested: list[str]
    failed: list[str]
    unanswered: list[str]
    unbelieved: bool
    """The oracle solved none of many cases and no operator has accepted it."""


def independent_seats(batch: GeneratorPrescreen, owner_key: str) -> int:
    """Seated panel agents of owners other than ``owner_key``."""
    return sum(1 for slot in seated(batch.panel) if slot["owner_key"] != owner_key)


def measured_pass(
    batch: GeneratorPrescreen,
    submission_id: UUID,
    settings: GeneratorCompetitionSettings,
    *,
    frontier_weight: float,
) -> Pass:
    """``settings`` is the batch's own revision. ``frontier_weight`` is the live
    one: like every check, it is decided when the check runs. At zero no answer
    earns credit, and the ceiling still says what one could have changed."""
    column = next(
        c for c in batch.columns if UUID(str(c["submission_id"])) == submission_id
    )
    column_id = column["column_id"]
    pack = next(
        c["pack"] for c in (batch.score or {})["columns"] if c["column_id"] == column_id
    )
    check = current_check(batch, column_id)
    answers = check.get("answers") or {}
    unsolved = {
        case["case_id"]: case["fingerprint"]
        for case in pack["cases"]
        if case["status"] == "unsolved"
    }
    attested = [case_id for case_id in unsolved if answers.get(case_id) is True]
    unanswered = [case_id for case_id in unsolved if case_id not in answers]
    failed = [case_id for case_id in unsolved if answers.get(case_id) is False]
    unbelieved = (
        not attested
        and len(failed) >= SUSPICIOUS_ORACLE_CASES
        and "accepted" not in check
    )
    open_cases = [*unanswered, *(failed if unbelieved else ())]

    def credited(case_ids: list[str], weight: float) -> float:
        refs = [(case_id, unsolved[case_id]) for case_id in case_ids]
        params = {**settings.score_params(), "frontier_weight": weight}
        return float(apply_frontier(pack, refs, params)["score"]) if refs else base

    base = float(pack["score"])

    return Pass(
        batch=batch,
        column_id=column_id,
        seats=independent_seats(batch, column["owner_key"]),
        seats_needed=full_panel_size(settings),
        base_score=base,
        score=credited(attested, frontier_weight),
        ceiling=credited([*attested, *open_cases], frontier_weight or 1.0),
        attested=attested,
        failed=failed,
        unanswered=unanswered,
        unbelieved=unbelieved,
    )


Step = Literal["rerun", "oracle", "second_pass", "final"]


def next_step(passes: Sequence[Pass], *, floor: float, margin: float) -> Step:
    """What a generator's measured passes still need."""
    if any(p.seats < p.seats_needed for p in passes):
        return "rerun"
    score, ceiling = mean_score(passes)
    if score < floor <= ceiling:
        return "oracle"
    if len(passes) == 1 and margin > 0 and score - margin <= floor <= ceiling + margin:
        return "second_pass"
    return "final"


def mean_score(passes: Sequence[Pass]) -> tuple[float, float]:
    """The score and the ceiling of a generator's passes."""
    n = len(passes)
    return sum(p.score for p in passes) / n, sum(p.ceiling for p in passes) / n


@dataclass(frozen=True)
class OpenCheck:
    """A generator with a recorded score that has not been applied."""

    row: GeneratorSubmission
    passes: list[Pass]
    step: Step


async def open_checks(
    session: AsyncSession,
    settings: GeneratorCompetitionSettings,
    *,
    floor: float,
    final: bool = True,
    for_update: bool = False,
) -> list[OpenCheck]:
    """Every generator with a score not yet applied, oldest upload first, and
    what it still needs now. A final one is judged again too, since the floor or
    the margin may have moved; ``final=False`` leaves those out.

    Batches are read unlocked: more oracle answers only narrow the gap between
    score and ceiling, so an answer that lands meanwhile cannot undo a step."""
    stmt = (
        select(GeneratorSubmission)
        .options(defer(GeneratorSubmission.source_bytes, raiseload=True))
        .where(
            GeneratorSubmission.status == "active",
            GeneratorSubmission.copy_held_at.is_(None),
            GeneratorSubmission.public_default.is_(False),
            GeneratorSubmission.round_score.is_(None),
            GeneratorSubmission.single_pass_score.is_not(None),
        )
        .order_by(GeneratorSubmission.submitted_at, GeneratorSubmission.submission_id)
    )
    if not final:
        stmt = stmt.where(GeneratorSubmission.single_pass_final_at.is_(None))
    if for_update:
        stmt = stmt.with_for_update()
    rows = list(await session.scalars(stmt))
    passes = await _passes(session, rows, frontier_weight=settings.frontier_weight)
    return [
        OpenCheck(
            row=row,
            passes=passes[row.submission_id],
            step=next_step(
                passes[row.submission_id],
                floor=floor,
                margin=settings.single_pass_close_margin,
            ),
        )
        for row in rows
    ]


async def _passes(
    session: AsyncSession,
    rows: Sequence[GeneratorSubmission],
    *,
    frontier_weight: float,
) -> dict[UUID, list[Pass]]:
    indexes = {
        row.submission_id: [
            index
            for index in (row.single_pass_first_index, row.single_pass_index)
            if index is not None
        ]
        for row in rows
    }
    batches = {
        batch.prescreen_index: batch
        for batch in await session.scalars(
            select(GeneratorPrescreen)
            .options(
                defer(GeneratorPrescreen.dataset_bytes),
                defer(GeneratorPrescreen.column_cases),
                defer(GeneratorPrescreen.generation),
            )
            .where(
                GeneratorPrescreen.prescreen_index.in_(
                    {index for wanted in indexes.values() for index in wanted}
                )
            )
        )
    }
    policies = {
        revision: await settings_at(session, revision)
        for revision in {batch.settings_revision for batch in batches.values()}
    }
    return {
        submission_id: [
            measured_pass(
                batches[index],
                submission_id,
                policies[batches[index].settings_revision],
                frontier_weight=frontier_weight,
            )
            for index in wanted
        ]
        for submission_id, wanted in indexes.items()
    }


async def settle_scores(
    session: AsyncSession,
    settings: GeneratorCompetitionSettings,
    *,
    floor: float,
    now: datetime,
) -> list[str]:
    """Advance every unapplied score one step (caller commits): finalize it,
    or queue the pass it still needs. Oracle checks wait for a validator
    (:func:`oracle_work`). Nothing moves while the lane is off."""
    if settings.single_pass_mode == "off":
        return []
    await _close_expired_oracle_runs(session, now=now)
    notes: list[str] = []
    for check in await open_checks(session, settings, floor=floor, for_update=True):
        row = check.row
        if check.step == "final":
            row.single_pass_score = mean_score(check.passes)[0]
            if row.single_pass_final_at is not None:
                continue
            row.single_pass_final_at = now
        elif check.step == "oracle":
            row.single_pass_final_at = None
            continue
        else:
            row.single_pass_first_index = (
                row.single_pass_index if check.step == "second_pass" else None
            )
            row.single_pass_index = None
            row.single_pass_score = None
            row.single_pass_final_at = None
            row.single_pass_attempts = 0
            row.single_pass_retry_at = None
        notes.append(f"single pass: {row.submission_id} {check.step}")
    await session.flush()
    return notes


# --- oracle -----------------------------------------------------------------


def current_check(batch: GeneratorPrescreen, column_id: str) -> dict[str, Any]:
    """The current oracle's record on one column (what it was ``asked``, its
    ``answers``, its ``runs``), or nothing. A record by any other oracle does
    not count; :func:`_fresh_check` sets it aside once this one is asked."""
    check = (batch.oracle or {}).get(column_id) or {}
    return dict(check) if check.get("oracle") == str(BUILTIN_ORACLE_AGENT_ID) else {}


def _record_oracles(check: Mapping[str, Any]) -> list[str]:
    return list(dict.fromkeys(oracle_name(r["agent_id"]) for r in check["runs"]))


def retired_oracles(batch: GeneratorPrescreen, column_id: str) -> list[str]:
    """Oracles whose stored answers on one column do not count."""
    check = (batch.oracle or {}).get(column_id) or {}
    records = list(check.get("retired") or ())
    if check.get("runs") and not current_check(batch, column_id):
        records.append(check)
    return list(dict.fromkeys(name for rec in records for name in _record_oracles(rec)))


def _fresh_check(batch: GeneratorPrescreen, column_id: str) -> dict[str, Any]:
    """An empty record for the current oracle that keeps the one it replaces,
    receipts included, under ``retired``."""
    old = dict((batch.oracle or {}).get(column_id) or {})
    retired = list(old.pop("retired", None) or ())
    if old.get("runs"):
        retired.append(old)
    return {
        "oracle": str(BUILTIN_ORACLE_AGENT_ID),
        **({"retired": retired} if retired else {}),
    }


def _store_check(
    batch: GeneratorPrescreen, column_id: str, check: dict[str, Any]
) -> None:
    batch.oracle = {**(batch.oracle or {}), column_id: check}


@dataclass(frozen=True)
class OracleState:
    """Where one pass's oracle check stands."""

    runs: int
    running: bool
    retry_at: datetime | None
    held: str | None
    """Why it waits for an operator, or None."""
    cases: list[str]
    """What the next run asks, drawn in an order set by the secret seed."""


async def oracle_state(
    session: AsyncSession,
    measured: Pass,
    settings: GeneratorCompetitionSettings,
    *,
    now: datetime,
) -> OracleState:
    attempts = list(
        await session.scalars(
            select(GeneratorPrescreenAttempt).where(
                GeneratorPrescreenAttempt.prescreen_index
                == measured.batch.prescreen_index,
                GeneratorPrescreenAttempt.column_id == measured.column_id,
            )
        )
    )
    running = any(a.status == "leased" and a.ticket_deadline > now for a in attempts)
    # A retired oracle's runs use up nothing.
    attempts = [a for a in attempts if a.agent_id == BUILTIN_ORACLE_AGENT_ID]
    ended = max(
        (a.finished_at or a.ticket_deadline for a in attempts),
        default=None,
    )
    retry_at = (
        ended + timedelta(seconds=settings.retry_backoff_seconds)
        if ended is not None and not running
        else None
    )
    allowed = settings.single_pass_oracle_max_cases - (
        len(measured.attested) + len(measured.failed)
    )
    held = None
    if not running:
        if settings.frontier_oracle == "off":
            held = "frontier_oracle is off"
        elif settings.frontier_weight <= 0:
            held = "frontier_weight is 0"
        elif measured.unbelieved and not measured.unanswered:
            held = (
                f"the oracle solved none of {len(measured.failed)} cases; "
                "accept that or rerun it"
            )
        elif allowed <= 0:
            held = "single_pass_oracle_max_cases is used up"
        elif len(attempts) >= settings.single_pass_oracle_max_attempts:
            held = "single_pass_oracle_max_attempts is used up"
    return OracleState(
        runs=len(attempts),
        running=running,
        retry_at=retry_at,
        held=held,
        cases=frontier_audit_sample(
            measured.batch.seed, measured.column_id, measured.unanswered, allowed
        ),
    )


@dataclass(frozen=True)
class OracleWork:
    batch: GeneratorPrescreen
    column_id: str
    cases: list[str]


async def oracle_work(
    session: AsyncSession,
    settings: GeneratorCompetitionSettings,
    *,
    floor: float,
    now: datetime,
    runnable: Callable[[GeneratorPrescreen], bool],
) -> OracleWork | None:
    """The oldest generator's oracle check that can run now, its batch locked,
    so two validators never take the same one. ``runnable`` is whether the
    polling validator can run the batch's packs."""
    if settings.frontier_oracle == "off":
        return None
    for check in await open_checks(session, settings, floor=floor, final=False):
        if check.step != "oracle":
            continue
        for measured in check.passes:
            if not measured.unanswered or not runnable(measured.batch):
                continue
            locked = await session.scalar(
                select(GeneratorPrescreen.prescreen_index)
                .where(
                    GeneratorPrescreen.prescreen_index == measured.batch.prescreen_index
                )
                .with_for_update(skip_locked=True)
            )
            if locked is None:
                continue
            state = await oracle_state(session, measured, settings, now=now)
            if (
                state.running
                or state.held is not None
                or (state.retry_at is not None and state.retry_at > now)
            ):
                continue
            # An answer that landed since the read above started this backoff
            # again, so ``state.cases`` is still what is unanswered.
            await session.refresh(measured.batch, ["oracle"])
            return OracleWork(
                batch=measured.batch,
                column_id=measured.column_id,
                cases=state.cases,
            )
    return None


def note_oracle_lease(work: OracleWork) -> None:
    """Pin the cases a run was asked: its report must name exactly these."""
    check = current_check(work.batch, work.column_id) or _fresh_check(
        work.batch, work.column_id
    )
    _store_check(work.batch, work.column_id, {**check, "asked": work.cases})


class OracleRejected(ValueError):
    """An oracle report that cannot stand as a witness."""


def record_oracle_answers(
    batch: GeneratorPrescreen,
    column_id: str,
    results: Sequence[GeneratorRoundCaseResult],
    *,
    solve_threshold: float,
    receipt: Mapping[str, Any],
) -> None:
    """Keep a run's answers (caller holds the batch lock and commits). A
    faulted case was not answered, so it is asked again."""
    check = current_check(batch, column_id)
    got = [r.case_id for r in results]
    if len(got) != len(set(got)) or set(got) != set(check.get("asked") or ()):
        raise OracleRejected("oracle results must cover exactly the leased cases")
    if all(r.fault for r in results):
        raise OracleRejected(
            "every oracle case faulted; hand the lease back as an infrastructure "
            "failure"
        )
    check["answers"] = {
        **(check.get("answers") or {}),
        **{r.case_id: r.score >= solve_threshold for r in results if not r.fault},
    }
    check["runs"] = [
        *(check.get("runs") or ()),
        {**receipt, "results": [r.model_dump(mode="json") for r in results]},
    ]
    _store_check(batch, column_id, check)


async def rule_oracle(
    session: AsyncSession,
    batch: GeneratorPrescreen,
    column_id: str,
    *,
    ruling: Literal["accept", "rerun"],
    actor: str,
    now: datetime,
) -> list[str]:
    """Apply an operator's ruling on the oracle's answers to one column, and
    return the oracles whose answers it dropped (caller holds the batch lock and
    commits). ``accept`` lets answers that solved nothing fail the generator.
    ``rerun`` sets every stored answer aside, so the cases are asked again. The
    next tick applies either."""
    if ruling == "accept":
        check = current_check(batch, column_id)
        if not check.get("answers"):
            raise OracleRejected("the current oracle has no answers to accept")
        check["accepted"] = {"actor": actor, "at": now.isoformat()}
        _store_check(batch, column_id, check)
        return []
    check = (batch.oracle or {}).get(column_id) or {}
    if not check.get("runs"):
        raise OracleRejected("no oracle answered this column")
    if await session.scalar(
        select(GeneratorPrescreenAttempt.agent_id).where(
            GeneratorPrescreenAttempt.prescreen_index == batch.prescreen_index,
            GeneratorPrescreenAttempt.column_id == column_id,
            GeneratorPrescreenAttempt.status == "leased",
            GeneratorPrescreenAttempt.ticket_deadline > now,
        )
    ):
        raise OracleRejected("an oracle run is open on this column")
    dropped = _record_oracles(check)
    _store_check(batch, column_id, _fresh_check(batch, column_id))
    return dropped


async def oracle_reading(
    session: AsyncSession,
    batch: GeneratorPrescreen,
    *,
    agent_id: UUID,
    validator_hotkey: str,
    deadline: datetime,
) -> bool:
    """Whether this lease is an open oracle run, which may read the dataset of
    a scored batch."""
    attempt = await session.get(
        GeneratorPrescreenAttempt,
        (batch.prescreen_index, agent_id, validator_hotkey, deadline),
    )
    return bool(attempt and attempt.column_id and attempt.status == "leased")


async def _close_expired_oracle_runs(session: AsyncSession, *, now: datetime) -> None:
    await session.execute(
        update(GeneratorPrescreenAttempt)
        .where(
            GeneratorPrescreenAttempt.column_id.is_not(None),
            GeneratorPrescreenAttempt.status == "leased",
            GeneratorPrescreenAttempt.ticket_deadline <= now,
        )
        .values(
            status="failed",
            detail="oracle lease expired",
            finished_at=GeneratorPrescreenAttempt.ticket_deadline,
        )
        .execution_options(synchronize_session=False)
    )
