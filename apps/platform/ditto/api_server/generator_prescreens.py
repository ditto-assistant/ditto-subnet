"""Generator pre-screens: a cheap first measurement for never-scored generators.

A challenger column measures a never-scored generator on a full round:
``cases_per_seed`` cases, the whole panel, one column per round. A pre-screen
measures several at once, cheaply, in the time no round needs the panel: a
batch of up to ``prescreen_columns`` generators from the head of the
challenger queue (one per owner, each never pre-screened), ``prescreen_cases``
cases each on a fresh secret seed, run by the top ``prescreen_panel_size``
runnable ledger owners. Its column scores only order the challenger queue;
a pre-screen is never paid and never on the ledger.

A batch lives in ``generator_prescreens``, apart from chain-epoch rounds, so
no round code path ever reads one. Its index starts at
:data:`PRESCREEN_INDEX_BASE`, far above any round index, so the scorer and
validator wire protocols, which carry a round index, route a pre-screen
without a release of either. Lifecycle: ``generating`` (columns and panel
frozen) -> ``running`` -> ``scoring`` -> ``scored``, or ``void``. A batch
opens only while no round and no other batch is in flight, and only when the
next round opens later than :data:`PRESCREEN_TTL` from now; one not scored
within that TTL is void and its generators return to the queue unscreened.
So a batch always closes before the next round opens: it never holds the
panel or the scorer a round needs, and it never races a round's opening.

The lane ships off (``prescreen_enabled``): it spends inference.

A batch of kind ``single_pass`` uses this lane's leases, tickets and wire
protocol to score never-scored generators for good while rounds are paused.
What it does differently is in :mod:`ditto.api_server.generator_single_pass`.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import hashlib
import logging
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any, Literal
from uuid import UUID, uuid4

from sqlalchemy import func, select, text, true, update

from ditto.api_models.generator import PanelCaseResult
from ditto.api_models.generator_round_validator import accepted_grading_versions
from ditto.api_models.generator_rounds import (
    GeneratorRoundWork,
    RoundCaseRef,
    RoundMatrix,
    RoundMatrixAgent,
    RoundMatrixColumn,
    RoundSourceColumn,
)
from ditto.api_models.ticket_status import TicketPurpose, TicketStatus
from ditto.api_server import popi as popi_lane
from ditto.api_server.generator_competition import (
    load_settings,
    scorer_request_error,
    settings_at,
)
from ditto.api_server.generator_rounds import (
    CHAIN_BLOCK_SECONDS,
    IN_FLIGHT_ROUND_STATUSES,
    MAX_GENERATION_ATTEMPTS,
    ROUND_LEASE_TTL,
    RoundResultRejected,
    RoundSubmissionRejected,
    choose_round_bench_version,
    panel_ineligibility,
    round_case_id,
    round_column_seed,
    select_round_columns,
    select_round_panel,
)
from ditto.api_server.generator_scorer_capability import (
    ScorerCapability,
    live_scorer,
    version_refusal,
)
from ditto.api_server.generator_scorer_capability import (
    refusal as capability_refusal,
)
from ditto.api_server.generator_single_pass import (
    KIND_PRESCREEN,
    KIND_SINGLE_PASS,
    MIN_ANSWERED_SHARE,
    SINGLE_PASS_TTL,
    apply_scores,
    dataset_families,
    failed_run_agents,
    full_panel_size,
    independent_panel,
    panel_seats,
    pick_batch,
    refill_panel,
    release_unmeasured,
    requeue_failed,
    runs_left,
    settle_scores,
    single_pass_active,
    waiting_generators,
)
from ditto.db.models import (
    GeneratorPrescreen,
    GeneratorPrescreenAttempt,
    GeneratorPrescreenResult,
    GeneratorRound,
    GeneratorSubmission,
    ValidatorTicket,
)
from ditto.db.queries.generator import claimed_fingerprints, restore_superseded

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from ditto.api_models.generator import (
        GeneratorCompetitionSettings,
        GeneratorScorerFault,
    )
    from ditto.api_models.generator_round_validator import GeneratorRoundCaseResult
    from ditto.api_models.generator_rounds import (
        GeneratorRoundGenerateResult,
        GeneratorRoundScoreResult,
    )
    from ditto.api_server.generator_competition import ResolvedSettings
    from ditto.api_server.generator_rounds import ChainPosition

logger = logging.getLogger(__name__)

RunOutcome = Literal["accepted", "duplicate", "refused"]

# Pre-screen indexes start here (2**40), far above any chain-epoch round
# index; the database pins it (``generator_prescreens_index_check``).
PRESCREEN_INDEX_BASE = 1 << 40
# A batch not scored this long after it opened is void: its generation or
# panel never finished, and its generators return to the queue. A batch opens
# only when the next round opens later than this, so it always closes first.
# A batch takes minutes (a few 16-case columns on three agents).
PRESCREEN_TTL = timedelta(minutes=60)
IN_FLIGHT_PRESCREEN_STATUSES = ("generating", "running", "scoring")
# Serializes opening, so two ticks never open two batches at once.
_OPEN_LOCK_KEY = 0x4750_5253_4352_4E01  # "GPRSCRN"


def is_prescreen_index(index: int) -> bool:
    """Whether a round index on the wire names a pre-screen batch."""
    return index >= PRESCREEN_INDEX_BASE


def seconds_until_epoch(position: ChainPosition, epoch: int) -> float | None:
    """Estimated seconds from ``position`` until ``SubnetEpochIndex`` reaches
    ``epoch``, by ``generator_rounds.round_seconds_left``'s arithmetic: the
    next epoch fires at ``next_epoch_block`` and each further one adds
    ``tempo`` blocks. None without a predicted next epoch block."""
    if position.next_epoch_block is None:
        return None
    epochs_after_next = epoch - position.subnet_epoch_index - 1
    if epochs_after_next < 0:
        return 0.0
    block = position.next_epoch_block + epochs_after_next * position.tempo
    return float((block - position.block) * CHAIN_BLOCK_SECONDS)


def _column(index: int, row: GeneratorSubmission) -> dict[str, Any]:
    return {
        "column_id": f"c{index}",
        "submission_id": str(row.submission_id),
        "miner_hotkey": row.miner_hotkey,
        "owner_key": row.owner_key,
        "source_sha256": row.source_sha256,
        "counted": False,
        "public_default": False,
    }


def seated_panel(row: GeneratorPrescreen) -> list[dict[str, Any]]:
    """The batch's frozen panel minus agents dropped while it ran."""
    return [slot for slot in row.panel if not slot.get("dropped_reason")]


async def expire_prescreen_tickets(
    session: AsyncSession,
    row: GeneratorPrescreen,
    *,
    now: datetime,
    detail: str,
    agent_ids: set[UUID] | None = None,
) -> int:
    """Expire a batch's live panel tickets, revoke their inference, and close
    their attempts (``generator_rounds.expire_round_tickets``'s twin).

    ``agent_ids`` limits this to those panel agents (a mid-batch drop)."""
    if row.dataset_sha256 is None:
        return 0
    only = (
        GeneratorPrescreenAttempt.agent_id.in_(agent_ids)
        if agent_ids is not None
        else true()
    )
    from ditto.db.queries.inference import revoke_ticket_inference

    # Only tickets this batch's own leased attempts name (agent, validator,
    # deadline) are expired; a dataset digest alone does not identify a batch.
    tickets = list(
        await session.scalars(
            select(ValidatorTicket)
            .join(
                GeneratorPrescreenAttempt,
                (GeneratorPrescreenAttempt.prescreen_index == row.prescreen_index)
                & (GeneratorPrescreenAttempt.status == "leased")
                & (GeneratorPrescreenAttempt.agent_id == ValidatorTicket.agent_id)
                & (
                    GeneratorPrescreenAttempt.validator_hotkey
                    == ValidatorTicket.validator_hotkey
                )
                & (
                    GeneratorPrescreenAttempt.ticket_deadline
                    == ValidatorTicket.deadline
                ),
            )
            .where(
                ValidatorTicket.purpose == TicketPurpose.GENERATOR_ROUND,
                ValidatorTicket.status == TicketStatus.ISSUED,
                ValidatorTicket.dataset_sha256 == row.dataset_sha256,
                only,
            )
            .with_for_update(of=ValidatorTicket)
        )
    )
    for ticket in tickets:
        await revoke_ticket_inference(session, ticket=ticket, now=now)
        ticket.status = TicketStatus.EXPIRED
        ticket.retry_after = None
    await session.execute(
        update(GeneratorPrescreenAttempt)
        .where(
            GeneratorPrescreenAttempt.prescreen_index == row.prescreen_index,
            GeneratorPrescreenAttempt.status == "leased",
            only,
        )
        .values(status="failed", detail=detail[:500], finished_at=now)
    )
    return len(tickets)


async def batch_settings(
    session: AsyncSession, row: GeneratorPrescreen
) -> GeneratorCompetitionSettings:
    """The policy the batch opened under."""
    return await settings_at(session, row.settings_revision)


async def void_prescreen(
    session: AsyncSession, row: GeneratorPrescreen, reason: str, *, now: datetime
) -> None:
    """Void a batch, stop its panel runs, and return its generators to the
    queue unscreened. A void batch keeps no score, so every generator still
    bound to it is unbound."""
    row.status = "void"
    row.void_reason = reason[:1000]
    row.closed_at = now
    row.lease_id = None
    row.lease_expires_at = None
    await expire_prescreen_tickets(
        session, row, now=now, detail=f"pre-screen void: {reason}"
    )
    await session.execute(
        update(GeneratorSubmission)
        .where(GeneratorSubmission.prescreen_index == row.prescreen_index)
        .values(prescreen_index=None, prescreen_score=None)
    )
    if row.kind == KIND_SINGLE_PASS:
        await release_unmeasured(
            session, row, settings=await batch_settings(session, row), now=now
        )


async def void_expired_prescreens(session: AsyncSession, *, now: datetime) -> list[str]:
    notes: list[str] = []
    for row in await session.scalars(
        select(GeneratorPrescreen)
        .where(
            GeneratorPrescreen.status.in_(IN_FLIGHT_PRESCREEN_STATUSES),
            GeneratorPrescreen.expires_at <= now,
        )
        .order_by(GeneratorPrescreen.prescreen_index)
        .with_for_update()
    ):
        await void_prescreen(
            session,
            row,
            f"expired: not scored within {row.expires_at - row.opened_at}",
            now=now,
        )
        notes.append(f"prescreen {row.prescreen_index}: void (expired)")
    return notes


async def open_prescreen(
    session: AsyncSession,
    *,
    resolved: ResolvedSettings,
    now: datetime,
    next_round_in: float | None,
) -> GeneratorPrescreen | None:
    """Open one batch when the lane is enabled and idle, else None (caller
    commits). ``next_round_in`` is the seconds until the next round opens; a
    batch needs more than :data:`PRESCREEN_TTL`, and none opens without it."""
    settings = resolved.settings
    if (
        settings.mode == "off"
        or not settings.prescreen_enabled
        or not settings.validator_rounds_enabled
        or not resolved.valid
        or next_round_in is None
        or next_round_in <= PRESCREEN_TTL.total_seconds()
    ):
        return None
    # Match validator_generator_round.request_generator_round_job: when PoPI's
    # single-pass generator gate is active, validators receive 204 before
    # _lease_prescreen_job, so opening a batch would only burn scorer compute.
    popi_settings, _ = await popi_lane.load_settings(session)
    if popi_settings.single_pass_generator_gate:
        return None
    await session.execute(
        text("SELECT pg_advisory_xact_lock(:key)"), {"key": _OPEN_LOCK_KEY}
    )
    busy = await session.scalar(
        select(func.count())
        .select_from(GeneratorPrescreen)
        .where(GeneratorPrescreen.status.in_(IN_FLIGHT_PRESCREEN_STATUSES))
    )
    rounds = await session.scalar(
        select(func.count())
        .select_from(GeneratorRound)
        .where(GeneratorRound.status.in_(IN_FLIGHT_ROUND_STATUSES))
    )
    if busy or rounds:
        return None
    queue = (await select_round_columns(session, settings)).queue
    owners: set[str] = set()
    picked: list[GeneratorSubmission] = []
    for entry in queue:
        row = entry.row
        if entry.in_flight_round is not None or row.prescreen_index is not None:
            continue
        if row.owner_key in owners:
            continue
        owners.add(row.owner_key)
        picked.append(row)
        if len(picked) >= settings.prescreen_columns:
            break
    if not picked:
        return None
    panel = (
        await select_round_panel(
            session,
            settings.model_copy(update={"panel_size": settings.prescreen_panel_size}),
        )
    ).panel
    if len(panel) < settings.prescreen_panel_size:
        return None
    contract = await choose_round_bench_version(
        session,
        cases_per_column=settings.prescreen_cases,
        now=now,
        min_round_validators=settings.min_round_validators,
    )
    if contract.bench_version is None:
        return None
    prescreen = GeneratorPrescreen(
        prescreen_index=await _next_index(session),
        kind=KIND_PRESCREEN,
        status="generating",
        seed=secrets.token_hex(32),
        settings_revision=resolved.revision,
        cases_per_column=settings.prescreen_cases,
        bench_version=contract.bench_version,
        columns=[_column(index, row) for index, row in enumerate(picked)],
        panel=panel,
        opened_at=now,
        expires_at=now + PRESCREEN_TTL,
    )
    session.add(prescreen)
    await session.flush()
    for row in picked:
        row.prescreen_index = prescreen.prescreen_index
        row.prescreen_score = None
    return prescreen


async def discrimination_floor(session: AsyncSession) -> float:
    """The score at which the PoPI council considers a generator."""
    settings, _ = await popi_lane.load_settings(session)
    return settings.generator_gate_discrimination_floor


async def single_pass_blockers(
    session: AsyncSession, *, resolved: ResolvedSettings, now: datetime
) -> list[str]:
    """Why no single-pass batch can open now, apart from an empty queue."""
    settings = resolved.settings
    out: list[str] = []
    if settings.single_pass_mode == "off":
        out.append("single_pass_mode is off")
    if not settings.validator_rounds_enabled:
        out.append("validator_rounds_enabled is false")
    popi_settings, _ = await popi_lane.load_settings(session)
    if not popi_settings.single_pass_generator_gate:
        out.append(
            "popi_settings.single_pass_generator_gate is false: rounds score generators"
        )
    if await session.scalar(
        select(func.count())
        .select_from(GeneratorPrescreen)
        .where(GeneratorPrescreen.status.in_(IN_FLIGHT_PRESCREEN_STATUSES))
    ):
        out.append("a batch is in flight")
    # Rounds only move while the competition is on, so one left in flight by
    # mode=off must not hold this lane shut.
    if settings.mode != "off" and await session.scalar(
        select(func.count())
        .select_from(GeneratorRound)
        .where(GeneratorRound.status.in_(IN_FLIGHT_ROUND_STATUSES))
    ):
        out.append("a generator round is in flight")
    scorer = await live_scorer(session, now=now)
    refused = capability_refusal(scorer, settings.cases_per_seed)
    if refused is not None:
        out.append(refused)
    contract = await choose_round_bench_version(
        session,
        cases_per_column=settings.cases_per_seed,
        now=now,
        min_round_validators=settings.min_round_validators,
    )
    if contract.bench_version is None:
        out.append(contract.reason or "no bench contract can run")
    panel = (await select_round_panel(session, settings)).panel
    if len(panel) < full_panel_size(settings):
        out.append(
            f"only {len(panel)} of {full_panel_size(settings)} panel agents can run"
        )
    return out


async def open_single_pass(
    session: AsyncSession, *, resolved: ResolvedSettings, now: datetime
) -> GeneratorPrescreen | None:
    """Open the next single-pass batch if the lane is on, idle and able to
    finish one, else None (caller commits). Nothing is opened that would only
    be void: a void batch costs its generators an attempt."""
    settings = resolved.settings
    if not single_pass_active(settings):
        return None
    await session.execute(
        text("SELECT pg_advisory_xact_lock(:key)"), {"key": _OPEN_LOCK_KEY}
    )
    waiting = await waiting_generators(session, settings)
    panel_owners, spare = await panel_seats(session, settings)
    if not spare:
        # Nobody can take a panel owner's own seat; let the others go ahead.
        waiting = [w for w in waiting if w.row.owner_key not in panel_owners]
    picked = pick_batch(waiting, settings, now=now, panel_owners=panel_owners)
    if not picked or await single_pass_blockers(session, resolved=resolved, now=now):
        return None
    contract = await choose_round_bench_version(
        session,
        cases_per_column=settings.cases_per_seed,
        now=now,
        min_round_validators=settings.min_round_validators,
    )
    assert contract.bench_version is not None
    batch = GeneratorPrescreen(
        prescreen_index=await _next_index(session),
        kind=KIND_SINGLE_PASS,
        status="generating",
        seed=secrets.token_hex(32),
        settings_revision=resolved.revision,
        cases_per_column=settings.cases_per_seed,
        bench_version=contract.bench_version,
        columns=[_column(index, row) for index, row in enumerate(picked)],
        panel=await independent_panel(
            session, settings, {row.owner_key for row in picked}
        ),
        opened_at=now,
        expires_at=now + SINGLE_PASS_TTL,
    )
    session.add(batch)
    await session.flush()
    for row in picked:
        row.single_pass_index = batch.prescreen_index
    return batch


async def _next_index(session: AsyncSession) -> int:
    latest = await session.scalar(select(func.max(GeneratorPrescreen.prescreen_index)))
    return max(int(latest or 0) + 1, PRESCREEN_INDEX_BASE)


async def advance_prescreens(
    session: AsyncSession, *, now: datetime, next_round_in: float | None = None
) -> list[str]:
    """Void expired batches, drop panel agents that became ineligible from the
    running one, then open one if the lane is idle and the next round is more
    than :data:`PRESCREEN_TTL` away (caller commits)."""
    notes = await void_expired_prescreens(session, now=now)
    running = await running_prescreen(session, for_update=True)
    if running is not None:
        notes.extend(await drop_ineligible_prescreen_agents(session, running, now=now))
    resolved = await load_settings(session)
    opened = await open_prescreen(
        session, resolved=resolved, now=now, next_round_in=next_round_in
    )
    if opened is not None:
        notes.append(
            f"prescreen {opened.prescreen_index}: opened with "
            f"{len(opened.columns)} column(s) of {opened.cases_per_column} cases, "
            f"panel {len(opened.panel)}"
        )
    requeued = await requeue_failed(session, resolved.settings)
    if requeued:
        notes.append(f"single pass: requeued {requeued} failed in shadow")
    notes.extend(
        await settle_scores(
            session,
            resolved.settings,
            floor=await discrimination_floor(session),
            now=now,
        )
    )
    single = await open_single_pass(session, resolved=resolved, now=now)
    if single is not None:
        notes.append(
            f"single pass {single.prescreen_index}: opened with "
            f"{len(single.columns)} generator(s) of {single.cases_per_column} cases, "
            f"panel {len(single.panel)}"
        )
    applied = await apply_scores(session, resolved.settings, now=now)
    if applied:
        notes.append(f"single pass: applied {applied} recorded score(s)")
    for note in notes:
        logger.info("generator prescreens: %s", note)
    return notes


# --- scorer work ------------------------------------------------------------
#
# The scorer leases a batch through the round work protocol unchanged: the
# batch's index rides in ``round_index``, and the round endpoints route an
# index at or above PRESCREEN_INDEX_BASE here. A batch is leased only when no
# round needs the scorer.


@dataclass(frozen=True)
class PrescreenLease:
    row: GeneratorPrescreen
    work: GeneratorRoundWork


def prescreen_score_params(
    settings: GeneratorCompetitionSettings,
) -> dict[str, float | int]:
    """The ``challenge.ScoreParams`` a pre-screen is scored with: the round policy
    at the batch's case count, with panel minimums no larger than its panel."""
    params = dict(settings.score_params())
    params["target_cases"] = settings.prescreen_cases
    min_panel = min(int(params["min_panel"]), settings.prescreen_panel_size)
    params["min_panel"] = min_panel
    params["min_solver_owners"] = min(int(params["min_solver_owners"]), min_panel)
    return params


async def get_prescreen(
    session: AsyncSession, index: int, *, for_update: bool = False
) -> GeneratorPrescreen | None:
    stmt = select(GeneratorPrescreen).where(GeneratorPrescreen.prescreen_index == index)
    if for_update:
        # Re-read what an earlier unlocked read of this row left in the session.
        stmt = stmt.with_for_update().execution_options(populate_existing=True)
    return await session.scalar(stmt)


async def _source_columns(
    session: AsyncSession, row: GeneratorPrescreen
) -> list[RoundSourceColumn]:
    out: list[RoundSourceColumn] = []
    for column in row.columns:
        sub = await session.get(GeneratorSubmission, UUID(column["submission_id"]))
        if sub is None or sub.source_sha256 != column["source_sha256"]:
            raise RoundResultRejected(
                f"pre-screen column {column['column_id']} source is no longer available"
            )
        out.append(
            RoundSourceColumn(
                column_id=column["column_id"],
                submission_id=sub.submission_id,
                miner_hotkey=column["miner_hotkey"],
                source_sha256=sub.source_sha256,
                source_base64=base64.b64encode(sub.source_bytes).decode("ascii"),
            )
        )
    return out


async def build_prescreen_matrix(
    session: AsyncSession, row: GeneratorPrescreen
) -> RoundMatrix:
    """The batch's agent x generator matrix, in ScoreRound's input shape.

    Every column counts in its own matrix: a batch has no counted columns to
    rank agents by, and its agent standings are discarded. Only column scores
    are kept. A dropped panel agent's results never reach it.
    """
    cases_by_column: dict[str, list[dict[str, str]]] = row.column_cases or {}
    columns = [
        RoundMatrixColumn(
            column_id=column["column_id"],
            owner_key=column["owner_key"],
            counted=True,
            cases=[RoundCaseRef(**ref) for ref in cases_by_column[column["column_id"]]],
        )
        for column in row.columns
        if column["column_id"] in cases_by_column
    ]
    # Keyed by UUID: a panel slot stores its agent id as text.
    results = {
        result.agent_id: result
        for result in await session.scalars(
            select(GeneratorPrescreenResult).where(
                GeneratorPrescreenResult.prescreen_index == row.prescreen_index
            )
        )
    }
    agents = [
        RoundMatrixAgent(
            agent_id=slot["agent_id"],
            owner_key=slot["owner_key"],
            reference=bool(slot.get("reference", False)),
            champion=bool(slot.get("champion", False)),
            results=[
                PanelCaseResult(**r) for r in results[UUID(slot["agent_id"])].results
            ],
        )
        for slot in seated_panel(row)
        if UUID(slot["agent_id"]) in results
    ]
    claimed = await claimed_fingerprints(
        session,
        fingerprints=[ref.fingerprint for column in columns for ref in column.cases],
    )
    return RoundMatrix(columns=columns, agents=agents, claimed_fingerprints=claimed)


async def lease_prescreen_work(
    session: AsyncSession,
    *,
    resolved: ResolvedSettings,
    now: datetime,
    capability: ScorerCapability | None = None,
) -> PrescreenLease | None:
    """Lease the oldest batch needing generation or scoring (caller commits).

    Mirrors ``generator_rounds.lease_round_work``: a batch the polling scorer
    cannot generate (case bounds or grading versions) is void with an
    ``infra:`` reason, and one whose generation lease keeps expiring is void.
    """
    settings = resolved.settings
    kinds = []
    if settings.mode != "off" and settings.prescreen_enabled:
        kinds.append(KIND_PRESCREEN)
    if single_pass_active(settings):
        kinds.append(KIND_SINGLE_PASS)
    if not kinds:
        return None
    row = await session.scalar(
        select(GeneratorPrescreen)
        .where(
            GeneratorPrescreen.kind.in_(kinds),
            GeneratorPrescreen.status.in_(("generating", "scoring")),
            (GeneratorPrescreen.lease_id.is_(None))
            | (GeneratorPrescreen.lease_expires_at <= now),
        )
        .order_by(GeneratorPrescreen.prescreen_index)
        .limit(1)
        .with_for_update(skip_locked=True)
    )
    if row is None:
        return None
    if row.status == "generating" and row.lease_attempts >= MAX_GENERATION_ATTEMPTS:
        await void_prescreen(
            session, row, "pre-screen generation lease expired repeatedly", now=now
        )
        await session.flush()
        return None
    refused = None
    if row.status == "generating":
        refused = capability_refusal(
            capability, row.cases_per_column, what="the pre-screen's cases_per_column"
        ) or version_refusal(capability, row.bench_version)
    if refused is not None:
        await void_prescreen(session, row, f"infra: {refused}", now=now)
        await session.flush()
        return None
    row.lease_id = uuid4()
    row.lease_expires_at = now + ROUND_LEASE_TTL
    row.lease_attempts += 1
    await session.flush()
    if row.status == "generating":
        work = GeneratorRoundWork(
            kind="generate",
            lease_id=row.lease_id,
            round_index=row.prescreen_index,
            lease_expires_at=row.lease_expires_at,
            seed=row.seed,
            cases_per_column=row.cases_per_column,
            columns=await _source_columns(session, row),
            bench_version=row.bench_version,
        )
    else:
        work = GeneratorRoundWork(
            kind="score",
            lease_id=row.lease_id,
            round_index=row.prescreen_index,
            lease_expires_at=row.lease_expires_at,
            params=(
                # A single pass scores exactly as a round column does.
                (await batch_settings(session, row)).score_params()
                if row.kind == KIND_SINGLE_PASS
                else prescreen_score_params(await batch_settings(session, row))
            ),
            matrix=await build_prescreen_matrix(session, row),
        )
    return PrescreenLease(row=row, work=work)


def _check_lease(
    row: GeneratorPrescreen | None, lease_id: UUID, status: str
) -> GeneratorPrescreen:
    if row is None:
        raise RoundResultRejected("pre-screen not found")
    if row.status != status or row.lease_id != lease_id:
        raise RoundResultRejected(f"pre-screen is {row.status}; lease is not current")
    return row


async def _void_for_scorer_fault(
    session: AsyncSession,
    row: GeneratorPrescreen,
    *,
    kind: str,
    detail: str,
    scorer_version: str,
    now: datetime,
) -> None:
    generation = dict(row.generation or {})
    generation["scorer_fault"] = {
        "error_kind": kind,
        "detail": detail[:2000],
        "scorer_version": scorer_version,
        "at": now.isoformat(),
    }
    row.generation = generation
    await void_prescreen(
        session,
        row,
        f"infra: scorer {scorer_version} could not generate this pre-screen "
        f"({kind}): {detail}",
        now=now,
    )


async def record_prescreen_generation(
    session: AsyncSession, payload: GeneratorRoundGenerateResult, *, now: datetime
) -> GeneratorPrescreen:
    """Store a batch's generated dataset (caller commits).

    A column that fails on its pre-screen seed scores zero once the batch is
    scored (:func:`_finish_prescreen`), and its generator is not rejected: a
    batch asks for ``prescreen_cases``, which rounds never ask for, so
    rejection stays a round's verdict. A single pass does ask for a round's
    cases, so in ``enforce`` it rejects as a round does.
    """
    row = _check_lease(
        await get_prescreen(session, payload.round_index, for_update=True),
        payload.lease_id,
        "generating",
    )
    frozen = {column["column_id"]: column for column in row.columns}
    if {c.column_id for c in payload.columns} != set(frozen):
        raise RoundResultRejected(
            "result columns do not match the pre-screen's columns"
        )
    refused = next(
        (
            c.error or (c.seed.error if c.seed else None)
            for c in payload.columns
            if scorer_request_error(c.error)
            or (c.seed is not None and scorer_request_error(c.seed.error))
        ),
        None,
    )
    if refused is not None:
        await _void_for_scorer_fault(
            session,
            row,
            kind="unsupported_request",
            detail=refused,
            scorer_version=payload.scorer_version,
            now=now,
        )
        await session.flush()
        return row
    accepted = accepted_grading_versions(row.bench_version)
    column_cases: dict[str, list[dict[str, str]]] = {}
    summary: list[dict[str, Any]] = []
    for result in payload.columns:
        declared = result.seed.grading_bench_version if result.seed else None
        if declared is not None and declared not in accepted:
            raise RoundResultRejected(
                f"column {result.column_id} pack grades at v{declared}, which a "
                f"v{row.bench_version} pre-screen does not accept"
            )
        column = frozen[result.column_id]
        if str(result.submission_id) != column["submission_id"]:
            raise RoundResultRejected(
                f"column {result.column_id} names another submission"
            )
        ok = bool(result.ok and result.seed is not None and result.seed.valid)
        if ok:
            assert result.seed is not None
            if result.seed.seed != round_column_seed(row.seed, result.column_id):
                raise RoundResultRejected(
                    f"column {result.column_id} ran on another seed"
                )
            refs = result.seed.validation.cases or []
            if len(refs) != row.cases_per_column:
                raise RoundResultRejected(
                    f"column {result.column_id} case count mismatch"
                )
            column_cases[result.column_id] = [
                {
                    "case_id": round_case_id(result.column_id, ref.case_id),
                    "fingerprint": ref.fingerprint,
                }
                for ref in refs
            ]
        summary.append(
            {
                "column_id": result.column_id,
                "ok": ok,
                "error": (result.error or result.build.error or "")[:2000] or None,
                "build_ms": result.build.duration_ms,
                "generate_ms": result.seed.duration_ms if result.seed else None,
            }
        )
    generation = dict(row.generation or {})
    generation.update(
        {
            "scorer_version": payload.scorer_version,
            "sandbox": payload.sandbox,
            "columns": summary,
            "generated_at": now.isoformat(),
        }
    )
    row.generation = generation
    row.lease_id = None
    row.lease_expires_at = None
    if row.kind == KIND_SINGLE_PASS:
        await _reject_failed_generators(session, row, summary, now=now)
    if not column_cases:
        # Every column failed on its own seed (a scorer that cannot serve the
        # request reports a fault instead, above). The panel has nothing to
        # run, so the batch is done and each column scores zero, as a failed
        # column does in a batch that runs. Voiding it would return a lone
        # broken generator to the queue head, to fail again every tick.
        await _finish_prescreen(
            session, row, scorer_version=payload.scorer_version, now=now
        )
        return row
    if payload.dataset_base64 is None or payload.dataset_sha256 is None:
        await void_prescreen(
            session, row, "the scorer reported valid packs without a dataset", now=now
        )
        return row
    try:
        dataset = base64.b64decode(payload.dataset_base64, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise RoundResultRejected("dataset_base64 is not valid base64") from exc
    if hashlib.sha256(dataset).hexdigest() != payload.dataset_sha256:
        raise RoundResultRejected("dataset bytes do not match dataset_sha256")
    if row.kind == KIND_SINGLE_PASS:
        # Up to 32 MB of JSON: parse it off the event loop.
        row.generation = {
            **generation,
            "families": await asyncio.to_thread(dataset_families, dataset),
        }
    row.dataset_bytes = dataset
    row.dataset_sha256 = payload.dataset_sha256
    row.column_cases = column_cases
    row.status = "running"
    await session.flush()
    return row


async def _reject_failed_generators(
    session: AsyncSession,
    row: GeneratorPrescreen,
    summary: list[dict[str, Any]],
    *,
    now: datetime,
) -> None:
    """In a batch opened in ``enforce``, reject a generator whose build or pack
    failed on its pass seed, as ``generator_rounds.record_generation`` does. A
    batch opened in ``shadow`` rejects nobody, even if the mode has changed
    since. A sandbox failure never gets here: the scorer reports a fault."""
    if (await batch_settings(session, row)).single_pass_mode != "enforce":
        return
    frozen = {column["column_id"]: column for column in row.columns}
    for result in summary:
        if result["ok"]:
            continue
        sub = await session.get(
            GeneratorSubmission,
            UUID(frozen[result["column_id"]]["submission_id"]),
            with_for_update=True,
        )
        if sub is not None and sub.status == "active":
            sub.status = "rejected"
            sub.status_reason = (
                f"single_pass_generation_failed: batch {row.prescreen_index} "
                f"column {result['column_id']}: {result['error'] or 'invalid pack'}"
            )[:1000]
            sub.updated_at = now
            await restore_superseded(session, sub, now=now)


async def record_prescreen_fault(
    session: AsyncSession, payload: GeneratorScorerFault, *, now: datetime
) -> GeneratorPrescreen:
    """Apply a scorer fault to a batch's current lease (caller commits): a
    request the scorer cannot serve voids it; a sandbox fault releases it."""
    if payload.round_index is None:
        raise RoundResultRejected("pre-screen fault names no batch")
    row = await get_prescreen(session, payload.round_index, for_update=True)
    if row is None:
        raise RoundResultRejected("pre-screen not found")
    if row.lease_id != payload.lease_id or row.status not in ("generating", "scoring"):
        raise RoundResultRejected(f"pre-screen is {row.status}; lease is not current")
    if payload.error_kind == "unsupported_request":
        await _void_for_scorer_fault(
            session,
            row,
            kind=payload.error_kind,
            detail=payload.detail,
            scorer_version=payload.scorer_version,
            now=now,
        )
    else:
        generation = dict(row.generation or {})
        faults = list(generation.get("scorer_faults") or [])[-4:]
        faults.append(
            {
                "error_kind": payload.error_kind,
                "detail": payload.detail[:500],
                "scorer_version": payload.scorer_version,
                "at": now.isoformat(),
            }
        )
        generation["scorer_faults"] = faults
        row.generation = generation
        row.lease_id = None
        row.lease_expires_at = None
    await session.flush()
    return row


async def _drop_ineligible(
    session: AsyncSession, row: GeneratorPrescreen, *, now: datetime
) -> dict[str, str]:
    """Drop seated panel agents that can no longer run (banned or held since
    the batch opened; caller commits), as a round does. A dropped agent keeps
    its slot, marked with why and when, its live lease is expired, and it is
    never leased or scored in this batch again. In a single pass an agent
    whose runs keep failing loses its seat too."""
    if row.status != "running":
        return {}
    # Canonical text, so a slot stored in another text form still matches.
    seated = sorted({str(UUID(slot["agent_id"])) for slot in seated_panel(row)})
    blocked = await panel_ineligibility(session, seated)
    if row.kind == KIND_SINGLE_PASS:
        blocked = {**await failed_run_agents(session, row, now=now), **blocked}
    if not blocked:
        return {}
    row.panel = [
        {
            **slot,
            "dropped_reason": blocked[str(UUID(slot["agent_id"]))],
            "dropped_at": now.isoformat(),
        }
        if str(UUID(slot["agent_id"])) in blocked and not slot.get("dropped_reason")
        else slot
        for slot in row.panel
    ]
    await expire_prescreen_tickets(
        session,
        row,
        now=now,
        detail="panel agent dropped: no longer eligible",
        agent_ids={UUID(agent_id) for agent_id in blocked},
    )
    return blocked


async def close_prescreen_if_reported(
    session: AsyncSession, row: GeneratorPrescreen, *, now: datetime
) -> bool:
    """Settle a running batch, as ``generator_rounds.close_round`` does.

    Panel agents that became ineligible are dropped first, so their results
    never reach the matrix. With fewer than the batch's scoring ``min_panel``
    still seated the batch is void; once every seated agent reported it moves
    to scoring, closing any panel lease still open (a run of an agent that a
    later run replaced). True once the batch left ``running``."""
    if row.status != "running":
        return False
    await _drop_ineligible(session, row, now=now)
    settings = await batch_settings(session, row)
    if row.kind == KIND_SINGLE_PASS:
        await refill_panel(session, row, settings)
        if len(seated_panel(row)) < full_panel_size(settings):
            # A short panel is on another scale. Another owner may become
            # runnable before the batch expires, while it may lease more runs.
            return await _void_if_runs_exhausted(session, row, settings, now=now)
    seated = seated_panel(row)
    if len(seated) < int(prescreen_score_params(settings)["min_panel"]):
        await void_prescreen(
            session, row, "too few eligible panel agents remain", now=now
        )
        return True
    reported = set(
        await session.scalars(
            select(GeneratorPrescreenResult.agent_id).where(
                GeneratorPrescreenResult.prescreen_index == row.prescreen_index
            )
        )
    )
    # A panel slot stores its agent id as text; compare as UUIDs.
    if not all(UUID(slot["agent_id"]) in reported for slot in seated):
        return row.kind == KIND_SINGLE_PASS and await _void_if_runs_exhausted(
            session, row, settings, now=now
        )
    await expire_prescreen_tickets(
        session, row, now=now, detail="pre-screen closed: every panel agent reported"
    )
    row.status = "scoring"
    row.lease_id = None
    row.lease_expires_at = None
    await session.flush()
    return True


async def _void_if_runs_exhausted(
    session: AsyncSession,
    row: GeneratorPrescreen,
    settings: GeneratorCompetitionSettings,
    *,
    now: datetime,
) -> bool:
    """Void a single pass that is not complete, may lease no more runs and has
    none live: waiting for it to expire would only block the next batch."""
    if await runs_left(session, row, settings) > 0:
        return False
    live = await session.scalar(
        select(func.count())
        .select_from(GeneratorPrescreenAttempt)
        .where(
            GeneratorPrescreenAttempt.prescreen_index == row.prescreen_index,
            GeneratorPrescreenAttempt.status == "leased",
            GeneratorPrescreenAttempt.ticket_deadline > now,
        )
    )
    if live:
        return False
    await void_prescreen(session, row, "infra: too many panel runs failed", now=now)
    return True


async def drop_ineligible_prescreen_agents(
    session: AsyncSession, row: GeneratorPrescreen, *, now: datetime
) -> list[str]:
    """Drop a running batch's panel agents that became ineligible, then void
    it or send it to scoring as :func:`close_prescreen_if_reported` decides
    (``generator_rounds.drop_ineligible_panel_agents``'s twin). Returns one
    note per change."""
    dropped = await _drop_ineligible(session, row, now=now)
    if not dropped and row.kind != KIND_SINGLE_PASS:
        return []
    notes = [
        f"prescreen {row.prescreen_index}: dropped panel agent {agent_id} ({reason})"
        for agent_id, reason in dropped.items()
    ]
    if await close_prescreen_if_reported(session, row, now=now):
        notes.append(f"prescreen {row.prescreen_index}: {row.status} after panel drops")
    return notes


async def record_prescreen_score(
    session: AsyncSession, payload: GeneratorRoundScoreResult, *, now: datetime
) -> GeneratorPrescreen:
    """Keep a scored batch's column scores (caller commits).

    Each column's pack score becomes its generator's ``prescreen_score``. No
    case verdict is stored: a pre-screen never claims a fingerprint or feeds
    promotion candidates, and its agent standings are discarded.
    """
    row = _check_lease(
        await get_prescreen(session, payload.round_index, for_update=True),
        payload.lease_id,
        "scoring",
    )
    frozen = {column["column_id"]: column for column in row.columns}
    if {c.column_id for c in payload.score.columns} != set(row.column_cases or {}):
        raise RoundResultRejected("score columns do not match the generated columns")
    for column_score in payload.score.columns:
        column = frozen[column_score.column_id]
        sub = await session.get(
            GeneratorSubmission, UUID(column["submission_id"]), with_for_update=True
        )
        if sub is None:
            continue
        if row.kind == KIND_SINGLE_PASS:
            # A case too few agents answered leaves the pack unmeasured, not
            # at zero; _finish_prescreen returns its generator to the queue.
            if (
                sub.single_pass_index == row.prescreen_index
                and column_score.pack.status == "scored"
            ):
                sub.single_pass_score = column_score.pack.score
        elif sub.prescreen_index == row.prescreen_index:
            sub.prescreen_score = column_score.pack.score
            sub.updated_at = now
    row.score = payload.score.model_dump(mode="json")
    await _finish_prescreen(
        session, row, scorer_version=payload.scorer_version, now=now
    )
    return row


async def _finish_prescreen(
    session: AsyncSession,
    row: GeneratorPrescreen,
    *,
    scorer_version: str,
    now: datetime,
) -> None:
    """Close a batch as scored. A column that produced no valid pack on its
    seed scores zero here, once the batch is known to finish: a void batch
    keeps no score (:func:`void_prescreen`). In a single pass it gets no score:
    it was rejected, or waits for a pass that counts (``requeue_failed``)."""
    generated = row.column_cases or {}
    failed = [c for c in row.columns if c["column_id"] not in generated]
    for column in failed if row.kind == KIND_PRESCREEN else ():
        sub = await session.get(
            GeneratorSubmission, UUID(column["submission_id"]), with_for_update=True
        )
        if sub is not None and sub.prescreen_index == row.prescreen_index:
            sub.prescreen_score = 0.0
            sub.updated_at = now
    row.scorer_version = scorer_version
    row.status = "scored"
    row.closed_at = now
    row.lease_id = None
    row.lease_expires_at = None
    await session.flush()
    if row.kind == KIND_SINGLE_PASS:
        await release_unmeasured(
            session,
            row,
            settings=await batch_settings(session, row),
            now=now,
            failed=[UUID(column["submission_id"]) for column in failed],
        )
        # Whether scores may be written is the live switch, not the batch's.
        live = (await load_settings(session)).settings
        await settle_scores(
            session, live, floor=await discrimination_floor(session), now=now
        )
        await apply_scores(session, live, now=now)
        await session.flush()


# --- validator panel runs ---------------------------------------------------
#
# Validators run a batch's panel through the round job protocol unchanged:
# ``generator_round`` tickets, the round dataset mode and the signed round
# score and fail requests, with the batch's index in ``round_index``. The
# round lane routes such an index here. A batch is leased after the running
# round's panel and oracle runs, so it never takes a slot a round needs.


async def running_prescreen(
    session: AsyncSession,
    *,
    for_update: bool = False,
    kinds: tuple[str, ...] = (KIND_PRESCREEN, KIND_SINGLE_PASS),
) -> GeneratorPrescreen | None:
    stmt = (
        select(GeneratorPrescreen)
        .where(
            GeneratorPrescreen.status == "running", GeneratorPrescreen.kind.in_(kinds)
        )
        .order_by(GeneratorPrescreen.prescreen_index)
        .limit(1)
    )
    if for_update:
        stmt = stmt.with_for_update()
    return await session.scalar(stmt)


async def prescreen_for_dataset(
    session: AsyncSession, dataset_sha256: str
) -> GeneratorPrescreen | None:
    return await session.scalar(
        select(GeneratorPrescreen).where(
            GeneratorPrescreen.dataset_sha256 == dataset_sha256
        )
    )


def prescreen_case_ids(row: GeneratorPrescreen) -> list[str]:
    return [
        ref["case_id"] for refs in (row.column_cases or {}).values() for ref in refs
    ]


async def pending_prescreen_agents(
    session: AsyncSession, row: GeneratorPrescreen, *, now: datetime
) -> list[UUID]:
    """Seated panel agents with no accepted result and no live lease, in panel
    order. None once a single pass has leased all the runs it may."""
    if (
        row.kind == KIND_SINGLE_PASS
        and await runs_left(session, row, await batch_settings(session, row)) <= 0
    ):
        return []
    done = set(
        await session.scalars(
            select(GeneratorPrescreenResult.agent_id).where(
                GeneratorPrescreenResult.prescreen_index == row.prescreen_index
            )
        )
    )
    live = set(
        await session.scalars(
            select(GeneratorPrescreenAttempt.agent_id)
            .join(
                ValidatorTicket,
                (ValidatorTicket.agent_id == GeneratorPrescreenAttempt.agent_id)
                & (
                    ValidatorTicket.validator_hotkey
                    == GeneratorPrescreenAttempt.validator_hotkey
                )
                & (
                    ValidatorTicket.deadline
                    == GeneratorPrescreenAttempt.ticket_deadline
                ),
            )
            .where(
                GeneratorPrescreenAttempt.prescreen_index == row.prescreen_index,
                GeneratorPrescreenAttempt.status == "leased",
                ValidatorTicket.status == TicketStatus.ISSUED,
                ValidatorTicket.purpose == TicketPurpose.GENERATOR_ROUND,
                ValidatorTicket.deadline > now,
            )
        )
    )
    return [
        UUID(slot["agent_id"])
        for slot in seated_panel(row)
        if UUID(slot["agent_id"]) not in done and UUID(slot["agent_id"]) not in live
    ]


def validate_prescreen_results(
    row: GeneratorPrescreen, results: list[GeneratorRoundCaseResult]
) -> None:
    got = [r.case_id for r in results]
    if len(got) != len(set(got)):
        raise RoundSubmissionRejected("pre-screen results repeat a case")
    if set(got) != set(prescreen_case_ids(row)):
        raise RoundSubmissionRejected(
            "pre-screen results must cover exactly the batch dataset's cases"
        )


async def record_prescreen_result(
    session: AsyncSession,
    row: GeneratorPrescreen,
    *,
    agent_id: UUID,
    validator_hotkey: str,
    ticket_deadline: datetime,
    run_id: str,
    results: list[GeneratorRoundCaseResult],
    signature: str,
    now: datetime,
) -> RunOutcome:
    """Store one agent's results; ``duplicate`` when the agent already reported.
    Moves the batch to scoring once every panel agent reported. A single pass
    also refuses a run that answered too few cases (``refused``): it keeps the
    failed attempt, stores no result, and leases the agent again."""
    existing = await session.get(
        GeneratorPrescreenResult, (row.prescreen_index, agent_id)
    )
    attempt = await session.get(
        GeneratorPrescreenAttempt,
        (row.prescreen_index, agent_id, validator_hotkey, ticket_deadline),
    )
    if attempt is not None:
        attempt.status = "completed"
        attempt.finished_at = now
    if existing is not None:
        return "duplicate"
    answered = sum(1 for r in results if not r.fault)
    if row.kind == KIND_SINGLE_PASS and answered < MIN_ANSWERED_SHARE * len(results):
        if attempt is not None:
            attempt.status = "failed"
            attempt.detail = f"answered only {answered} of {len(results)} cases"
        await session.flush()
        await close_prescreen_if_reported(session, row, now=now)
        return "refused"
    session.add(
        GeneratorPrescreenResult(
            prescreen_index=row.prescreen_index,
            agent_id=agent_id,
            validator_hotkey=validator_hotkey,
            ticket_deadline=ticket_deadline,
            run_id=run_id,
            results=[r.model_dump(mode="json") for r in results],
            answered=answered,
            faulted=len(results) - answered,
            signature=signature,
            recorded_at=now,
        )
    )
    await session.flush()
    await close_prescreen_if_reported(session, row, now=now)
    return "accepted"
