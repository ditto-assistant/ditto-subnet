"""Generator frontier cases: oracle attestations and sampled operator audits.

A case no two independent panel owners solve is ``unsolved``: it earns
nothing and the column pays the squared unsolved penalty. Solving proves a
case valid, but failing it does not prove it broken, so a generator whose
valid cases beat every agent used to score 0. The frontier lane gives such a
case a second witness (``research/dittobench-datagen/docs/
generator-competition.md``, "Frontier cases"):

1. **Score.** A round scores exactly as before. If frontier scoring is on
   (``frontier_weight > 0`` and ``frontier_oracle_agent_id`` set) and a miner
   column has unsolved cases, :func:`begin_frontier` records them as the
   round's frontier candidates (``generator_rounds.frontier``).
2. **Oracle.** A validator whose scorer runs ``generator-frontier-oracle-v1``
   leases one oracle run of the configured reference agent on the candidates
   (``endpoints/validator_generator_round.py``). Each case is answered from
   only its bounded ``challenge.OracleContext`` and graded like a panel case.
   A case the oracle passes (score >= ``solve_threshold``, not faulted) is
   attested.
3. **Audit.** For each column with attested cases, Platform draws
   :func:`frontier_audit_sample` (``challenge.FrontierAuditSample``) from the
   secret round seed, so a generator cannot tell which cases are read and
   Platform cannot grind the choice. Operators rule each audit in Backroom; an
   invalid case voids every attestation on the column.
4. **Settle.** Once every audit is ruled, or ``frontier_audit_grace_hours``
   pass, :func:`settle_frontier` applies :func:`apply_frontier` to the stored
   verdicts: attested unsolved cases become ``frontier``, and the column
   score, verdict rows, and the generator's ``round_score`` are rewritten.
   The pre-frontier column scores stay on the round. Rounds whose oracle
   times out or exhausts its attempts, whose oracle credits zero cases across
   every column, or whose audit stage was skipped are held for operator action
   (:func:`frontier_hold_reason`) instead of auto-settling to zero.

**Escalation** (``frontier_escalation_agent_id``, off by default). A case the
panel and the oracle both fail stays unsolved, so a hard but valid case
scores like a broken one. With escalation on, the oracle's report does not
open the audits yet: :func:`select_escalation` takes a capped sample of the
oracle-failed candidates (at most ``frontier_escalation_max_cases_per_column``
per column and ``frontier_escalation_max_cases`` per round, lowest
``sha256(domain ‖ round_seed ‖ column ‖ case)`` first, so the secret round
seed decides and a generator cannot), skipping every column whose oracle
failures exceed ``frontier_escalation_max_failed_fraction`` of its cases (a
column that mostly beats the oracle looks broken, not hard). The lane stays
``oracle_pending`` in its ``escalation`` phase while one lease runs the
stronger escalation agent on exactly those cases, on the same bounded
contexts and dataset mode. A case it passes at
``frontier_escalation_solve_threshold`` (default 1.0, a full answer) joins the
round's attestations, and the audits open over every attested case, so an
escalated case is audited and credited exactly like an oracle pass. An
escalation that never reports (timeout or attempt cap) only adds nothing:
the oracle's own attestations still go to audit.

Until a round settles it pays its unattested score, so frontier credit never
reaches the ledger before its audit. :func:`apply_frontier` and
:func:`frontier_audit_sample` port the Go contract and replay its golden
vectors (``challenge/testdata/frontier_vectors.json`` and
``round_vectors.json``), so a settled score is exactly what
``challenge.ScoreCases`` gives with the attestations.
"""

from __future__ import annotations

import copy
import hashlib
import json
import logging
from collections.abc import Callable, Iterable, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer

from ditto.api_models.benchmark_contract import benchmark_contract
from ditto.api_models.generator import (
    FRONTIER_ORACLE_MIN_BENCH_VERSION,
    GeneratorCompetitionSettings,
)
from ditto.api_models.generator_round_validator import (
    LEGACY_ROUND_BENCH_VERSION,
    GeneratorRoundCaseResult,
)
from ditto.api_models.generator_rounds import (
    DEFAULT_FRONTIER_RESELECT_DATASETS,
    FrontierAffectedReason,
    FrontierReselectDisposition,
    GeneratorFrontierAffectedDatasetView,
    GeneratorFrontierAffectedReport,
    GeneratorFrontierAuditView,
    GeneratorFrontierCaseView,
    GeneratorFrontierEscalationView,
    GeneratorFrontierMemoryPair,
    GeneratorFrontierOracleView,
    GeneratorFrontierView,
)
from ditto.api_models.ticket_status import TicketPurpose, TicketStatus
from ditto.api_models.validator_capabilities import ValidatorCapabilities
from ditto.db.models import (
    Agent,
    GeneratorOperatorAction,
    GeneratorRound,
    GeneratorRoundAttempt,
    GeneratorRoundCaseVerdict,
    GeneratorSubmission,
    InferenceGrant,
    ValidatorHeartbeat,
    ValidatorTicket,
)
from ditto.db.queries.canonical_outage_voids import GrantOutage, grant_outage

logger = logging.getLogger(__name__)

FRONTIER_AUDIT_DOMAIN = b"dittobench-frontier-audit/v1"
FRONTIER_ESCALATION_DOMAIN = b"dittobench-frontier-escalation/v1"
FRONTIER_DOCUMENT_VERSION = 1
# Oracle leases a round issues before holding the frontier lane for operator
# action (or, in the escalation phase, falling back to auditing the oracle's
# own attestations), so a broken oracle cannot retry indefinitely. A lease
# still running is always allowed to finish (its ticket TTL bounds it), so the
# last attempt can still deliver.
MAX_ORACLE_ATTEMPTS = 4
ORACLE_SCREENED_IMAGE_UNAVAILABLE = "oracle screened image unavailable"
# Share of an oracle (or escalation) run's chat calls that may fail upstream
# before its answers are refused as an infrastructure failure. A harness whose
# model calls are refused (context overflow, provider 400, timeout) still
# answers /run, so every case it could not reason about grades as an honest
# 0.0 and the round would settle with no attestations, as if the oracle had
# tried and failed. SN-496: in rounds 26139-26161 every all-zero oracle run
# had 73-97% of its chat calls fail upstream; every run that attested had at
# most 27%.
ORACLE_MAX_FAILED_CHAT_FRACTION = 0.5
# Fewer failed calls than this never refuse a run that also got answers: one or
# two transient failures are not an outage. The established outage gate uses
# the same floor (``confirmation_score_voids.MIN_OUTAGE_FAILED_CALLS``). A run
# whose every chat call failed is refused at any count, because no model
# answered any case. Every blind run in SN-496 had at least 36 failed calls.
MIN_ORACLE_FAILED_CALLS = 5

STATE_ORACLE_PENDING = "oracle_pending"
STATE_AUDIT_PENDING = "audit_pending"
STATE_SETTLED = "settled"

# Phases of an ``oracle_pending`` lane: the oracle's run, then (with
# escalation on and oracle-failed cases selected) the escalation agent's run.
PHASE_ORACLE = "oracle"
PHASE_ESCALATION = "escalation"

AUDIT_PENDING = "pending"
AUDIT_PASSED = "passed"
AUDIT_FAILED = "failed"

CASE_UNSOLVED = "unsolved"
CASE_FRONTIER = "frontier"
CASE_DISCRIMINATING = "discriminating"


# Neither scan reads a round's dataset, case refs, or generation log.
_SCAN_DEFERRED = (
    defer(GeneratorRound.dataset_bytes, raiseload=True),
    defer(GeneratorRound.column_cases, raiseload=True),
    defer(GeneratorRound.generation, raiseload=True),
)


def _open_frontier(state: str | None = None) -> Any:
    column = GeneratorRound.frontier["state"].as_string()
    return column == state if state is not None else column != STATE_SETTLED


class FrontierRejected(ValueError):
    """A frontier write that does not match the round's frontier state."""


def _iso(value: datetime) -> str:
    return value.astimezone(UTC).isoformat()


def _parse(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value else None


# --- contract ports ---------------------------------------------------------


def frontier_audit_sample(
    round_seed: str, column_id: str, case_ids: Iterable[str], n: int
) -> list[str]:
    """The ``n`` distinct case ids with the lowest
    ``sha256(domain ‖ 0 ‖ round_seed ‖ 0 ‖ column_id ‖ 0 ‖ case_id)``, lowest
    first (``challenge.FrontierAuditSample``)."""
    if n <= 0:
        return []
    keyed: dict[str, str] = {}
    for case_id in case_ids:
        if case_id in keyed:
            continue
        keyed[case_id] = hashlib.sha256(
            FRONTIER_AUDIT_DOMAIN
            + b"\x00"
            + round_seed.encode()
            + b"\x00"
            + column_id.encode()
            + b"\x00"
            + case_id.encode()
        ).hexdigest()
    return [case_id for case_id, _ in sorted(keyed.items(), key=lambda kv: kv[1])][:n]


def _escalation_key(round_seed: str, case_id: str) -> str:
    column_id, _, local = case_id.partition("/")
    return hashlib.sha256(
        FRONTIER_ESCALATION_DOMAIN
        + b"\x00"
        + round_seed.encode()
        + b"\x00"
        + column_id.encode()
        + b"\x00"
        + local.encode()
    ).hexdigest()


def select_escalation(
    *,
    round_seed: str,
    failed: Sequence[str],
    column_sizes: dict[str, int],
    max_cases: int,
    max_cases_per_column: int,
    max_failed_fraction: float,
) -> tuple[list[str], dict[str, str]]:
    """The oracle-failed round case ids the escalation agent re-checks, and
    the columns skipped with their reason.

    ``failed`` are round case ids (``column/case``) the oracle answered and
    failed (never faulted ones); ``column_sizes`` is each column's scored,
    non-duplicate case count. A column whose failures exceed
    ``max_failed_fraction`` of its cases is skipped whole, so a pack flooded
    with unsolvable cases buys no escalation. From each remaining column the
    ``max_cases_per_column`` cases with the lowest
    ``sha256(domain ‖ 0 ‖ round_seed ‖ 0 ‖ column ‖ 0 ‖ case)`` are taken, then
    the ``max_cases`` lowest of those across the round. The round seed is
    secret until reveal, so a generator cannot steer which cases are picked,
    and the result is returned in key order (deterministic)."""
    by_column: dict[str, list[str]] = {}
    for case_id in dict.fromkeys(failed):
        by_column.setdefault(case_id.split("/", 1)[0], []).append(case_id)
    skipped: dict[str, str] = {}
    pool: list[tuple[str, str]] = []
    for column_id in sorted(by_column):
        case_ids = by_column[column_id]
        size = column_sizes.get(column_id, 0)
        if size <= 0:
            skipped[column_id] = "column has no scored cases"
            continue
        share = len(case_ids) / size
        if share > max_failed_fraction:
            skipped[column_id] = (
                f"oracle failed {len(case_ids)}/{size} cases "
                f"({share:.0%} > {max_failed_fraction:.0%})"
            )
            continue
        keyed = sorted((_escalation_key(round_seed, c), c) for c in case_ids)
        pool.extend(keyed[: max(0, max_cases_per_column)])
    pool.sort()
    return [case_id for _, case_id in pool[: max(0, max_cases)]], skipped


def apply_frontier(
    pack: dict[str, Any],
    attested: Iterable[tuple[str, str]],
    params: dict[str, Any],
) -> dict[str, Any]:
    """The pack score ``challenge.ScoreCases`` gives with ``attested`` as its
    ``FrontierCases``, from the score it gave without them.

    ``attested`` names each case as ``(case_id, fingerprint)``, as the Go
    contract does: an attestation applies only to the exact case content it
    was earned on, never to a different case that reuses its id.

    Frontier status only rewrites ``unsolved`` verdicts, and every input it
    reads (mean score, champion failure) is on the stored verdict, so the
    attested score is a pure post-pass. Floats are summed in case order with
    the same operations as the Go contract, so the result is bit-identical
    (``challenge/testdata/frontier_vectors.json``). A pack with an
    insufficient panel, or ``frontier_weight`` 0, is returned unchanged.
    """
    weight = float(params.get("frontier_weight") or 0.0)
    out = copy.deepcopy(pack)
    if out.get("status") != "scored" or weight <= 0:
        return out
    wanted = set(attested)
    bonus = float(params["champion_bonus"])
    cases: list[dict[str, Any]] = out["cases"]
    for case in cases:
        if (
            case["status"] != CASE_UNSOLVED
            or (
                case["case_id"],
                case["fingerprint"],
            )
            not in wanted
        ):
            continue
        credit = 1 - float(case["mean_score"])
        if case.get("champion_failed"):
            credit *= 1 + bonus
        credit *= weight
        case["status"] = CASE_FRONTIER
        case["credit"] = credit
    raw_credit = 0.0
    unsolved = frontier = 0
    for case in cases:
        if case["status"] in (CASE_DISCRIMINATING, CASE_FRONTIER):
            raw_credit += float(case["credit"])
        if case["status"] == CASE_UNSOLVED:
            unsolved += 1
        elif case["status"] == CASE_FRONTIER:
            frontier += 1
    out["raw_credit"] = raw_credit
    out["unsolved"] = unsolved
    if frontier:
        out["frontier"] = frontier
    else:
        out.pop("frontier", None)
    considered = len(cases) - int(out.get("duplicate") or 0)
    if considered > 0:
        out["unsolved_rate"] = unsolved / considered
    denom = max(len(cases), int(params["target_cases"]))
    solvable = 1 - float(out["unsolved_rate"])
    score = raw_credit / ((1 + bonus) * denom) * solvable * solvable
    out["score"] = min(score, 1.0)
    return out


# --- lifecycle --------------------------------------------------------------


def frontier_candidates(row: GeneratorRound) -> list[str]:
    """The round case ids the panel left unsolved on miner columns, in column
    then case order. The public default generator is owned by nobody and
    never paid, so its cases are never sent to the oracle."""
    miner_columns = {
        column["column_id"]
        for column in row.columns or ()
        if not column.get("public_default")
    }
    out: list[str] = []
    for column in (row.score or {}).get("columns", ()):
        pack = column["pack"]
        if column["column_id"] not in miner_columns or pack.get("status") != "scored":
            continue
        out.extend(
            case["case_id"]
            for case in pack.get("cases", ())
            if case["status"] == CASE_UNSOLVED
        )
    return out


def begin_frontier(
    row: GeneratorRound, settings: GeneratorCompetitionSettings, *, now: datetime
) -> bool:
    """Open the frontier lane on a just-scored round, if it has candidates.

    The policy is frozen from the round's own settings revision, so a later
    settings write never changes how an open round settles."""
    if not settings.frontier_enabled or row.frontier is not None:
        return False
    candidates = frontier_candidates(row)
    if not candidates:
        return False
    row.frontier = {
        "version": FRONTIER_DOCUMENT_VERSION,
        "state": STATE_ORACLE_PENDING,
        "oracle_agent_id": str(settings.frontier_oracle_agent_id),
        "frontier_weight": settings.frontier_weight,
        "audit_cases": settings.frontier_audit_cases,
        "audit_grace_hours": settings.frontier_audit_grace_hours,
        "oracle_timeout_hours": settings.frontier_oracle_timeout_hours,
        # None runs the oracle on the bench contract's harness model.
        "oracle_model": settings.frontier_oracle_model,
        "solve_threshold": settings.solve_threshold,
        "candidates": candidates,
        "created_at": _iso(now),
        "oracle_attempts": 0,
        "oracle": None,
        "attested": {},
        "audits": {},
        "phase": PHASE_ORACLE,
        # Frozen like the rest of the policy; None runs no escalation.
        "escalation_policy": (
            {
                "agent_id": str(settings.frontier_escalation_agent_id),
                "solve_threshold": settings.frontier_escalation_solve_threshold,
                "max_cases": settings.frontier_escalation_max_cases,
                "max_cases_per_column": (
                    settings.frontier_escalation_max_cases_per_column
                ),
                "max_failed_fraction": settings.frontier_escalation_max_failed_fraction,
            }
            if settings.frontier_escalation_enabled
            else None
        ),
        "escalation": None,
    }
    return True


def in_escalation(frontier: dict[str, Any] | None) -> bool:
    """The lane is waiting on its escalation run, not the oracle's."""
    frontier = frontier or {}
    return (
        frontier.get("state") == STATE_ORACLE_PENDING
        and frontier.get("phase") == PHASE_ESCALATION
        and bool(frontier.get("escalation"))
    )


def oracle_run_agent(frontier: dict[str, Any]) -> str:
    """The agent the lane's open run leases: the oracle, or in the
    escalation phase the escalation agent."""
    if in_escalation(frontier):
        return str(frontier["escalation"]["agent_id"])
    return str(frontier["oracle_agent_id"])


def oracle_run_cases(frontier: dict[str, Any]) -> list[str]:
    """The round case ids the lane's open run answers: every candidate, or in
    the escalation phase only the selected oracle-failed cases."""
    if in_escalation(frontier):
        return list(frontier["escalation"]["selected"])
    return list(frontier.get("candidates") or ())


def oracle_run_model(
    frontier: dict[str, Any] | None, *, bench_version: int
) -> str | None:
    """The model the lane's open run (oracle or escalation) answers on: the
    round's frozen ``frontier_oracle_model``, or None for the bench
    contract's harness model. A lane that predates the field, or a round below
    bench v9 (where the scorer pins no oracle route), keeps the contract
    model."""
    model = (frontier or {}).get("oracle_model")
    if not model or bench_version < FRONTIER_ORACLE_MIN_BENCH_VERSION:
        return None
    return str(model)


def has_complete_screened_image(agent: Agent) -> bool:
    """Whether ``agent`` has every verified screened-image column populated."""
    return (
        agent.screened_image_sha256 is not None
        and agent.screened_image_size_bytes is not None
        and agent.screened_image_id is not None
        and agent.screened_image_ref is not None
        and agent.screened_image_upload_id is not None
        and agent.screened_image_verified_at is not None
    )


def oracle_screened_image_refusal(
    agent: Agent | None,
    *,
    bench_version: int,
    agent_id: UUID | None = None,
    label: str = "oracle agent",
) -> str | None:
    """Why ``agent`` cannot run an oracle or escalation job under
    ``bench_version``'s screened-image contract, or None when eligible."""
    contract = benchmark_contract(bench_version)
    if not contract.requires_screened_image:
        return None
    ident = agent.agent_id if agent is not None else agent_id
    if agent is None:
        return f"{label} {ident} not found"
    if not has_complete_screened_image(agent):
        return (
            f"{label} {agent.agent_id} lacks a complete verified screened "
            f"image required by bench v{bench_version}"
        )
    if agent.screening_policy_version < contract.minimum_screening_policy_version:
        return (
            f"{label} {agent.agent_id} screening policy "
            f"v{agent.screening_policy_version} is below bench v{bench_version} "
            f"minimum v{contract.minimum_screening_policy_version}"
        )
    return None


async def oracle_agent_image_refusal(
    session: AsyncSession, row: GeneratorRound
) -> str | None:
    """Why ``row``'s currently targeted oracle or escalation agent cannot
    satisfy the round's screened-image contract, or None."""
    frontier = row.frontier or {}
    if frontier.get("state") != STATE_ORACLE_PENDING:
        return None
    bench_version = (
        LEGACY_ROUND_BENCH_VERSION
        if row.bench_version is None
        else int(row.bench_version)
    )
    if not benchmark_contract(bench_version).requires_screened_image:
        return None
    raw_agent_id = oracle_run_agent(frontier)
    try:
        agent_id = UUID(raw_agent_id)
    except ValueError:
        return f"oracle agent id {raw_agent_id!r} is invalid"
    agent = await session.get(Agent, agent_id)
    label = "escalation agent" if in_escalation(frontier) else "oracle agent"
    return oracle_screened_image_refusal(
        agent, bench_version=bench_version, agent_id=agent_id, label=label
    )


def oracle_model_capable(heartbeat: ValidatorHeartbeat | None, model: str) -> bool:
    """The validator's scorer lets an oracle run answer on ``model``
    (its ``generator-frontier-oracle-model:<model>`` feature)."""
    if heartbeat is None:
        return False
    try:
        capabilities = ValidatorCapabilities.model_validate(heartbeat.capabilities)
    except ValidationError:
        return False
    scorer = capabilities.scorer_benchmarks
    return bool(
        scorer is not None
        and scorer.generator_frontier_oracle_models is not None
        and model in scorer.generator_frontier_oracle_models
    )


def oracle_capable(heartbeat: ValidatorHeartbeat | None) -> bool:
    """The validator's scorer runs the frontier oracle mode on oracle contract
    v2: the oracle seeds the column's whole memory, exactly what the panel
    saw. A scorer still on the retired v1 window (a per-case context a
    generator could reimplement and steer, round 26244) is never leased an
    oracle or escalation job. The round column capacity check (version,
    freshness, inference) is applied separately."""
    if heartbeat is None:
        return False
    try:
        capabilities = ValidatorCapabilities.model_validate(heartbeat.capabilities)
    except ValidationError:
        return False
    scorer = capabilities.scorer_benchmarks
    return bool(
        scorer is not None
        and scorer.status == "fresh_verified"
        and scorer.generator_rounds
        and scorer.generator_frontier_oracle
        and scorer.generator_frontier_oracle_full_memory
    )


async def live_oracle_lease(
    session: AsyncSession, row: GeneratorRound, *, now: datetime
) -> GeneratorRoundAttempt | None:
    """The round's oracle lease that is still open, if any."""
    return await session.scalar(
        select(GeneratorRoundAttempt)
        .join(
            ValidatorTicket,
            (ValidatorTicket.agent_id == GeneratorRoundAttempt.agent_id)
            & (
                ValidatorTicket.validator_hotkey
                == GeneratorRoundAttempt.validator_hotkey
            )
            & (ValidatorTicket.deadline == GeneratorRoundAttempt.ticket_deadline),
        )
        .where(
            GeneratorRoundAttempt.round_index == row.round_index,
            GeneratorRoundAttempt.kind == "oracle",
            GeneratorRoundAttempt.status == "leased",
            ValidatorTicket.status == TicketStatus.ISSUED,
            ValidatorTicket.purpose == TicketPurpose.GENERATOR_ROUND,
            ValidatorTicket.deadline > now,
        )
        .limit(1)
    )


async def lock_oracle_tickets(
    session: AsyncSession, round_index: int
) -> list[ValidatorTicket]:
    """Lock the tickets of a round's open oracle attempts, before its round.

    A result submission locks its ticket and then its round. A writer that
    may expire an oracle lease (an operator settle) must take the same locks
    in the same order, ticket first, or the two can deadlock."""
    return list(
        await session.scalars(
            select(ValidatorTicket)
            .join(
                GeneratorRoundAttempt,
                (GeneratorRoundAttempt.agent_id == ValidatorTicket.agent_id)
                & (
                    GeneratorRoundAttempt.validator_hotkey
                    == ValidatorTicket.validator_hotkey
                )
                & (GeneratorRoundAttempt.ticket_deadline == ValidatorTicket.deadline),
            )
            .where(
                GeneratorRoundAttempt.round_index == round_index,
                GeneratorRoundAttempt.kind == "oracle",
                GeneratorRoundAttempt.status == "leased",
                ValidatorTicket.purpose == TicketPurpose.GENERATOR_ROUND,
                ValidatorTicket.status == TicketStatus.ISSUED,
            )
            .order_by(ValidatorTicket.validator_hotkey, ValidatorTicket.deadline)
            .with_for_update(of=ValidatorTicket)
        )
    )


async def close_stale_oracle_attempts(
    session: AsyncSession, row: GeneratorRound, *, now: datetime
) -> None:
    """Close oracle attempts still marked leased whose ticket is no longer
    live (it expired without results). Call only with no live oracle lease:
    a scored round never runs the round-close sweep that closes them."""
    await session.execute(
        update(GeneratorRoundAttempt)
        .where(
            GeneratorRoundAttempt.round_index == row.round_index,
            GeneratorRoundAttempt.kind == "oracle",
            GeneratorRoundAttempt.status == "leased",
        )
        .values(status="failed", detail="oracle lease expired", finished_at=now)
    )


async def oracle_round(
    session: AsyncSession,
    *,
    now: datetime,
    runnable: Callable[[GeneratorRound], bool] = lambda _row: True,
) -> GeneratorRound | None:
    """The oldest scored round waiting on an oracle run that this validator
    can run (``runnable``) and that has no open lease, locked for the caller.

    ``runnable`` is the caller's compatibility test (the round's frozen bench
    version and largest column against this validator's scorer). It is
    applied before anything is locked, so an older round this validator
    cannot run neither hides younger rounds it can, nor is held from the
    validators that can run it.

    Candidates are read unlocked and only the chosen round is locked: a
    result submission locks its ticket and then its round, so locking every
    pending round here (before the lease locks tickets) could deadlock with
    it. A round whose oracle timed out, exhausted its attempts, or lacks a
    contract-compliant screened image is left held for operator action rather
    than leased again."""
    candidates = list(
        await session.scalars(
            select(GeneratorRound)
            .options(*_SCAN_DEFERRED)
            .where(
                GeneratorRound.status == "scored",
                _open_frontier(STATE_ORACLE_PENDING),
                GeneratorRound.dataset_sha256.is_not(None),
            )
            .order_by(GeneratorRound.round_index)
        )
    )
    indexes = [row.round_index for row in candidates if runnable(row)]
    for index in indexes:
        row = await session.scalar(
            select(GeneratorRound)
            .options(*_SCAN_DEFERRED)
            .where(
                GeneratorRound.round_index == index,
                GeneratorRound.status == "scored",
                _open_frontier(STATE_ORACLE_PENDING),
            )
            .with_for_update(skip_locked=True)
        )
        if row is None or await live_oracle_lease(session, row, now=now) is not None:
            continue
        image_refusal = await oracle_agent_image_refusal(session, row)
        if image_refusal is not None:
            logger.warning(
                "skipping frontier oracle lease for round=%s: %s",
                row.round_index,
                image_refusal,
            )
            continue
        if (
            frontier_hold_reason(row, now=now) is not None
            or settle_reason(row, now=now) is not None
            or escalation_expired(row, now=now) is not None
        ):
            continue
        await close_stale_oracle_attempts(session, row, now=now)
        return row
    return None


def oracle_column_cases(row: GeneratorRound) -> int:
    """The largest column an oracle run decodes: what the validator's scorer
    must be able to run, exactly as for a panel run. Read from the scored
    packs (the oracle scans defer ``column_cases``), falling back to the
    frozen ``cases_per_column``. The oracle's total case count may exceed it:
    each column runs on its own, so only the per-column bound applies."""
    sizes = [
        len(column["pack"].get("cases") or ())
        for column in (row.score or {}).get("columns", ())
    ]
    return max(sizes, default=row.cases_per_column or 0)


def is_oracle_run(row: GeneratorRound, agent_id: UUID) -> bool:
    """A result or dataset read on ``row`` from ``agent_id`` is the frontier
    oracle's (or, in the escalation phase, the escalation agent's): the round
    is scored and waiting on that run."""
    frontier = row.frontier or {}
    return (
        row.status == "scored"
        and frontier.get("state") == STATE_ORACLE_PENDING
        and oracle_run_agent(frontier) == str(agent_id)
    )


def note_oracle_lease(row: GeneratorRound) -> None:
    frontier = dict(row.frontier or {})
    if in_escalation(frontier):
        escalation = dict(frontier["escalation"])
        escalation["attempts"] = int(escalation.get("attempts") or 0) + 1
        frontier["escalation"] = escalation
    else:
        frontier["oracle_attempts"] = int(frontier.get("oracle_attempts") or 0) + 1
    row.frontier = frontier


def validate_oracle_results(
    row: GeneratorRound, results: Sequence[GeneratorRoundCaseResult]
) -> None:
    expected = oracle_run_cases(row.frontier or {})
    got = [r.case_id for r in results]
    if len(got) != len(set(got)) or set(got) != set(expected):
        raise FrontierRejected(
            "oracle results must cover exactly the round's frontier candidates"
            if not in_escalation(row.frontier)
            else "escalation results must cover exactly the selected cases"
        )
    if all(r.fault for r in results):
        # Like a panel run that faulted every case, this is an infrastructure
        # failure, not an answer: refused, so the lease fails and the oracle
        # runs again instead of forfeiting the round's frontier credit.
        raise FrontierRejected(
            "every oracle case faulted; hand the lease back as an infrastructure "
            "failure"
        )


def oracle_inference_refusal(outage: GrantOutage | None) -> str | None:
    """Why an oracle run's answers cannot stand as a witness, or None.

    An unknown grant (``None``) or a run with no chat calls is never refused
    here: absent evidence is not an outage. Only failed calls count, so a
    call still in flight when the run reports never tips the share.

    Every failure code counts, not only the outage class
    (``OUTAGE_FAILURE_CODES``: 402, 429, 503) that the miner-score gates use.
    Those gates decide whether a *miner's* score was ours to void, and a
    miner harness's context overflow is its own fault. The oracle is the
    subnet's own reference harness, and the generator it judges is someone
    else. A refused call of any kind leaves that generator's case unjudged.
    SN-496's blind runs failed with ``provider_context_length_exceeded``,
    ``upstream_http_400`` and timeouts: zero outage-class failures."""
    if outage is None or outage.chat_requests == 0:
        return None
    share = outage.failed_requests / outage.chat_requests
    if share < ORACLE_MAX_FAILED_CHAT_FRACTION:
        return None
    every_call_failed = outage.failed_requests == outage.chat_requests
    if outage.failed_requests < MIN_ORACLE_FAILED_CALLS and not every_call_failed:
        return None
    codes = ", ".join(
        f"{code}={count}"
        for code, count in sorted(
            outage.failure_codes.items(), key=lambda item: (-item[1], item[0])
        )
    )
    return (
        f"oracle inference failed upstream on {outage.failed_requests} of "
        f"{outage.chat_requests} chat calls ({codes}); hand the lease back as "
        "an infrastructure failure"
    )


async def oracle_lease_inference_refusal(
    session: AsyncSession, ticket: ValidatorTicket, *, since: datetime
) -> str | None:
    """:func:`oracle_inference_refusal` for the grant of ``ticket``'s lease.

    The grant is resolved on the ``inference_grants_ticket_lease`` key, so it
    is exactly this run's, never a neighbouring lease's. Only calls started at
    or after ``since`` (the attempt's ``issued_at``) count. A grant is minted
    per lease, and this keeps a reused grant's earlier calls from ever
    counting against a later run. Read-only."""
    deadline = ticket.deadline
    if deadline.tzinfo is None:
        deadline = deadline.replace(tzinfo=UTC)
    grant_id = await session.scalar(
        select(InferenceGrant.grant_id).where(
            InferenceGrant.agent_id == ticket.agent_id,
            InferenceGrant.bench_version == ticket.bench_version,
            InferenceGrant.validator_hotkey == ticket.validator_hotkey,
            InferenceGrant.ticket_deadline == deadline,
        )
    )
    if grant_id is None:
        return None
    if since.tzinfo is None:
        since = since.replace(tzinfo=UTC)
    return oracle_inference_refusal(await grant_outage(session, grant_id, since=since))


def _columns_of(case_ids: Iterable[str]) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for case_id in case_ids:
        column_id = case_id.split("/", 1)[0]
        out.setdefault(column_id, []).append(case_id)
    return out


def _case_fingerprints(row: GeneratorRound) -> dict[str, str]:
    # Each attestation is bound to the content it was earned on (the case's
    # fingerprint in the scored round), as the Go contract's FrontierCases.
    return {
        case["case_id"]: case["fingerprint"]
        for column in (row.score or {}).get("columns", ())
        for case in column["pack"].get("cases", ())
    }


def _column_sizes(row: GeneratorRound) -> dict[str, int]:
    """Each scored column's non-duplicate case count."""
    out: dict[str, int] = {}
    for column in (row.score or {}).get("columns", ()):
        pack = column["pack"]
        if pack.get("status") != "scored":
            continue
        out[column["column_id"]] = len(pack.get("cases") or ()) - int(
            pack.get("duplicate") or 0
        )
    return out


def _open_audits(row: GeneratorRound, frontier: dict[str, Any], now: datetime) -> None:
    """Draw each attested column's audit sample and move to ``audit_pending``
    (settle-ready when there is nothing to audit)."""
    audits: dict[str, Any] = {}
    n = int(frontier.get("audit_cases") or 0)
    for column_id, case_ids in (frontier.get("attested") or {}).items():
        if n <= 0:
            continue
        audits[column_id] = {
            "sample": frontier_audit_sample(row.seed or "", column_id, case_ids, n),
            "status": AUDIT_PENDING,
            "invalid_case_ids": [],
            "reason": None,
            "actor": None,
            "ruled_at": None,
        }
    frontier.update(
        {
            "state": STATE_AUDIT_PENDING,
            "audits": audits,
            "audit_opened_at": _iso(now),
        }
    )


def _attest(frontier: dict[str, Any], passed: Iterable[str]) -> dict[str, list[str]]:
    """Every attested case so far plus ``passed``, per column, in candidate
    order."""
    order = {case_id: i for i, case_id in enumerate(frontier["candidates"])}
    already = [c for ids in (frontier.get("attested") or {}).values() for c in ids]
    merged = set(already) | set(passed)
    return _columns_of(sorted(merged, key=order.__getitem__))


def record_oracle_results(
    row: GeneratorRound,
    results: Sequence[GeneratorRoundCaseResult],
    *,
    validator_hotkey: str,
    run_id: str,
    signature: str,
    now: datetime,
) -> None:
    """Store the open run's results and attest the cases it passed.

    The oracle's run attests at the round's ``solve_threshold``. With
    escalation on and oracle-failed cases selected (:func:`select_escalation`)
    the lane then waits on the escalation run; otherwise, and after the
    escalation run, the sampled audits open over every attested case (or the
    lane is settle-ready when there is nothing to audit)."""
    validate_oracle_results(row, results)
    run = {
        "validator_hotkey": validator_hotkey,
        "run_id": run_id,
        "signature": signature,
        "recorded_at": _iso(now),
        "results": [r.model_dump(mode="json") for r in results],
    }
    frontier = dict(row.frontier or {})
    frontier.pop("held_reason", None)
    frontier.pop("held_at", None)
    fingerprints = _case_fingerprints(row)
    if in_escalation(frontier):
        escalation = dict(frontier["escalation"])
        threshold = float(escalation["solve_threshold"])
        passed = [
            r.case_id for r in results if not r.fault and float(r.score) >= threshold
        ]
        escalation.update({**run, "passed": passed, "outcome": "reported"})
        frontier["escalation"] = escalation
        frontier["attested"] = _attest(frontier, passed)
        frontier["attested_fingerprints"] = {
            **(frontier.get("attested_fingerprints") or {}),
            **{case_id: fingerprints[case_id] for case_id in passed},
        }
        _open_audits(row, frontier, now)
        row.frontier = frontier
        return

    threshold = float(frontier.get("solve_threshold") or 0.5)
    passed = [r.case_id for r in results if not r.fault and float(r.score) >= threshold]
    frontier.update(
        {
            "oracle": run,
            "attested": _attest({**frontier, "attested": {}}, passed),
            "attested_fingerprints": {
                case_id: fingerprints[case_id] for case_id in passed
            },
        }
    )
    policy = frontier.get("escalation_policy")
    if policy:
        # A faulted case is the scorer's failure, not the oracle's answer:
        # only answered-and-failed cases are escalated.
        failed = [
            r.case_id for r in results if not r.fault and float(r.score) < threshold
        ]
        seated = {str(slot.get("agent_id")) for slot in row.panel or ()}
        selected: list[str]
        skipped: dict[str, str]
        if policy["agent_id"] in seated:
            # It already answered these cases on the panel; a second run
            # would only re-roll its own failed attempt.
            outcome = "escalation agent sat on the round panel"
            selected = []
            skipped = dict.fromkeys(_columns_of(failed), outcome)
        else:
            selected, skipped = select_escalation(
                round_seed=row.seed or "",
                failed=failed,
                column_sizes=_column_sizes(row),
                max_cases=int(policy["max_cases"]),
                max_cases_per_column=int(policy["max_cases_per_column"]),
                max_failed_fraction=float(policy["max_failed_fraction"]),
            )
            outcome = "pending" if selected else "nothing selected"
        frontier["escalation"] = {
            "agent_id": policy["agent_id"],
            "solve_threshold": float(policy["solve_threshold"]),
            "oracle_failed": len(failed),
            "selected": selected,
            "skipped_columns": skipped,
            "attempts": 0,
            "created_at": _iso(now),
            "passed": [],
            "outcome": outcome,
        }
        if selected:
            frontier["phase"] = PHASE_ESCALATION
            row.frontier = frontier
            return
    _open_audits(row, frontier, now)
    row.frontier = frontier


def escalation_expired(row: GeneratorRound, *, now: datetime) -> str | None:
    """Why the lane's escalation run should be given up, or None. It gets the
    oracle's own budget: ``frontier_oracle_timeout_hours`` from its start and
    ``MAX_ORACLE_ATTEMPTS`` leases."""
    frontier = row.frontier or {}
    if not in_escalation(frontier):
        return None
    escalation = frontier["escalation"]
    created = _parse(escalation.get("created_at")) or now
    timeout = timedelta(hours=int(frontier.get("oracle_timeout_hours") or 12))
    if now - created >= timeout:
        return "escalation timed out"
    if int(escalation.get("attempts") or 0) >= MAX_ORACLE_ATTEMPTS:
        return "escalation attempts exhausted"
    return None


def close_escalation(row: GeneratorRound, *, reason: str, now: datetime) -> None:
    """Give up an escalation run that never reported. It adds nothing, and the
    oracle's own attestations go to audit as if escalation were off."""
    frontier = dict(row.frontier or {})
    if not in_escalation(frontier):
        return
    escalation = dict(frontier["escalation"])
    escalation["outcome"] = reason
    frontier["escalation"] = escalation
    _open_audits(row, frontier, now)
    row.frontier = frontier


def rule_audit(
    row: GeneratorRound,
    *,
    column_id: str,
    valid: bool,
    invalid_case_ids: Sequence[str],
    reason: str,
    actor: str,
    now: datetime,
) -> dict[str, Any]:
    """Record an operator's ruling on one column's audit sample."""
    frontier = dict(row.frontier or {})
    if frontier.get("state") != STATE_AUDIT_PENDING:
        raise FrontierRejected(
            f"round {row.round_index} has no open frontier audit "
            f"(state {frontier.get('state')!r})"
        )
    audits = {k: dict(v) for k, v in (frontier.get("audits") or {}).items()}
    audit = audits.get(column_id)
    if audit is None:
        raise FrontierRejected(f"column {column_id} has no frontier audit")
    if audit["status"] != AUDIT_PENDING:
        raise FrontierRejected(f"column {column_id} audit is already {audit['status']}")
    invalid = list(dict.fromkeys(invalid_case_ids))
    if valid and invalid:
        raise FrontierRejected("a valid ruling names no invalid cases")
    if not valid and (not invalid or not set(invalid) <= set(audit["sample"])):
        raise FrontierRejected(
            "an invalid ruling names one or more cases from the audit sample"
        )
    audit.update(
        {
            "status": AUDIT_PASSED if valid else AUDIT_FAILED,
            "invalid_case_ids": invalid,
            "reason": reason,
            "actor": actor,
            "ruled_at": _iso(now),
        }
    )
    audits[column_id] = audit
    frontier["audits"] = audits
    row.frontier = frontier
    return audit


def _attested_columns(frontier: dict[str, Any]) -> set[str]:
    """Column ids with at least one attested case."""
    return {
        column_id
        for column_id, case_ids in (frontier.get("attested") or {}).items()
        if case_ids
    }


def frontier_hold_reason(
    row: GeneratorRound,
    *,
    now: datetime,
    oracle_running: bool = False,
    oracle_image_unavailable: bool = False,
) -> str | None:
    """Why the round's frontier lane is held for operator action instead of
    auto-settling or re-leasing, or None.

    While an oracle lease is running the lane waits for it, past the timeout
    and the attempt cap alike: its ticket TTL bounds the wait, and holding or
    settling under it would throw away a run that may yet deliver.

    Once no lease is running, a lane is held (never auto-settled to zero credit
    or with its audit stage skipped) when:

    * ``oracle_pending`` (oracle phase) cannot lease because the oracle agent
      lacks a contract-compliant verified screened image;
    * ``oracle_pending`` (oracle phase) reached ``oracle_timeout_hours`` or
      ``MAX_ORACLE_ATTEMPTS`` without a valid oracle report;
    * ``audit_pending`` has frontier candidates but zero attested cases across
      every column; or
    * ``audit_pending`` has ``audit_cases > 0`` yet one or more attested
      columns (or the whole lane) has no audit entry.
    """
    frontier = row.frontier or {}
    state = frontier.get("state")
    if state == STATE_SETTLED:
        return None
    if in_escalation(frontier):
        # The oracle reported: an escalation that never reports opens the
        # audits (close_escalation, escalation_expired), where the checks below
        # apply to the oracle's own attestations.
        return None
    if state == STATE_ORACLE_PENDING:
        if oracle_running:
            return None
        if oracle_image_unavailable:
            return ORACLE_SCREENED_IMAGE_UNAVAILABLE
        created = _parse(frontier.get("created_at")) or now
        timeout = timedelta(hours=int(frontier.get("oracle_timeout_hours") or 12))
        if now - created >= timeout:
            return "oracle timed out"
        if int(frontier.get("oracle_attempts") or 0) >= MAX_ORACLE_ATTEMPTS:
            return "oracle attempts exhausted"
        return None
    if state == STATE_AUDIT_PENDING:
        if not (frontier.get("candidates") or ()):
            return None
        attested_columns = _attested_columns(frontier)
        if not attested_columns:
            return "oracle credited zero cases across every column"
        audit_cases = int(frontier.get("audit_cases") or 0)
        audits = frontier.get("audits") or {}
        if audit_cases > 0 and not (attested_columns <= set(audits)):
            return "audit stage skipped"
    return None


def settle_reason(
    row: GeneratorRound, *, now: datetime, oracle_running: bool = False
) -> str | None:
    """Why the round's frontier lane should auto-settle now, or None to wait.

    Lanes held by :func:`frontier_hold_reason` (oracle timeout/exhaustion, zero
    oracle attestations across every column, or a skipped audit stage) never
    auto-settle; they wait for explicit operator action.
    """
    frontier = row.frontier or {}
    if frontier_hold_reason(row, now=now, oracle_running=oracle_running) is not None:
        return None
    if frontier.get("state") != STATE_AUDIT_PENDING:
        return None
    audits = frontier.get("audits") or {}
    if audits:
        if all(audit["status"] != AUDIT_PENDING for audit in audits.values()):
            return "audits ruled"
        opened = _parse(frontier.get("audit_opened_at")) or now
        grace = timedelta(hours=int(frontier.get("audit_grace_hours") or 24))
        if now - opened >= grace:
            return "audit grace elapsed"
        return None
    return "no audit required"


async def settle_frontier(
    session: AsyncSession,
    row: GeneratorRound,
    *,
    params: dict[str, Any],
    reason: str,
    now: datetime,
    operator_override: bool = False,
) -> dict[str, list[str]]:
    """Apply the round's surviving attestations and close its frontier lane.

    A column whose audit failed applies none. ``params`` is the round's own
    ``score_params()``. Returns the case ids applied per column.

    Without ``operator_override=True``, refuses to settle a round that has not
    reached ``audit_pending``, whose oracle credited zero cases across every
    column, or whose audit stage was skipped despite ``audit_cases > 0``.
    """
    frontier = dict(row.frontier or {})
    if frontier.get("state") == STATE_SETTLED:
        return dict(frontier.get("applied") or {})
    if not operator_override:
        state = frontier.get("state")
        if state != STATE_AUDIT_PENDING:
            raise FrontierRejected(
                f"refusing to settle round {row.round_index} from state {state!r} "
                "without completing the audit stage"
            )
        if frontier.get("candidates"):
            attested_columns = _attested_columns(frontier)
            if not attested_columns:
                raise FrontierRejected(
                    f"refusing to settle round {row.round_index}: oracle credited "
                    "zero cases across every column"
                )
            audit_cases = int(frontier.get("audit_cases") or 0)
            audits_present = frontier.get("audits") or {}
            if audit_cases > 0 and not (attested_columns <= set(audits_present)):
                raise FrontierRejected(
                    f"refusing to settle round {row.round_index}: audit stage was "
                    "skipped"
                )
    if frontier.get("state") == STATE_ORACLE_PENDING:
        # An operator settle can land under a running oracle lease: expire it
        # (revoking its inference) and close its attempt, so the validator
        # stops spending on a run whose result would be refused.
        from ditto.api_server.generator_rounds import expire_round_tickets

        await expire_round_tickets(
            session, row, now=now, detail=f"frontier settled: {reason}"[:500]
        )
    if in_escalation(frontier):
        # An operator settle during the escalation run gives it up as a
        # timeout would: the oracle's own attestations draw their audit
        # samples first, so none is credited without one, and then settle as
        # a settle with audits still pending does.
        close_escalation(row, reason=f"frontier settled: {reason}"[:500], now=now)
        frontier = dict(row.frontier or {})
    attested: dict[str, list[str]] = (
        frontier.get("attested") or {}
        if frontier.get("state") == STATE_AUDIT_PENDING
        else {}
    )
    audits = frontier.get("audits") or {}
    applied = {
        column_id: case_ids
        for column_id, case_ids in attested.items()
        if (audits.get(column_id) or {}).get("status") != AUDIT_FAILED
    }
    score = copy.deepcopy(row.score or {})
    base_columns = copy.deepcopy(score.get("columns", []))
    post_params = {**params, "frontier_weight": frontier.get("frontier_weight", 0.0)}
    frozen = {column["column_id"]: column for column in row.columns or ()}
    for column in score.get("columns", []):
        case_ids = applied.get(column["column_id"])
        if not case_ids:
            continue
        before = column["pack"]
        bound = frontier.get("attested_fingerprints") or {}
        after = apply_frontier(
            before,
            [(case_id, bound[case_id]) for case_id in case_ids if case_id in bound],
            post_params,
        )
        column["pack"] = after
        changed = {
            case["case_id"]: case
            for case in after["cases"]
            if case["status"] == CASE_FRONTIER
        }
        if changed:
            verdicts = await session.scalars(
                select(GeneratorRoundCaseVerdict)
                .where(
                    GeneratorRoundCaseVerdict.round_index == row.round_index,
                    GeneratorRoundCaseVerdict.column_id == column["column_id"],
                    GeneratorRoundCaseVerdict.case_id.in_(list(changed)),
                )
                .with_for_update()
            )
            for verdict in verdicts:
                verdict.status = CASE_FRONTIER
                verdict.credit = float(changed[verdict.case_id]["credit"])
        meta = frozen.get(column["column_id"]) or {}
        if not meta.get("public_default") and meta.get("submission_id"):
            sub = await session.get(
                GeneratorSubmission, UUID(meta["submission_id"]), with_for_update=True
            )
            if sub is not None and sub.round_scored_index == row.round_index:
                sub.round_score = float(after["score"])
                sub.updated_at = now
    row.score = score
    frontier.update(
        {
            "state": STATE_SETTLED,
            "applied": applied,
            "base_columns": base_columns,
            "settled_at": _iso(now),
            "settle_reason": reason,
        }
    )
    row.frontier = frontier
    await session.flush()
    return applied


async def rerun_frontier_oracle(
    session: AsyncSession,
    row: GeneratorRound,
    *,
    settings: GeneratorCompetitionSettings,
    reason: str,
    actor: str,
    now: datetime,
    replace_settled: bool = False,
) -> dict[str, Any]:
    """Reset a held or zero-credit settled round's frontier lane so the oracle
    runs again under the current oracle settings and proceeds through the full
    audit stage.

    With ``replace_settled=True``, also accepts a settled round with nonzero
    frontier credit, reverting ``row.score``, ``GeneratorRoundCaseVerdict``,
    and ``GeneratorSubmission.round_score`` back to the archived pre-frontier
    ``base_columns`` snapshot before reopening ``oracle_pending``.

    Refuses rounds with a live oracle lease, healthy open rounds (e.g.
    ``audit_pending`` with attested cases or active ``oracle_pending`` within
    timeout/attempts), and (unless ``replace_settled=True``) rounds that
    already settled with nonzero frontier credit.
    Returns a summary of the superseded prior lane state for audit logging."""
    if row.status != "scored" or not row.frontier:
        raise FrontierRejected(f"round {row.round_index} has no frontier lane")
    if row.dataset_sha256 is None or row.dataset_bytes is None:
        raise FrontierRejected(f"round {row.round_index} dataset is unavailable")
    if not settings.frontier_enabled:
        raise FrontierRejected(
            "frontier scoring is not enabled in current generator competition settings"
        )
    bench_version = (
        LEGACY_ROUND_BENCH_VERSION
        if row.bench_version is None
        else int(row.bench_version)
    )
    if settings.frontier_oracle_agent_id is not None:
        target_oracle = await session.get(Agent, settings.frontier_oracle_agent_id)
        oracle_refusal = oracle_screened_image_refusal(
            target_oracle,
            bench_version=bench_version,
            agent_id=settings.frontier_oracle_agent_id,
            label="frontier_oracle_agent_id",
        )
        if oracle_refusal is not None:
            raise FrontierRejected(oracle_refusal)
    frontier = dict(row.frontier)
    candidates = list(frontier.get("candidates") or ())
    if not candidates:
        raise FrontierRejected(f"round {row.round_index} has no frontier candidates")
    if await live_oracle_lease(session, row, now=now) is not None:
        raise FrontierRejected(f"round {row.round_index} has a live oracle lease")

    state = frontier.get("state")
    hold: str | None = None
    prior_applied: dict[str, list[str]] | None = None
    revert_base_columns: list[dict[str, Any]] | None = None
    if replace_settled and state != STATE_SETTLED:
        raise FrontierRejected(
            f"round {row.round_index} is not settled (state {state!r}); "
            "omit replace_settled for non-settled rounds"
        )
    if state == STATE_SETTLED:
        applied = frontier.get("applied") or {}
        has_applied = any(bool(ids) for ids in applied.values())
        has_frontier_verdict = any(
            case.get("status") == CASE_FRONTIER
            for column in (row.score or {}).get("columns", ())
            for case in (column.get("pack") or {}).get("cases", ())
        )
        if has_applied or has_frontier_verdict:
            if not replace_settled:
                raise FrontierRejected(
                    f"round {row.round_index} already settled with nonzero "
                    "frontier credit"
                )
            base_columns = frontier.get("base_columns")
            if not isinstance(base_columns, list) or not base_columns:
                raise FrontierRejected(
                    f"round {row.round_index} has no pre-frontier base_columns "
                    "snapshot to revert"
                )
            if any(
                case.get("status") == CASE_FRONTIER
                for column in base_columns
                for case in (column.get("pack") or {}).get("cases", ())
            ):
                raise FrontierRejected(
                    f"round {row.round_index} base_columns snapshot already "
                    "contains frontier verdicts"
                )
            revert_base_columns = copy.deepcopy(base_columns)
            prior_applied = copy.deepcopy(applied)
    else:
        image_unavailable = (
            state == STATE_ORACLE_PENDING
            and not in_escalation(frontier)
            and await oracle_agent_image_refusal(session, row) is not None
        )
        hold = frontier.get("held_reason") or frontier_hold_reason(
            row,
            now=now,
            oracle_running=False,
            oracle_image_unavailable=image_unavailable,
        )
        if hold is None:
            raise FrontierRejected(
                f"round {row.round_index} frontier is neither held nor settled "
                f"with zero credit (state {state!r})"
            )

    if revert_base_columns is not None:
        base_cases: dict[tuple[str, str], dict[str, Any]] = {}
        for column in revert_base_columns:
            col_id = str(column["column_id"])
            for case in (column.get("pack") or {}).get("cases", ()):
                base_cases[(col_id, str(case["case_id"]))] = case
        verdicts = list(
            await session.scalars(
                select(GeneratorRoundCaseVerdict)
                .where(
                    GeneratorRoundCaseVerdict.round_index == row.round_index,
                    GeneratorRoundCaseVerdict.status == CASE_FRONTIER,
                )
                .order_by(
                    GeneratorRoundCaseVerdict.column_id,
                    GeneratorRoundCaseVerdict.case_id,
                )
                .with_for_update()
            )
        )
        for verdict in verdicts:
            base_case = base_cases.get((verdict.column_id, verdict.case_id))
            if base_case is None:
                raise FrontierRejected(
                    f"round {row.round_index} base_columns missing verdict "
                    f"{verdict.column_id}/{verdict.case_id}"
                )
            verdict.status = str(base_case["status"])
            verdict.credit = float(base_case["credit"])
        frozen = {column["column_id"]: column for column in row.columns or ()}
        for base_col in sorted(
            revert_base_columns, key=lambda column: str(column["column_id"])
        ):
            meta = frozen.get(base_col["column_id"]) or {}
            if not meta.get("public_default") and meta.get("submission_id"):
                sub = await session.get(
                    GeneratorSubmission,
                    UUID(meta["submission_id"]),
                    with_for_update=True,
                )
                if sub is not None and sub.round_scored_index == row.round_index:
                    sub.round_score = float(base_col["pack"]["score"])
                    sub.updated_at = now
        reverted_score = copy.deepcopy(row.score or {})
        reverted_score["columns"] = revert_base_columns
        row.score = reverted_score

    from ditto.api_server.generator_rounds import expire_round_tickets

    await expire_round_tickets(
        session,
        row,
        now=now,
        detail=f"frontier rerun ({actor}): {reason}"[:500],
    )
    await close_stale_oracle_attempts(session, row, now=now)

    prior_run: dict[str, Any] = {
        "state": state,
        "oracle_model": frontier.get("oracle_model"),
        "oracle_attempts": int(frontier.get("oracle_attempts") or 0),
        "settle_reason": frontier.get("settle_reason"),
        "settled_at": frontier.get("settled_at"),
        "held_reason": frontier.get("held_reason") or hold,
        "oracle_run_id": (frontier.get("oracle") or {}).get("run_id"),
        "rerun_at": _iso(now),
        "rerun_actor": actor,
        "rerun_reason": reason,
        **(
            {"replace_settled": True, "prior_applied": prior_applied}
            if replace_settled
            else {}
        ),
    }
    prior_runs = [*list(frontier.get("prior_runs") or ()), prior_run]

    reopened: dict[str, Any] = {
        "version": int(frontier.get("version") or FRONTIER_DOCUMENT_VERSION),
        "state": STATE_ORACLE_PENDING,
        "oracle_agent_id": str(settings.frontier_oracle_agent_id),
        "frontier_weight": (
            float(frontier["frontier_weight"])
            if frontier.get("frontier_weight") is not None
            else 0.0
        ),
        "audit_cases": settings.frontier_audit_cases,
        "audit_grace_hours": settings.frontier_audit_grace_hours,
        "oracle_timeout_hours": settings.frontier_oracle_timeout_hours,
        "oracle_model": settings.frontier_oracle_model,
        "solve_threshold": float(frontier.get("solve_threshold") or 0.5),
        "candidates": candidates,
        "created_at": _iso(now),
        "oracle_attempts": 0,
        "oracle": None,
        "attested": {},
        "audits": {},
        "phase": PHASE_ORACLE,
        "escalation_policy": (
            {
                "agent_id": str(settings.frontier_escalation_agent_id),
                "solve_threshold": settings.frontier_escalation_solve_threshold,
                "max_cases": settings.frontier_escalation_max_cases,
                "max_cases_per_column": (
                    settings.frontier_escalation_max_cases_per_column
                ),
                "max_failed_fraction": settings.frontier_escalation_max_failed_fraction,
            }
            if settings.frontier_escalation_enabled
            else None
        ),
        "escalation": None,
        "prior_runs": prior_runs,
        **(
            {"base_columns": frontier["base_columns"]}
            if "base_columns" in frontier
            else {}
        ),
    }
    row.frontier = reopened
    await session.flush()
    return prior_run


async def advance_frontier_rounds(
    session: AsyncSession,
    *,
    params_for: Any,
    now: datetime,
) -> list[str]:
    """Settle every scored round whose frontier lane is ready. ``params_for``
    resolves a round's own ``score_params()`` (its settings revision)."""
    notes: list[str] = []
    indexes = list(
        await session.scalars(
            select(GeneratorRound.round_index)
            .where(GeneratorRound.status == "scored", _open_frontier())
            .order_by(GeneratorRound.round_index)
        )
    )
    for index in indexes:
        # Ticket locks first, then the round, as a result submission takes
        # them. A submission can lock its ticket just before the deadline and
        # then wait on the round; once the deadline passes the lease no longer
        # counts as live, so a settle here may expire that very ticket. Taking
        # the tickets first makes the sweep wait for the submission instead of
        # holding the round it waits on.
        await lock_oracle_tickets(session, index)
        row = await session.scalar(
            select(GeneratorRound)
            .options(*_SCAN_DEFERRED)
            .where(
                GeneratorRound.round_index == index,
                GeneratorRound.status == "scored",
                _open_frontier(),
            )
            .with_for_update(skip_locked=True)
        )
        if row is None:
            continue
        running = (row.frontier or {}).get("state") == STATE_ORACLE_PENDING and (
            await live_oracle_lease(session, row, now=now) is not None
        )
        if not running and (expired := escalation_expired(row, now=now)):
            await close_stale_oracle_attempts(session, row, now=now)
            close_escalation(row, reason=expired, now=now)
            notes.append(f"round {row.round_index} frontier {expired}")
        image_unavailable = (
            not running
            and (row.frontier or {}).get("state") == STATE_ORACLE_PENDING
            and not in_escalation(row.frontier)
            and await oracle_agent_image_refusal(session, row) is not None
        )
        if not running and (
            held := frontier_hold_reason(
                row,
                now=now,
                oracle_running=running,
                oracle_image_unavailable=image_unavailable,
            )
        ):
            frontier = dict(row.frontier or {})
            if frontier.get("held_reason") != held:
                try:
                    async with session.begin_nested():
                        if frontier.get("state") == STATE_ORACLE_PENDING:
                            from ditto.api_server.generator_rounds import (
                                expire_round_tickets,
                            )

                            await expire_round_tickets(
                                session,
                                row,
                                now=now,
                                detail=f"frontier held: {held}"[:500],
                            )
                            await close_stale_oracle_attempts(session, row, now=now)
                        frontier["held_reason"] = held
                        frontier["held_at"] = _iso(now)
                        row.frontier = frontier
                        await session.flush()
                except Exception as exc:  # noqa: BLE001 - isolate one round
                    logger.exception("frontier hold failed for round %s", index)
                    notes.append(
                        f"round {index} frontier hold failed: "
                        f"{type(exc).__name__}: {exc}"[:300]
                    )
                    continue
                logger.warning(
                    "frontier round %s held for operator action: %s",
                    row.round_index,
                    held,
                )
                notes.append(f"round {row.round_index} frontier held ({held})")
            continue
        if (
            not running
            and (row.frontier or {}).get("held_reason")
            == ORACLE_SCREENED_IMAGE_UNAVAILABLE
        ):
            try:
                async with session.begin_nested():
                    frontier = dict(row.frontier or {})
                    frontier.pop("held_reason", None)
                    frontier.pop("held_at", None)
                    row.frontier = frontier
                    await session.flush()
            except Exception as exc:  # noqa: BLE001 - isolate one round
                logger.exception("frontier hold clear failed for round %s", index)
                notes.append(
                    f"round {index} frontier hold clear failed: "
                    f"{type(exc).__name__}: {exc}"[:300]
                )
                continue
        reason = settle_reason(row, now=now, oracle_running=running)
        if reason is None:
            continue
        # One round's failure (a malformed document, an unreadable settings
        # revision) must not roll back the others or the caller's work.
        try:
            async with session.begin_nested():
                applied = await settle_frontier(
                    session, row, params=await params_for(row), reason=reason, now=now
                )
        except Exception as exc:  # noqa: BLE001 - isolate one round
            logger.exception("frontier settle failed for round %s", index)
            notes.append(
                f"round {index} frontier settle failed: {type(exc).__name__}: {exc}"[
                    :300
                ]
            )
            continue
        cases = sum(len(ids) for ids in applied.values())
        notes.append(
            f"round {row.round_index} frontier settled ({reason}): "
            f"{cases} frontier case(s) on {len(applied)} column(s)"
        )
    return notes


# --- broken-oracle affected dataset recovery --------------------------------

BROKEN_ORACLE_RESELECT_ACTION = "broken_oracle_reselect"
AFFECTED_REASON_FRONTIER_HELD: FrontierAffectedReason = "frontier_held"
AFFECTED_REASON_ZERO_CREDIT_SETTLED: FrontierAffectedReason = "zero_credit_settled"
AFFECTED_REASON_NO_FRONTIER_LANE: FrontierAffectedReason = "no_frontier_lane"


def _aware_utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


async def live_oracle_round_indexes(
    session: AsyncSession, round_indexes: Sequence[int], *, now: datetime
) -> set[int]:
    """Round indexes from ``round_indexes`` that currently have a live oracle
    lease (mirrors :func:`live_oracle_lease` in one batched query)."""
    if not round_indexes:
        return set()
    return {
        int(idx)
        for idx in await session.scalars(
            select(GeneratorRoundAttempt.round_index)
            .join(
                ValidatorTicket,
                (ValidatorTicket.agent_id == GeneratorRoundAttempt.agent_id)
                & (
                    ValidatorTicket.validator_hotkey
                    == GeneratorRoundAttempt.validator_hotkey
                )
                & (ValidatorTicket.deadline == GeneratorRoundAttempt.ticket_deadline),
            )
            .where(
                GeneratorRoundAttempt.round_index.in_(list(round_indexes)),
                GeneratorRoundAttempt.kind == "oracle",
                GeneratorRoundAttempt.status == "leased",
                ValidatorTicket.status == TicketStatus.ISSUED,
                ValidatorTicket.purpose == TicketPurpose.GENERATOR_ROUND,
                ValidatorTicket.deadline > now,
            )
            .distinct()
        )
    }


async def pending_broken_oracle_reselections(
    session: AsyncSession, submissions: Sequence[GeneratorSubmission]
) -> dict[UUID, datetime]:
    """Submissions with an outstanding ``broken_oracle_reselect`` operator
    request for their current ``round_scored_index``, mapped to the earliest
    request timestamp (FIFO priority order in ``exploration_pool``).

    Keeping ``round_score`` intact avoids moving re-selected datasets into the
    never-scored ``challenger_queue`` (where they would compete for new-miner
    family-head seats and blank the public score) and lets ``settle_frontier``
    restore a corrected score if the held round's oracle still delivers. As
    soon as the submission scores in any newer round (``round_scored_index``
    advances past ``previous_round_scored_index``), the pending request clears
    automatically.
    """
    scored_by_subject: dict[str, tuple[UUID, int]] = {}
    for row in submissions:
        if row.round_scored_index is not None:
            scored_by_subject[f"submission:{row.submission_id}"] = (
                row.submission_id,
                int(row.round_scored_index),
            )
    if not scored_by_subject:
        return {}
    pending: dict[UUID, datetime] = {}
    rows = await session.execute(
        select(
            GeneratorOperatorAction.subject,
            GeneratorOperatorAction.created_at,
            GeneratorOperatorAction.detail,
        )
        .where(
            GeneratorOperatorAction.action == BROKEN_ORACLE_RESELECT_ACTION,
            GeneratorOperatorAction.subject.in_(list(scored_by_subject)),
        )
        .order_by(GeneratorOperatorAction.created_at, GeneratorOperatorAction.id)
    )
    for subject, created_at, detail in rows:
        target = scored_by_subject.get(str(subject))
        if target is None:
            continue
        sid, current_round = target
        prev_round = (detail or {}).get("previous_round_scored_index")
        if prev_round is None or int(prev_round) < current_round:
            continue
        pending.setdefault(sid, _aware_utc(created_at))
    return pending


def round_frontier_broken_reason(
    row: GeneratorRound,
    *,
    now: datetime,
    oracle_running: bool = False,
    include_no_frontier_lane: bool = False,
) -> FrontierAffectedReason | None:
    """Why ``row``'s frontier lane failed to evaluate unsolved cases, or None.

    Returns:
    * ``"frontier_held"`` when an open frontier lane is held (oracle timeout,
      attempts exhausted, zero oracle attestations across every column, or
      skipped audit stage). Never returned while ``oracle_running`` is true.
    * ``"zero_credit_settled"`` when a settled frontier lane had candidates yet
      applied zero credit and attested zero cases across every column (the
      pre-hold broken-oracle / context-window-overflow auto-settle signature).
      A round whose oracle did attest cases that failed operator audits is
      **not** considered broken.
    * ``"no_frontier_lane"`` (only when ``include_no_frontier_lane`` is true,
      intended for use with an explicit round window) when the scored round has
      no frontier document at all.
    """
    if row.status != "scored":
        return None
    frontier = row.frontier
    if not frontier:
        return AFFECTED_REASON_NO_FRONTIER_LANE if include_no_frontier_lane else None
    if not (frontier.get("candidates") or ()):
        return None
    state = frontier.get("state")
    if state != STATE_SETTLED:
        held = frontier.get("held_reason") or frontier_hold_reason(
            row, now=now, oracle_running=oracle_running
        )
        if oracle_running and state == STATE_ORACLE_PENDING:
            return None
        return AFFECTED_REASON_FRONTIER_HELD if held is not None else None
    applied = frontier.get("applied") or {}
    if any(bool(ids) for ids in applied.values()):
        return None
    if _attested_columns(frontier):
        # The oracle attested cases, but operator audits voided them.
        return None
    return AFFECTED_REASON_ZERO_CREDIT_SETTLED


def _round_column_pack(
    row: GeneratorRound, submission_id: UUID
) -> tuple[str, dict[str, Any]] | None:
    target = str(submission_id)
    column = next(
        (
            c
            for c in row.columns or ()
            if not c.get("public_default") and str(c.get("submission_id")) == target
        ),
        None,
    )
    if column is None:
        return None
    column_id = str(column["column_id"])
    for scored in (row.score or {}).get("columns", ()):
        if str(scored.get("column_id")) == column_id:
            pack = scored.get("pack")
            if isinstance(pack, dict):
                return column_id, pack
    return None


def _reselection_blockers(settings: GeneratorCompetitionSettings) -> list[str]:
    blockers: list[str] = []
    if settings.mode == "off":
        blockers.append("generator competition mode is off")
    if not settings.frontier_enabled:
        blockers.append(
            "frontier scoring is not enabled in current generator competition settings"
        )
    if settings.challenger_columns == 0:
        blockers.append(
            "challenger_columns is 0: re-selected datasets cannot take a challenger "
            "column"
        )
    return blockers


async def plan_frontier_affected_reselection(
    session: AsyncSession,
    *,
    settings: GeneratorCompetitionSettings,
    now: datetime,
    max_datasets: int = DEFAULT_FRONTIER_RESELECT_DATASETS,
    min_round_index: int | None = None,
    max_round_index: int | None = None,
    include_no_frontier_lane: bool = False,
    submission_ids: Sequence[UUID] | None = None,
) -> GeneratorFrontierAffectedReport:
    """Build a read-only dry-run report of non-top-N datasets excluded during a
    broken-oracle window and select a bounded batch for re-selection.

    A dataset is affected when its latest scored round (``round_scored_index``)
    left unsolved cases on its column, the column did not fail an operator
    frontier audit, and the round's frontier lane failed to produce valid
    oracle evaluation (:func:`round_frontier_broken_reason`). Eligible datasets
    are prioritized deterministically by severity (most unsolved cases, highest
    current score, oldest scored round, submission id), deduplicated to one per
    owner, and bounded by ``max_datasets``.
    """
    from ditto.api_server.generator_rounds import (
        _in_flight_submissions,
        _qualified_generators,
        select_round_columns,
    )

    qualified = await _qualified_generators(session)
    in_flight = await _in_flight_submissions(session)
    selection = await select_round_columns(session, settings)
    counted_ids = {
        UUID(c["submission_id"])
        for c in selection.columns
        if c.get("counted") and not c.get("public_default")
    }
    counted_owners = {
        str(c["owner_key"])
        for c in selection.columns
        if c.get("counted") and not c.get("public_default")
    }
    by_id = {row.submission_id: row for row in qualified}
    counted_scores = [
        float(score)
        for sid in counted_ids
        if sid in by_id and (score := by_id[sid].round_score) is not None
    ]
    top_n_cutoff = (
        min(counted_scores) if len(counted_scores) >= settings.counted_columns else None
    )
    in_flight_owners = {
        row.owner_key for row in qualified if row.submission_id in in_flight
    }
    waiting_owners = {
        entry.row.owner_key
        for entry in selection.queue
        if entry.in_flight_round is None
    }
    pending_reselections = await pending_broken_oracle_reselections(session, qualified)
    reselected_owners = {
        row.owner_key for row in qualified if row.submission_id in pending_reselections
    }

    explicit_ids = list(dict.fromkeys(submission_ids)) if submission_ids else None
    if explicit_ids is not None:
        scan_rows = [by_id[sid] for sid in explicit_ids if sid in by_id]
    else:
        scan_rows = list(qualified)

    round_indexes = sorted(
        {
            int(row.round_scored_index)
            for row in scan_rows
            if row.round_scored_index is not None
        }
    )
    rounds_by_index: dict[int, GeneratorRound] = {}
    if round_indexes:
        for round_row in await session.scalars(
            select(GeneratorRound)
            .options(*_SCAN_DEFERRED)
            .where(GeneratorRound.round_index.in_(round_indexes))
        ):
            rounds_by_index[int(round_row.round_index)] = round_row
    live_oracle_rounds = await live_oracle_round_indexes(
        session, round_indexes, now=now
    )

    since = now - timedelta(days=settings.window_days)
    skipped_items: list[GeneratorFrontierAffectedDatasetView] = []
    affected_skipped: list[GeneratorFrontierAffectedDatasetView] = []
    eligible_entries: list[
        tuple[
            tuple[int, float, int, str],
            GeneratorSubmission,
            GeneratorFrontierAffectedDatasetView,
        ]
    ] = []

    if explicit_ids is not None:
        for sid in explicit_ids:
            if sid not in by_id:
                skipped_items.append(
                    GeneratorFrontierAffectedDatasetView(
                        submission_id=sid,
                        disposition="not_eligible_submission",
                        detail="submission is not an active qualified miner generator",
                    )
                )

    def _note_skip(
        row: GeneratorSubmission,
        disposition: FrontierReselectDisposition,
        detail: str,
        *,
        rnd: GeneratorRound | None = None,
        column_id: str | None = None,
        unsolved_cases: int = 0,
        column_cases: int = 0,
        unsolved_rate: float | None = None,
        affected_reason: FrontierAffectedReason | None = None,
        frontier_rerun_available: bool = False,
    ) -> None:
        frontier = (rnd.frontier or {}) if rnd is not None else {}
        oracle_running = rnd is not None and rnd.round_index in live_oracle_rounds
        hold = frontier.get("held_reason") or (
            frontier_hold_reason(rnd, now=now, oracle_running=oracle_running)
            if rnd is not None and frontier
            else None
        )
        view = GeneratorFrontierAffectedDatasetView(
            submission_id=row.submission_id,
            last_round_index=row.round_scored_index,
            column_id=column_id,
            current_round_score=row.round_score,
            unsolved_cases=unsolved_cases,
            column_cases=column_cases,
            unsolved_rate=unsolved_rate,
            frontier_state=frontier.get("state"),
            frontier_hold_reason=hold,
            frontier_settle_reason=frontier.get("settle_reason"),
            affected_reason=affected_reason,
            frontier_rerun_available=frontier_rerun_available,
            disposition=disposition,
            detail=detail,
        )
        if affected_reason is not None:
            affected_skipped.append(view)
        elif explicit_ids is not None:
            skipped_items.append(view)

    for row in scan_rows:
        if row.submission_id in counted_ids:
            _note_skip(
                row,
                "in_counted_top_n",
                "submission currently holds a top-N counted column",
            )
            continue
        if row.round_score is None or row.round_scored_index is None:
            _note_skip(
                row,
                "already_queued",
                "submission has no round score and is already queued as a challenger",
            )
            continue
        if row.submission_id in pending_reselections:
            _note_skip(
                row,
                "already_queued",
                "submission already has a pending broken-oracle re-selection request",
            )
            continue
        if row.submission_id in in_flight:
            _note_skip(
                row,
                "in_flight",
                f"submission is in flight in round {in_flight[row.submission_id]}",
            )
            continue
        rnd = rounds_by_index.get(int(row.round_scored_index))
        if rnd is None or rnd.status != "scored":
            _note_skip(
                row,
                "round_not_scored",
                f"round {row.round_scored_index} is unavailable or not scored",
            )
            continue
        if rnd.round_index in live_oracle_rounds:
            _note_skip(
                row,
                "in_flight",
                f"round {rnd.round_index} has a live frontier oracle lease",
                rnd=rnd,
            )
            continue
        if (min_round_index is not None and rnd.round_index < min_round_index) or (
            max_round_index is not None and rnd.round_index > max_round_index
        ):
            _note_skip(
                row,
                "outside_round_window",
                f"round {rnd.round_index} is outside the requested round window",
                rnd=rnd,
            )
            continue
        found = _round_column_pack(rnd, row.submission_id)
        if found is None:
            _note_skip(
                row,
                "round_not_scored",
                f"round {rnd.round_index} has no scored pack for this submission",
                rnd=rnd,
            )
            continue
        column_id, pack = found
        unsolved_cases = int(pack.get("unsolved") or 0)
        column_cases = len(pack.get("cases") or ())
        raw_rate = pack.get("unsolved_rate")
        unsolved_rate = float(raw_rate) if raw_rate is not None else None
        if unsolved_cases <= 0:
            _note_skip(
                row,
                "no_unsolved_cases",
                f"column {column_id} had 0 unsolved cases in round {rnd.round_index}",
                rnd=rnd,
                column_id=column_id,
                unsolved_cases=unsolved_cases,
                column_cases=column_cases,
                unsolved_rate=unsolved_rate,
            )
            continue
        frontier = rnd.frontier or {}
        audit = (frontier.get("audits") or {}).get(column_id) or {}
        if audit.get("status") == AUDIT_FAILED:
            _note_skip(
                row,
                "audit_failed",
                f"column {column_id} failed frontier audit in round {rnd.round_index}",
                rnd=rnd,
                column_id=column_id,
                unsolved_cases=unsolved_cases,
                column_cases=column_cases,
                unsolved_rate=unsolved_rate,
            )
            continue
        affected_reason = round_frontier_broken_reason(
            rnd,
            now=now,
            oracle_running=rnd.round_index in live_oracle_rounds,
            include_no_frontier_lane=include_no_frontier_lane,
        )
        if affected_reason is None:
            _note_skip(
                row,
                "round_frontier_not_broken",
                f"round {rnd.round_index} frontier lane was not broken",
                rnd=rnd,
                column_id=column_id,
                unsolved_cases=unsolved_cases,
                column_cases=column_cases,
                unsolved_rate=unsolved_rate,
            )
            continue
        rerun_available = bool(
            rnd.dataset_sha256 is not None
            and rnd.frontier is not None
            and affected_reason
            in (AFFECTED_REASON_FRONTIER_HELD, AFFECTED_REASON_ZERO_CREDIT_SETTLED)
            and rnd.scored_at is not None
            and _aware_utc(rnd.scored_at) >= since
        )
        if row.owner_key in counted_owners:
            _note_skip(
                row,
                "owner_in_counted_top_n",
                "owner already holds a top-N counted column with another submission",
                rnd=rnd,
                column_id=column_id,
                unsolved_cases=unsolved_cases,
                column_cases=column_cases,
                unsolved_rate=unsolved_rate,
                affected_reason=affected_reason,
                frontier_rerun_available=rerun_available,
            )
            continue
        if row.owner_key in in_flight_owners:
            _note_skip(
                row,
                "owner_in_flight",
                "owner already has another submission in flight in an active round",
                rnd=rnd,
                column_id=column_id,
                unsolved_cases=unsolved_cases,
                column_cases=column_cases,
                unsolved_rate=unsolved_rate,
                affected_reason=affected_reason,
                frontier_rerun_available=rerun_available,
            )
            continue
        if row.owner_key in waiting_owners or row.owner_key in reselected_owners:
            _note_skip(
                row,
                "owner_has_pending_submission",
                "owner already has an unmeasured or re-selected submission queued",
                rnd=rnd,
                column_id=column_id,
                unsolved_cases=unsolved_cases,
                column_cases=column_cases,
                unsolved_rate=unsolved_rate,
                affected_reason=affected_reason,
                frontier_rerun_available=rerun_available,
            )
            continue
        hold = frontier.get("held_reason") or (
            frontier_hold_reason(rnd, now=now, oracle_running=False)
            if frontier
            else None
        )
        view = GeneratorFrontierAffectedDatasetView(
            submission_id=row.submission_id,
            last_round_index=rnd.round_index,
            column_id=column_id,
            current_round_score=float(row.round_score),
            unsolved_cases=unsolved_cases,
            column_cases=column_cases,
            unsolved_rate=unsolved_rate,
            frontier_state=frontier.get("state"),
            frontier_hold_reason=hold,
            frontier_settle_reason=frontier.get("settle_reason"),
            affected_reason=affected_reason,
            frontier_rerun_available=rerun_available,
            disposition="ready",
            detail=(
                f"excluded from top-{settings.counted_columns} after round "
                f"{rnd.round_index} ({affected_reason}, {unsolved_cases} unsolved)"
            ),
        )
        priority = (
            -unsolved_cases,
            -float(row.round_score),
            int(rnd.round_index),
            str(row.submission_id),
        )
        eligible_entries.append((priority, row, view))

    eligible_entries.sort(key=lambda item: item[0])
    chosen_owners: set[str] = set()
    ready_items: list[GeneratorFrontierAffectedDatasetView] = []
    capped_items: list[GeneratorFrontierAffectedDatasetView] = []
    for _priority, row, view in eligible_entries:
        if row.owner_key in chosen_owners:
            affected_skipped.append(
                view.model_copy(
                    update={
                        "disposition": "owner_already_selected",
                        "detail": (
                            "owner already has a higher-priority affected submission "
                            "in this recovery batch"
                        ),
                    }
                )
            )
            continue
        chosen_owners.add(row.owner_key)
        if len(ready_items) < max_datasets:
            ready_items.append(view)
        else:
            capped_items.append(
                view.model_copy(
                    update={
                        "disposition": "capped",
                        "detail": (
                            f"eligible, deferred by max_datasets={max_datasets} bound"
                        ),
                    }
                )
            )

    items = [*ready_items, *capped_items, *affected_skipped, *skipped_items]
    return GeneratorFrontierAffectedReport(
        dry_run=True,
        counted_columns=settings.counted_columns,
        challenger_columns=settings.challenger_columns,
        top_n_cutoff_score=top_n_cutoff,
        max_datasets=max_datasets,
        min_round_index=min_round_index,
        max_round_index=max_round_index,
        include_no_frontier_lane=include_no_frontier_lane,
        blockers=_reselection_blockers(settings),
        affected_count=len(ready_items) + len(capped_items) + len(affected_skipped),
        eligible_count=len(ready_items) + len(capped_items),
        selected_count=len(ready_items),
        capped_count=len(capped_items),
        items=items,
    )


async def execute_frontier_affected_reselection(
    session: AsyncSession,
    *,
    settings: GeneratorCompetitionSettings,
    reason: str,
    actor: str,
    now: datetime,
    max_datasets: int = DEFAULT_FRONTIER_RESELECT_DATASETS,
    min_round_index: int | None = None,
    max_round_index: int | None = None,
    include_no_frontier_lane: bool = False,
    submission_ids: Sequence[UUID] | None = None,
) -> GeneratorFrontierAffectedReport:
    """Queue a bounded batch of broken-oracle-affected datasets for priority
    exploration re-selection (caller commits).

    Records an audited ``broken_oracle_reselect`` ``GeneratorOperatorAction``
    per selected submission while keeping ``round_score`` and
    ``round_scored_index`` intact. ``select_round_columns`` places pending
    re-selected submissions ahead of ordinary stale owners in
    ``exploration_pool`` without competing for never-scored family-head seats,
    blanking public scores, touching live ledger verdicts, or preventing a
    late-settling oracle from restoring the score on the prior round.
    """
    from ditto.api_server.generator_rounds import _in_flight_submissions
    from ditto.db.queries.generator import record_operator_action

    plan = await plan_frontier_affected_reselection(
        session,
        settings=settings,
        now=now,
        max_datasets=max_datasets,
        min_round_index=min_round_index,
        max_round_index=max_round_index,
        include_no_frontier_lane=include_no_frontier_lane,
        submission_ids=submission_ids,
    )
    if plan.blockers:
        raise FrontierRejected("; ".join(plan.blockers))

    ready_by_id = {
        item.submission_id: item for item in plan.items if item.disposition == "ready"
    }
    in_flight = await _in_flight_submissions(session) if ready_by_id else {}
    ready_round_indexes = sorted(
        {
            int(item.last_round_index)
            for item in ready_by_id.values()
            if item.last_round_index is not None
        }
    )
    live_oracle_rounds = await live_oracle_round_indexes(
        session, ready_round_indexes, now=now
    )
    reselected: set[UUID] = set()
    stale: dict[UUID, str] = {}

    for sid in sorted(ready_by_id):
        item = ready_by_id[sid]
        sub = await session.get(
            GeneratorSubmission, sid, with_for_update=True, populate_existing=True
        )
        if (
            sub is None
            or sub.status != "active"
            or sub.qualified_at is None
            or sub.copy_held_at is not None
            or sub.public_default
        ):
            stale[sid] = "submission is no longer an active qualified miner generator"
            continue
        if sub.round_score is None or sub.round_scored_index != item.last_round_index:
            stale[sid] = (
                "submission round score changed concurrently; re-run dry-run report"
            )
            continue
        if sid in in_flight:
            stale[sid] = f"submission entered round {in_flight[sid]} concurrently"
            continue
        if (
            item.last_round_index is not None
            and item.last_round_index in live_oracle_rounds
        ):
            stale[sid] = (
                f"round {item.last_round_index} now has a live frontier oracle lease"
            )
            continue
        if await pending_broken_oracle_reselections(session, [sub]):
            stale[sid] = "submission already has a pending broken-oracle re-selection"
            continue
        record_operator_action(
            session,
            action=BROKEN_ORACLE_RESELECT_ACTION,
            subject=f"submission:{sub.submission_id}",
            actor=actor,
            reason=reason,
            detail={
                "previous_round_score": sub.round_score,
                "previous_round_scored_index": sub.round_scored_index,
                "column_id": item.column_id,
                "unsolved_cases": item.unsolved_cases,
                "column_cases": item.column_cases,
                "affected_reason": item.affected_reason,
                "max_datasets": max_datasets,
            },
        )
        reselected.add(sid)

    await session.flush()
    updated_items: list[GeneratorFrontierAffectedDatasetView] = []
    for item in plan.items:
        if item.submission_id in reselected:
            updated_items.append(
                item.model_copy(
                    update={
                        "disposition": "reselected",
                        "detail": (
                            "queued for priority exploration re-selection without "
                            "clearing round_score"
                        ),
                    }
                )
            )
        elif item.submission_id in stale:
            updated_items.append(
                item.model_copy(
                    update={
                        "disposition": "stale_guard",
                        "detail": stale[item.submission_id],
                    }
                )
            )
        else:
            updated_items.append(item)
    return plan.model_copy(
        update={
            "dry_run": False,
            "selected_count": len(reselected),
            "items": updated_items,
        }
    )


# --- views ------------------------------------------------------------------

# Visible-memory pairs an audit detail lists per case without a search.
MEMORY_LISTING_CAP = 200


def _audit_deadline(frontier: dict[str, Any]) -> datetime | None:
    opened = _parse(frontier.get("audit_opened_at"))
    if opened is None:
        return None
    return opened + timedelta(hours=int(frontier.get("audit_grace_hours") or 24))


def audit_views(row: GeneratorRound) -> list[GeneratorFrontierAuditView]:
    frontier = row.frontier or {}
    frozen = {column["column_id"]: column for column in row.columns or ()}
    attested = frontier.get("attested") or {}
    deadline = _audit_deadline(frontier)
    out: list[GeneratorFrontierAuditView] = []
    for column_id, audit in sorted((frontier.get("audits") or {}).items()):
        meta = frozen.get(column_id) or {}
        out.append(
            GeneratorFrontierAuditView(
                round_index=row.round_index,
                column_id=column_id,
                submission_id=(
                    UUID(meta["submission_id"]) if meta.get("submission_id") else None
                ),
                miner_hotkey=None
                if meta.get("public_default")
                else meta.get("miner_hotkey"),
                status=audit["status"],
                sample=list(audit["sample"]),
                attested_cases=len(attested.get(column_id, ())),
                invalid_case_ids=list(audit.get("invalid_case_ids") or ()),
                reason=audit.get("reason"),
                actor=audit.get("actor"),
                ruled_at=_parse(audit.get("ruled_at")),
                audit_deadline=deadline if audit["status"] == AUDIT_PENDING else None,
            )
        )
    return out


def _column_scores(columns: Iterable[dict[str, Any]]) -> dict[str, float]:
    return {column["column_id"]: float(column["pack"]["score"]) for column in columns}


def _escalation_view(
    frontier: dict[str, Any], timeout: timedelta
) -> GeneratorFrontierEscalationView | None:
    escalation = frontier.get("escalation")
    if not escalation:
        return None
    created = _parse(escalation.get("created_at"))
    return GeneratorFrontierEscalationView(
        agent_id=UUID(escalation["agent_id"]),
        solve_threshold=float(escalation["solve_threshold"]),
        oracle_failed=int(escalation.get("oracle_failed") or 0),
        selected=list(escalation.get("selected") or ()),
        skipped_columns=dict(escalation.get("skipped_columns") or {}),
        attempts=int(escalation.get("attempts") or 0),
        deadline=(
            created + timeout
            if created is not None and in_escalation(frontier)
            else None
        ),
        outcome=str(escalation.get("outcome") or "pending"),
        validator_hotkey=escalation.get("validator_hotkey"),
        run_id=escalation.get("run_id"),
        recorded_at=_parse(escalation.get("recorded_at")),
        passed=list(escalation.get("passed") or ()),
        results=list(escalation.get("results") or ()),
    )


def frontier_view(
    row: GeneratorRound,
    *,
    oracle_image_unavailable: bool | None = None,
    oracle_running: bool = False,
) -> GeneratorFrontierView | None:
    frontier = row.frontier
    if not frontier:
        return None
    oracle = frontier.get("oracle")
    oracle_view = None
    if oracle:
        threshold = float(frontier.get("solve_threshold") or 0.5)
        results = list(oracle["results"])
        oracle_view = GeneratorFrontierOracleView(
            validator_hotkey=oracle["validator_hotkey"],
            run_id=oracle["run_id"],
            recorded_at=datetime.fromisoformat(oracle["recorded_at"]),
            passed=sum(
                1 for r in results if not r["fault"] and r["score"] >= threshold
            ),
            failed=sum(1 for r in results if not r["fault"] and r["score"] < threshold),
            faulted=sum(1 for r in results if r["fault"]),
            results=results,
        )
    created = datetime.fromisoformat(frontier["created_at"])
    timeout = timedelta(hours=int(frontier.get("oracle_timeout_hours") or 12))
    pending = frontier.get("state") == STATE_ORACLE_PENDING and not in_escalation(
        frontier
    )
    base = frontier.get("base_columns")
    state = frontier["state"]
    hold_reason: str | None = None
    if state != STATE_SETTLED:
        hold_reason = frontier.get("held_reason")
        if (
            hold_reason == ORACLE_SCREENED_IMAGE_UNAVAILABLE
            and oracle_image_unavailable is False
        ):
            hold_reason = None
        if hold_reason is None and (
            state == STATE_AUDIT_PENDING or bool(oracle_image_unavailable)
        ):
            hold_reason = frontier_hold_reason(
                row,
                now=datetime.now(UTC),
                oracle_running=oracle_running,
                oracle_image_unavailable=bool(oracle_image_unavailable),
            )
    return GeneratorFrontierView(
        round_index=row.round_index,
        state=state,
        oracle_agent_id=UUID(frontier["oracle_agent_id"]),
        oracle_model=oracle_run_model(
            frontier,
            bench_version=(
                LEGACY_ROUND_BENCH_VERSION
                if row.bench_version is None
                else int(row.bench_version)
            ),
        ),
        frontier_weight=float(frontier["frontier_weight"]),
        audit_cases=int(frontier.get("audit_cases") or 0),
        candidates=list(frontier.get("candidates") or ()),
        oracle_attempts=int(frontier.get("oracle_attempts") or 0),
        oracle_deadline=created + timeout if pending else None,
        oracle=oracle_view,
        escalation=_escalation_view(frontier, timeout),
        attested=dict(frontier.get("attested") or {}),
        audits=audit_views(row),
        applied=frontier.get("applied"),
        column_scores=_column_scores((row.score or {}).get("columns", ())),
        base_column_scores=_column_scores(base) if base is not None else None,
        created_at=created,
        settled_at=_parse(frontier.get("settled_at")),
        settle_reason=frontier.get("settle_reason"),
        hold_reason=hold_reason,
    )


async def pending_audits(
    session: AsyncSession,
    *,
    include_ruled: bool = False,
    limit: int = 50,
    offset: int = 0,
) -> tuple[list[GeneratorFrontierAuditView], int]:
    """One page of frontier audits awaiting an operator ruling, oldest round
    first, and the total. Only rounds with an open frontier lane are read, so
    the whole queue is small (a few columns per unsettled round)."""
    stmt = (
        select(GeneratorRound)
        .options(*_SCAN_DEFERRED)
        .where(GeneratorRound.status == "scored")
        .order_by(GeneratorRound.round_index)
    )
    stmt = stmt.where(
        _open_frontier() if include_ruled else _open_frontier(STATE_AUDIT_PENDING)
    )
    out: list[GeneratorFrontierAuditView] = []
    for row in await session.scalars(stmt):
        out.extend(
            audit
            for audit in audit_views(row)
            if include_ruled or audit.status == AUDIT_PENDING
        )
    return out[offset : offset + limit], len(out)


def _pairs_by_user(pack: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    out: dict[str, list[dict[str, Any]]] = {}
    for wave_index, wave in enumerate(pack.get("memory_waves") or ()):
        for pair in wave.get("pairs") or ():
            out.setdefault(wave.get("user_id") or "", []).append(
                {**pair, "wave": wave_index}
            )
    return out


def _pair_view(pair: dict[str, Any]) -> GeneratorFrontierMemoryPair:
    return GeneratorFrontierMemoryPair(
        pair_id=pair["pair_id"],
        timestamp=pair.get("timestamp", ""),
        wave=int(pair["wave"]),
        prompt=pair.get("prompt", ""),
        response=pair.get("response", ""),
    )


def audit_case_views(
    row: GeneratorRound,
    dataset: bytes,
    *,
    column_id: str,
    case_ids: Sequence[str],
    query: str | None = None,
) -> list[GeneratorFrontierCaseView]:
    """The audited cases as the generator wrote them, decoded from the
    round's stored dataset (``challenge.EncodeRoundDataset``)."""
    document = json.loads(dataset)
    pack = next(
        (
            column["pack"]
            for column in document.get("columns", ())
            if column["column_id"] == column_id
        ),
        None,
    )
    if pack is None:
        raise FrontierRejected(f"column {column_id} is not in the round dataset")
    by_user = _pairs_by_user(pack)
    verdicts = {
        case["case_id"]: case
        for column in (row.score or {}).get("columns", ())
        if column["column_id"] == column_id
        for case in column["pack"].get("cases", ())
    }
    oracle = {
        r["case_id"]: r
        for r in ((row.frontier or {}).get("oracle") or {}).get("results", ())
    }
    cases = {case["id"]: case for case in pack.get("cases", ())}
    needle = (query or "").strip().lower()
    out: list[GeneratorFrontierCaseView] = []
    for round_case_id in case_ids:
        case = cases.get(round_case_id.split("/", 1)[-1])
        if case is None:
            raise FrontierRejected(f"case {round_case_id} is not in its pack")
        run_after = int(case.get("run_after_wave") or 0)
        visible = [
            pair
            for pair in by_user.get(case.get("user_id") or "", ())
            if pair["wave"] <= run_after
        ]
        evidence_ids = set(case.get("evidence_pair_ids") or ())
        matches = [
            pair
            for pair in visible
            if not needle
            or needle in pair.get("prompt", "").lower()
            or needle in pair.get("response", "").lower()
        ]
        verdict = verdicts.get(round_case_id) or {}
        oracle_result = oracle.get(round_case_id)
        out.append(
            GeneratorFrontierCaseView(
                case_id=round_case_id,
                question=case.get("question", ""),
                expected_answer=case.get("expected_answer", ""),
                answer_kind=case.get("answer_kind"),
                answer_items=list(case.get("answer_items") or ()),
                accept_any=list(case.get("accept_any") or ()),
                distractor_answers=list(case.get("distractor_answers") or ()),
                forbidden_answer=case.get("forbidden_answer"),
                dump_guard=list(case.get("dump_guard") or ()),
                user_id=case.get("user_id") or "",
                run_after_wave=run_after,
                evidence=[
                    _pair_view(pair)
                    for pair in visible
                    if pair["pair_id"] in evidence_ids
                ],
                visible_pairs=len(visible),
                memory_matches=[
                    _pair_view(pair) for pair in matches[:MEMORY_LISTING_CAP]
                ],
                memory_truncated=len(matches) > MEMORY_LISTING_CAP,
                panel_mean_score=verdict.get("mean_score"),
                panel_solvers=verdict.get("solvers"),
                panel_size=verdict.get("panel_size"),
                oracle_score=oracle_result["score"] if oracle_result else None,
                oracle_fault=oracle_result["fault"] if oracle_result else None,
            )
        )
    return out
