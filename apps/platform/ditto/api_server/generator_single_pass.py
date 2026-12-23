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

**Frontier credit is not measured.** No oracle runs here, so a case no two
owners solved stays unsolved. :func:`frontier_ceiling` reports the score a
column would reach if every one of those were attested, so an operator can see
which low scores that could change.

**Batches.** A pass is a ``generator_prescreens`` batch of kind
``single_pass`` and uses that lane's leases, tickets, integrity checks and
wire protocol (:mod:`ditto.api_server.generator_prescreens`); the scorer and
validators need no release. What differs is here.

**Order and retries.** Paid generators go first, then the oldest upload
(:func:`waiting_generators`). Each is scored once: a recorded score is final.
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
switch), who still has attempts left, and whether recorded scores may be
written to ``round_score``.

**Modes.** ``single_pass_mode`` is ``off`` (shipped), ``shadow`` (scores are
recorded on ``single_pass_score`` only) or ``enforce`` (they are also copied
to ``round_score``, :func:`apply_scores`, including those shadow recorded, so
no generator is run twice). It is the lane's only switch: the competition's
``mode`` is not read. Leave that on, since ``mode=off`` also stops dueling
seasons, and bench v16+ agent runs need a dueling slice.

**Beside dueling.** Slices have their own scorer workers and leases, so a batch
never holds one up beyond the scorer host's four shared build places
(``single_pass_columns``). On validators a panel run takes the slot already
reserved for rounds, one at a time per host, and canonical agent work keeps
the rest.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import defer

from ditto.api_server.generator_rounds import select_round_panel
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
) -> list[GeneratorSubmission]:
    """The next batch, one generator per owner. A generator an earlier batch
    failed to measure runs alone."""
    ready = [
        entry.row
        for entry in waiting
        if not entry.exhausted
        and (
            entry.row.single_pass_retry_at is None
            or entry.row.single_pass_retry_at <= now
        )
    ]
    if ready and ready[0].single_pass_attempts > 0:
        return ready[:1]
    picked: dict[str, GeneratorSubmission] = {}
    for row in ready:
        if len(picked) >= settings.single_pass_columns:
            break
        if row.single_pass_attempts == 0:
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
    """In ``enforce``, copy every recorded pass score that is not yet a
    generator's first score to ``round_score`` (caller commits).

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
    one measures the same cases. Nobody takes over a dropped champion's title:
    the bonus is for beating the actual champion."""
    missing = full_panel_size(settings) - len(seated(row.panel))
    if missing <= 0:
        return []
    known_agents = {slot["agent_id"] for slot in row.panel}
    known_owners = {slot["owner_key"] for slot in row.panel}
    ranked = await select_round_panel(
        session,
        settings.model_copy(
            update={
                "panel_size": settings.panel_size + len(row.panel),
                "reference_agent_ids": [],
            }
        ),
    )
    added = [
        {**slot, "champion": False, "replacement": True}
        for slot in ranked.panel
        if slot["agent_id"] not in known_agents
        and slot["owner_key"] not in known_owners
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


def frontier_ceiling(
    pack: Mapping[str, Any], params: Mapping[str, float | int]
) -> float:
    """The score ``pack`` would reach if every unsolved case earned full
    frontier credit. A score already above the floor cannot need it."""
    from ditto.api_server.generator_frontier import apply_frontier

    unsolved = [
        (case["case_id"], case["fingerprint"])
        for case in pack["cases"]
        if case["status"] == "unsolved"
    ]
    return float(
        apply_frontier(dict(pack), unsolved, {**params, "frontier_weight": 1.0})[
            "score"
        ]
    )
