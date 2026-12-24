"""Validator lane for generator-competition round panel runs.

A running round (``ditto.api_server.generator_rounds``) needs every panel agent
run on its round dataset. Validators that advertise the scorer's
``generator_rounds`` capability poll ``POST /validator/generator-round-job``
with a free slot. Platform picks the next panel agent with no result and no
live lease, re-leases that agent's own ``validator_tickets`` row with purpose
``generator_round`` (the continual-retest re-lease rails: one lease per slot,
the V13 scorer pin for a v13 round, finalized agents only, the agent's retry
budget untouched), and returns the job with the round dataset's digest and the
ticket's inference capability. Every lease runs at the round's frozen bench
version (``generator_rounds.round_bench_version``) and goes only to a
validator whose scorer is verified for that version, so an activation
mid-round never moves a round to another contract. The validator downloads
the dataset through the private-dataset route, runs it with dittobench-api's
``generator-round-v1`` mode, and posts signed per-case results to
``/validator/agent/{id}/generator-round-score``. The results enter only the
round matrix; no agent score row is ever written by this lane.

The same router serves round-commitment publication. Validators advertising
``round_commitments`` poll ``POST /validator/generator-round-commitment-job``;
Platform elects up to three per committed round in a stable per-round order
(``generator_rounds.elect_commitment_publishers``) and hands each the exact
``dgr1:{round}:{commitment}`` payload. The validator publishes it with
``Commitments.set_commitment`` from its own Pylon identity, reads it back, and
posts the outcome to ``/validator/generator-round-commitment-report``.
Publication is best effort and never gates a round opening. Bench v16+ dueling
seasons use the same rails: validators advertising ``season_commitments`` poll
``POST /validator/dueling-season-commitment-job`` and publish
``dds1:{season}:{commitment}`` (``dueling_season_commitments``), reporting to
``/validator/dueling-season-commitment-report``.
"""

from __future__ import annotations

import logging
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Header, HTTPException, Request, Response
from sqlalchemy import select

from ditto.api_models.benchmark_contract import benchmark_contract
from ditto.api_models.generator_round_validator import (
    GENERATOR_FRONTIER_ORACLE_DATASET_MODE,
    LEGACY_ROUND_BENCH_VERSION,
    DuelingSeasonCommitmentJobRequest,
    DuelingSeasonCommitmentJobResponse,
    DuelingSeasonCommitmentReportRequest,
    DuelingSeasonCommitmentReportResponse,
    GeneratorRoundCommitmentJobRequest,
    GeneratorRoundCommitmentJobResponse,
    GeneratorRoundCommitmentReportRequest,
    GeneratorRoundCommitmentReportResponse,
    GeneratorRoundFailRequest,
    GeneratorRoundFailResponse,
    GeneratorRoundJobRequest,
    GeneratorRoundJobResponse,
    GeneratorRoundScoreRequest,
    GeneratorRoundScoreResponse,
)
from ditto.api_models.inference_concurrency_settings import (
    MAX_CHAT_TOKEN_BUDGET,
    InferenceConcurrencySettings,
)
from ditto.api_models.ticket_status import TicketPurpose, TicketStatus
from ditto.api_server import popi as popi_lane
from ditto.api_server.config import InferenceProxyConfig
from ditto.api_server.dueling_season_commitments import (
    SeasonCommitmentReportRejected,
    claim_season_commitment_publication,
    record_season_commitment_report,
)
from ditto.api_server.endpoints import validator as v
from ditto.api_server.generator_competition import load_settings
from ditto.api_server.generator_frontier import (
    FrontierRejected,
    in_escalation,
    is_oracle_run,
    note_oracle_lease,
    oracle_capable,
    oracle_column_cases,
    oracle_lease_inference_refusal,
    oracle_model_capable,
    oracle_round,
    oracle_run_agent,
    oracle_run_cases,
    oracle_run_model,
    oracle_screened_image_refusal,
    record_oracle_results,
)
from ditto.api_server.generator_prescreens import (
    RunOutcome,
    batch_settings,
    discrimination_floor,
    drop_ineligible_prescreen_agents,
    get_prescreen,
    is_prescreen_index,
    pending_prescreen_agents,
    prescreen_case_ids,
    prescreen_for_dataset,
    record_prescreen_result,
    running_prescreen,
    seated_panel,
    validate_prescreen_results,
)
from ditto.api_server.generator_rounds import (
    CommitmentReportRejected,
    RoundSubmissionRejected,
    active_panel,
    claim_commitment_publication,
    drop_ineligible_panel_agents,
    pending_panel_agents,
    record_commitment_report,
    record_panel_result,
    round_bench_version,
    round_case_ids,
    round_column_capacity,
    round_column_cases,
    round_for_dataset,
    round_lease_cutoff,
    round_seconds_left,
    running_round,
    validate_round_results,
)
from ditto.api_server.generator_single_pass import (
    KIND_PRESCREEN,
    KIND_SINGLE_PASS,
    OracleRejected,
    oracle_work,
    record_oracle_answers,
    single_pass_active,
)
from ditto.api_server.generator_single_pass import (
    note_oracle_lease as note_single_pass_oracle_lease,
)
from ditto.api_server.inference_concurrency_settings import resolved_proxy_config
from ditto.db.models import (
    Agent,
    GeneratorPrescreen,
    GeneratorPrescreenAttempt,
    GeneratorRound,
    GeneratorRoundAttempt,
    ValidatorHeartbeat,
    ValidatorTicket,
)
from ditto.db.queries.inference import ensure_inference_grant, revoke_ticket_inference
from ditto.db.queries.tickets import (
    finish_generator_round_ticket,
    issue_generator_round_ticket,
)
from ditto.db.queries.validator_auth import nonce_expires_at

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/validator", tags=["validator"])

# A round panel run is a few generator columns of memory cases, far shorter
# than a full benchmark; this bounds a lease the validator never answers.
ROUND_TICKET_TTL = timedelta(minutes=90)


def _generator_round_runtime(settings: InferenceConcurrencySettings) -> dict[str, Any]:
    """The lease runtime for a generator-round run, with no memory factor.

    SN-500 step 2's P95 memory factor scores a miner's harness. A generator
    round measures a generator's pack, so its runs record and apply nothing.
    """
    return settings.benchmark_runtime.model_copy(
        update={"memory_factor_posture": "off"}
    ).model_dump(mode="json")


def round_ticket_seed(row: GeneratorRound | GeneratorPrescreen) -> int:
    """The positive placeholder seed ``/v2/score`` requires. The round dataset,
    not this number, determines every case."""
    assert row.seed is not None
    return int(row.seed[:15], 16) + 1


def _no_work() -> Response:
    return Response(status_code=204, headers={"Cache-Control": "no-store"})


def _round_column_capacity(
    heartbeat: ValidatorHeartbeat | None,
    *,
    now: datetime,
    bench_version: int = LEGACY_ROUND_BENCH_VERSION,
) -> int | None:
    """The largest round column this validator can run at ``bench_version``
    (see :func:`generator_rounds.round_column_capacity`)."""
    return round_column_capacity(heartbeat, now=now, bench_version=bench_version)


async def _verify_signed(
    *,
    request: Request,
    chain: v.ChainClient,
    hotkey: str,
    message: bytes,
    signature: str,
    requested_at: datetime | None,
    what: str,
) -> datetime:
    if not v._verify_signature(hotkey, message, signature):
        raise v.ValidatorAuthError(f"{what} signature did not verify")
    now = datetime.now(UTC)
    if requested_at is not None and (
        abs(now - requested_at.astimezone(UTC)) > v._JOB_REQUEST_MAX_AGE
    ):
        raise HTTPException(status_code=409, detail=f"{what} timestamp is stale")
    config = request.app.state.config
    await v._assert_validator_permitted(
        chain,
        config.chain.netuid,
        hotkey,
        network=config.chain.subtensor_network,
    )
    return now


@router.post(
    "/generator-round-job",
    response_model=GeneratorRoundJobResponse,
    responses={204: {"description": "No round panel run is claimable."}},
)
async def request_generator_round_job(
    payload: GeneratorRoundJobRequest,
    request: Request,
    response: Response,
    chain: v.ChainDep,
    session: v.SessionDep,
    x_validator_hotkey: Annotated[str | None, Header()] = None,
) -> GeneratorRoundJobResponse | Response:
    """Lease the next round panel run onto this validator slot, if any."""
    response.headers["Cache-Control"] = "no-store"
    if x_validator_hotkey != payload.validator_hotkey:
        raise v.ValidatorAuthError("round job header does not match signed hotkey")
    now = await _verify_signed(
        request=request,
        chain=chain,
        hotkey=payload.validator_hotkey,
        message=payload.signing_message(),
        signature=payload.signature,
        requested_at=payload.requested_at,
        what="round job",
    )
    config = request.app.state.config
    inference_config = await resolved_proxy_config(
        request.app.state, config.inference_proxy
    )
    inference_settings = await request.app.state.inference_concurrency_settings.resolve(
        getattr(request.app.state, "session_maker", None)
    )
    slot_settings = await v._validator_slot_settings(request)
    async with session.begin():
        await v._assert_validator_compatible(
            session,
            validator_hotkey=payload.validator_hotkey,
            now=now,
            config=config.validator_compatibility,
        )
        try:
            await v.consume_validator_nonce(
                session,
                nonce=payload.nonce,
                validator_hotkey=payload.validator_hotkey,
                now=now,
                expires_at=nonce_expires_at(
                    now=now,
                    requested_at=payload.requested_at,
                    max_age=v._JOB_REQUEST_MAX_AGE,
                ),
            )
        except v.ValidatorRequestReplayError as exc:
            raise HTTPException(409, "round job nonce has already been used") from exc
        resolved = await load_settings(session)
        settings = resolved.settings
        # Rounds stop with the competition and with PoPI's single-pass gate;
        # the single-pass lane has its own switch and runs under both.
        popi_settings, _ = await popi_lane.load_settings(session)
        rounds_open = (
            settings.mode != "off"
            and settings.validator_rounds_enabled
            and not popi_settings.single_pass_generator_gate
        )
        if not rounds_open and not single_pass_active(settings):
            return _no_work()
        current = await running_round(session) if rounds_open else None
        heartbeat = await session.get(ValidatorHeartbeat, payload.validator_hotkey)
        panel_possible = (
            current is not None
            and _round_column_capacity(
                heartbeat, now=now, bench_version=round_bench_version(current)
            )
            is not None
        )
    job: GeneratorRoundJobResponse | None = None
    if panel_possible:
        # The nonce is consumed and committed above. Read the chain head for
        # the lease cutoff only for a request that passed the cheap
        # rejections, and outside any transaction, so neither a row lock nor
        # a pooled connection spans the RPC. It is read on whichever process
        # serves the request because the round loop runs on one role only and
        # its last read can be stale. An unreadable chain declines the panel
        # lease; the validator polls again. The oracle lease below never
        # reads the head, so it is still tried.
        try:
            head = await chain.read_epoch_schedule(config.chain.netuid)
        except Exception as exc:  # noqa: BLE001 - any read failure declines
            logger.warning("generator round lease: chain head unreadable: %s", exc)
        else:
            job = await _lease_panel_job(
                session,
                request=request,
                payload=payload,
                now=now,
                head=head,
                inference_config=inference_config,
                inference_settings=inference_settings,
                slot_settings=slot_settings,
            )
    if job is None and rounds_open:
        job = await _lease_oracle_job(
            session,
            request=request,
            payload=payload,
            now=now,
            inference_config=inference_config,
            inference_settings=inference_settings,
            slot_settings=slot_settings,
        )
    if job is None:
        job = await _lease_prescreen_job(
            session,
            request=request,
            payload=payload,
            now=now,
            inference_config=inference_config,
            inference_settings=inference_settings,
            slot_settings=slot_settings,
            prescreens_open=rounds_open,
        )
    if job is None:
        job = await _lease_single_pass_oracle_job(
            session,
            request=request,
            payload=payload,
            now=now,
            inference_config=inference_config,
            inference_settings=inference_settings,
            slot_settings=slot_settings,
        )
    if job is None:
        return _no_work()
    logger.info(
        "issued generator round job round=%s agent=%s validator=%s slot=%s "
        "bench_version=%s mode=%s",
        job.round_index,
        job.agent_id,
        payload.validator_hotkey,
        job.slot_id,
        job.bench_version,
        job.dataset_mode,
    )
    return job


async def _lease_panel_job(
    session,  # type: ignore[no-untyped-def]
    *,
    request: Request,
    payload: GeneratorRoundJobRequest,
    now: datetime,
    head,  # type: ignore[no-untyped-def]
    inference_config,  # type: ignore[no-untyped-def]
    inference_settings,  # type: ignore[no-untyped-def]
    slot_settings,  # type: ignore[no-untyped-def]
) -> GeneratorRoundJobResponse | None:
    """Lease the running round's next pending panel agent, or None."""
    async with session.begin():
        # Re-read under this transaction: the heartbeat feeds slot selection,
        # and the settings may have changed while the chain was being read.
        resolved = await load_settings(session)
        settings = resolved.settings
        if settings.mode == "off" or not settings.validator_rounds_enabled:
            return None
        heartbeat = await session.get(ValidatorHeartbeat, payload.validator_hotkey)
        # Locked so concurrent polls pick pending agents one at a time: the
        # second sees the first's committed attempt instead of leasing the
        # same panel agent.
        row = await running_round(session, for_update=True)
        if row is None or row.dataset_sha256 is None:
            return None
        # The round's frozen contract, not the active one: a round opened
        # under one version finishes under it.
        bench_version = round_bench_version(row)
        capacity = _round_column_capacity(
            heartbeat, now=now, bench_version=bench_version
        )
        if capacity is None:
            return None
        if round_column_cases(row) > capacity:
            # A validator (or scorer) released before this column size would
            # refuse the job; leasing it would strand the panel agent until
            # the ticket expired.
            return None
        # A panel agent banned or held since the round opened is dropped
        # (never leased), which may void or close the round outright.
        await drop_ineligible_panel_agents(session, row, now=now)
        if row.status != "running":
            return None
        slot = await v._idle_retest_slot(
            session,
            heartbeat=heartbeat,
            slot_settings=slot_settings,
            validator_hotkey=payload.validator_hotkey,
            now=now,
            # Rounds may take any free slot below the validator's allowance,
            # including the ones the reservation holds back from other lanes.
            lane="round",
            round_reservation_active=True,
            requested_slot_id=payload.slot_id,
        )
        if slot is None:
            return None
        left = round_seconds_left(row, head)
        # A head the round cannot place (before it opened) declines too.
        cutoff = round_lease_cutoff(len(round_case_ids(row)))
        if left is None or left < cutoff.total_seconds():
            return None
        ticket: ValidatorTicket | None = None
        for agent_id in await pending_panel_agents(session, row, now=now):
            ticket = await issue_generator_round_ticket(
                session,
                agent_id=agent_id,
                validator_hotkey=payload.validator_hotkey,
                now=now,
                ttl=ROUND_TICKET_TTL,
                seed=round_ticket_seed(row),
                dataset_sha256=row.dataset_sha256,
                slot_id=slot,
                bench_version=bench_version,
            )
            if ticket is not None:
                break
        if ticket is None:
            return None
        agent = await session.get(Agent, ticket.agent_id)
        assert agent is not None
        grant = await ensure_inference_grant(
            session, ticket=ticket, config=inference_config
        )
        if grant is None:
            raise HTTPException(503, "ticket inference capability is unavailable")
        session.add(
            GeneratorRoundAttempt(
                round_index=row.round_index,
                agent_id=ticket.agent_id,
                validator_hotkey=payload.validator_hotkey,
                ticket_deadline=ticket.deadline,
                slot_id=ticket.slot_id,
                status="leased",
                issued_at=now,
            )
        )
        contract = benchmark_contract(bench_version)
        job = GeneratorRoundJobResponse(
            round_index=row.round_index,
            agent_id=agent.agent_id,
            slot_id=ticket.slot_id,
            miner_hotkey=agent.miner_hotkey,
            sha256=agent.sha256,
            deadline=ticket.deadline,
            bench_version=bench_version,
            dataset_sha256=row.dataset_sha256,
            seed=round_ticket_seed(row),
            run_size="full",
            case_count=len(round_case_ids(row)),
            minimum_screening_policy_version=contract.minimum_screening_policy_version,
            requires_screened_image=contract.requires_screened_image,
            benchmark_runtime=_generator_round_runtime(inference_settings),
            inference=v._inference_grant_offer(
                request=request, grant=grant, bench_version=bench_version
            ),
        )
    return job


async def _lease_prescreen_job(
    session,  # type: ignore[no-untyped-def]
    *,
    prescreens_open: bool,
    request: Request,
    payload: GeneratorRoundJobRequest,
    now: datetime,
    inference_config,  # type: ignore[no-untyped-def]
    inference_settings,  # type: ignore[no-untyped-def]
    slot_settings,  # type: ignore[no-untyped-def]
) -> GeneratorRoundJobResponse | None:
    """Lease the running pre-screen batch's next pending panel agent, or None.

    Tried after the round's panel and oracle leases, so a batch never takes a
    slot a round needs. The job is a round job: its ``round_index`` is the
    batch's (at or above ``PRESCREEN_INDEX_BASE``), and the score and fail
    endpoints route it back to the batch.
    """
    async with session.begin():
        resolved = await load_settings(session)
        settings = resolved.settings
        kinds: list[str] = []
        if (
            prescreens_open
            and settings.mode != "off"
            and settings.validator_rounds_enabled
            and settings.prescreen_enabled
        ):
            kinds.append(KIND_PRESCREEN)
        if single_pass_active(settings):
            kinds.append(KIND_SINGLE_PASS)
        if not kinds:
            return None
        heartbeat = await session.get(ValidatorHeartbeat, payload.validator_hotkey)
        row = await running_prescreen(session, for_update=True, kinds=tuple(kinds))
        if row is None or row.dataset_sha256 is None:
            return None
        capacity = _round_column_capacity(
            heartbeat, now=now, bench_version=row.bench_version
        )
        if capacity is None or row.cases_per_column > capacity:
            return None
        case_count = len(prescreen_case_ids(row))
        left = row.expires_at - now
        if left < round_lease_cutoff(case_count):
            # The run could not finish before the batch expires.
            return None
        # A panel agent banned or held since the batch opened is dropped
        # (never leased), which may void the batch or send it to scoring.
        await drop_ineligible_prescreen_agents(session, row, now=now)
        if row.status != "running":
            return None
        slot = await v._idle_retest_slot(
            session,
            heartbeat=heartbeat,
            slot_settings=slot_settings,
            validator_hotkey=payload.validator_hotkey,
            now=now,
            lane="round",
            round_reservation_active=True,
            requested_slot_id=payload.slot_id,
        )
        if slot is None:
            return None
        ticket: ValidatorTicket | None = None
        for agent_id in await pending_prescreen_agents(session, row, now=now):
            ticket = await issue_generator_round_ticket(
                session,
                agent_id=agent_id,
                validator_hotkey=payload.validator_hotkey,
                now=now,
                ttl=ROUND_TICKET_TTL,
                seed=round_ticket_seed(row),
                dataset_sha256=row.dataset_sha256,
                slot_id=slot,
                bench_version=row.bench_version,
            )
            if ticket is not None:
                break
        if ticket is None:
            return None
        agent = await session.get(Agent, ticket.agent_id)
        assert agent is not None
        grant = await ensure_inference_grant(
            session, ticket=ticket, config=inference_config
        )
        if grant is None:
            raise HTTPException(503, "ticket inference capability is unavailable")
        session.add(
            GeneratorPrescreenAttempt(
                prescreen_index=row.prescreen_index,
                agent_id=ticket.agent_id,
                validator_hotkey=payload.validator_hotkey,
                ticket_deadline=ticket.deadline,
                slot_id=ticket.slot_id,
                status="leased",
                issued_at=now,
            )
        )
        contract = benchmark_contract(row.bench_version)
        return GeneratorRoundJobResponse(
            round_index=row.prescreen_index,
            agent_id=agent.agent_id,
            slot_id=ticket.slot_id,
            miner_hotkey=agent.miner_hotkey,
            sha256=agent.sha256,
            deadline=ticket.deadline,
            bench_version=row.bench_version,
            dataset_sha256=row.dataset_sha256,
            seed=round_ticket_seed(row),
            run_size="full",
            case_count=case_count,
            minimum_screening_policy_version=contract.minimum_screening_policy_version,
            requires_screened_image=contract.requires_screened_image,
            benchmark_runtime=_generator_round_runtime(inference_settings),
            inference=v._inference_grant_offer(
                request=request, grant=grant, bench_version=row.bench_version
            ),
        )


async def _record_prescreen_score(
    session,  # type: ignore[no-untyped-def]
    *,
    agent_id: UUID,
    payload: GeneratorRoundScoreRequest,
    ticket: ValidatorTicket,
    now: datetime,
) -> RunOutcome:
    """Accept one panel agent's signed results for a pre-screen batch."""
    found = await prescreen_for_dataset(session, payload.dataset_sha256)
    if found is None or found.prescreen_index != payload.round_index:
        raise HTTPException(409, "pre-screen results name another batch")
    row = await get_prescreen(session, found.prescreen_index, for_update=True)
    assert row is not None
    if ticket.bench_version != row.bench_version:
        raise HTTPException(409, "round lease names another bench version")
    attempt = await session.get(
        GeneratorPrescreenAttempt,
        (
            row.prescreen_index,
            agent_id,
            payload.validator_hotkey,
            payload.ticket_deadline,
        ),
    )
    if attempt is not None and attempt.column_id is not None:
        return await _record_single_pass_oracle(
            session, row=row, attempt=attempt, payload=payload, ticket=ticket, now=now
        )
    if row.status != "running":
        raise HTTPException(409, f"pre-screen is {row.status}; results are closed")
    if agent_id not in {UUID(slot["agent_id"]) for slot in row.panel}:
        raise HTTPException(409, "agent is not on this pre-screen's panel")
    if agent_id not in {UUID(slot["agent_id"]) for slot in seated_panel(row)}:
        raise HTTPException(409, "agent was dropped from this pre-screen's panel")
    try:
        validate_prescreen_results(row, payload.results)
    except RoundSubmissionRejected as exc:
        raise HTTPException(422, str(exc)) from exc
    await revoke_ticket_inference(session, ticket=ticket, now=now)
    finish_generator_round_ticket(ticket)
    return await record_prescreen_result(
        session,
        row,
        agent_id=agent_id,
        validator_hotkey=payload.validator_hotkey,
        ticket_deadline=payload.ticket_deadline,
        run_id=payload.run_id,
        results=payload.results,
        signature=payload.signature,
        now=now,
    )


async def _record_single_pass_oracle(
    session,  # type: ignore[no-untyped-def]
    *,
    row: GeneratorPrescreen,
    attempt: GeneratorPrescreenAttempt,
    payload: GeneratorRoundScoreRequest,
    ticket: ValidatorTicket,
    now: datetime,
) -> RunOutcome:
    """Accept the oracle's signed answers on one scored single-pass column. The
    next tick rescores the generator with them. A run whose model calls failed
    upstream is refused, as it is for a round."""
    assert attempt.column_id is not None
    if attempt.status != "leased":
        raise HTTPException(409, "oracle lease is not open")
    refusal = await oracle_lease_inference_refusal(
        session, ticket, since=attempt.issued_at
    )
    if refusal is not None:
        raise HTTPException(422, refusal)
    try:
        record_oracle_answers(
            row,
            attempt.column_id,
            payload.results,
            solve_threshold=(await batch_settings(session, row)).solve_threshold,
            receipt={
                "agent_id": str(attempt.agent_id),
                "validator_hotkey": payload.validator_hotkey,
                "run_id": payload.run_id,
                "signature": payload.signature,
                "recorded_at": now.isoformat(),
            },
        )
    except OracleRejected as exc:
        raise HTTPException(422, str(exc)) from exc
    await revoke_ticket_inference(session, ticket=ticket, now=now)
    finish_generator_round_ticket(ticket)
    attempt.status = "completed"
    attempt.finished_at = now
    return "accepted"


# Measured GLM-5.3-Flash frontier oracle runs spend ~430k-485k prompt tokens
# per candidate case across 2-3 turns on long-context packs. The default
# per-grant chat_token_budget (25M-40M) fits ~85-90 candidates, so 100+
# candidate rounds (e.g. R26151 with 187, R26152 with 191) exhaust their grant
# mid-run. Scale only the frontier oracle's grant token_budget with candidate
# count, clamped to MAX_CHAT_TOKEN_BUDGET (200M), without raising miner or
# panel grant budgets.
ORACLE_TOKENS_PER_CANDIDATE = 750_000


def _oracle_inference_config(
    inference_config: InferenceProxyConfig, candidate_count: int
) -> InferenceProxyConfig:
    if candidate_count <= 0:
        return inference_config
    budget = min(
        MAX_CHAT_TOKEN_BUDGET,
        max(
            inference_config.token_budget,
            candidate_count * ORACLE_TOKENS_PER_CANDIDATE,
        ),
    )
    if budget == inference_config.token_budget:
        return inference_config
    return replace(inference_config, token_budget=budget)


async def _lease_oracle_job(
    session,  # type: ignore[no-untyped-def]
    *,
    request: Request,
    payload: GeneratorRoundJobRequest,
    now: datetime,
    inference_config,  # type: ignore[no-untyped-def]
    inference_settings,  # type: ignore[no-untyped-def]
    slot_settings,  # type: ignore[no-untyped-def]
) -> GeneratorRoundJobResponse | None:
    """Lease the frontier oracle's run on a scored round's unsolved cases.

    Only once no panel run is claimable: a panel run must finish before its
    round's epochs end, an oracle run only within its timeout. The oracle is
    the round's configured reference agent on its own ``generator_round``
    ticket at the round's frozen bench version, leased only to a validator
    whose scorer runs ``generator-frontier-oracle-v1``. In the lane's
    escalation phase the same lease runs the escalation agent on the selected
    oracle-failed cases instead.
    """
    async with session.begin():
        settings = (await load_settings(session)).settings
        if settings.mode == "off" or not settings.validator_rounds_enabled:
            return None
        heartbeat = await session.get(ValidatorHeartbeat, payload.validator_hotkey)
        if not oracle_capable(heartbeat):
            return None

        def runnable(candidate: GeneratorRound) -> bool:
            # The panel path's bound, at the round's frozen bench version: the
            # scorer decodes and runs the round's columns, so the largest must
            # fit. Not the candidate total, which spans every column and may
            # legitimately exceed one column's size.
            version = round_bench_version(candidate)
            capacity = _round_column_capacity(heartbeat, now=now, bench_version=version)
            if capacity is None or oracle_column_cases(candidate) > capacity:
                return False
            # A round whose oracle answers on its own model (SN-496) needs a
            # scorer that pins that model's route.
            model = oracle_run_model(candidate.frontier, bench_version=version)
            return model is None or oracle_model_capable(heartbeat, model)

        # Skips rounds this validator cannot run, so an older incompatible
        # round never hides a younger one it can.
        row = await oracle_round(session, now=now, runnable=runnable)
        if row is None or row.dataset_sha256 is None or not runnable(row):
            return None
        bench_version = round_bench_version(row)
        slot = await v._idle_retest_slot(
            session,
            heartbeat=heartbeat,
            slot_settings=slot_settings,
            validator_hotkey=payload.validator_hotkey,
            now=now,
            lane="round",
            round_reservation_active=True,
            requested_slot_id=payload.slot_id,
        )
        if slot is None:
            return None
        frontier = row.frontier or {}
        # The oracle on every candidate, or in the escalation phase the
        # escalation agent on its selected oracle-failed cases.
        oracle_agent_id = UUID(oracle_run_agent(frontier))
        oracle_agent = await session.get(Agent, oracle_agent_id)
        image_refusal = oracle_screened_image_refusal(
            oracle_agent,
            bench_version=bench_version,
            agent_id=oracle_agent_id,
            label="escalation agent" if in_escalation(frontier) else "oracle agent",
        )
        if image_refusal is not None:
            logger.warning(
                "refusing to lease generator round oracle job round=%s agent=%s "
                "bench_version=%s: %s",
                row.round_index,
                oracle_agent_id,
                bench_version,
                image_refusal,
            )
            return None
        candidates = oracle_run_cases(frontier)
        ticket = await issue_generator_round_ticket(
            session,
            agent_id=oracle_agent_id,
            validator_hotkey=payload.validator_hotkey,
            now=now,
            ttl=ROUND_TICKET_TTL,
            seed=round_ticket_seed(row),
            dataset_sha256=row.dataset_sha256,
            slot_id=slot,
            bench_version=bench_version,
        )
        if ticket is None:
            return None
        agent = await session.get(Agent, ticket.agent_id)
        assert agent is not None
        grant = await ensure_inference_grant(
            session,
            ticket=ticket,
            config=_oracle_inference_config(inference_config, len(candidates)),
            model=oracle_run_model(frontier, bench_version=bench_version),
        )
        if grant is None:
            raise HTTPException(503, "ticket inference capability is unavailable")
        session.add(
            GeneratorRoundAttempt(
                round_index=row.round_index,
                agent_id=ticket.agent_id,
                validator_hotkey=payload.validator_hotkey,
                ticket_deadline=ticket.deadline,
                slot_id=ticket.slot_id,
                status="leased",
                issued_at=now,
                kind="oracle",
            )
        )
        note_oracle_lease(row)
        contract = benchmark_contract(bench_version)
        return GeneratorRoundJobResponse(
            round_index=row.round_index,
            agent_id=agent.agent_id,
            slot_id=ticket.slot_id,
            miner_hotkey=agent.miner_hotkey,
            sha256=agent.sha256,
            deadline=ticket.deadline,
            bench_version=bench_version,
            dataset_sha256=row.dataset_sha256,
            dataset_mode=GENERATOR_FRONTIER_ORACLE_DATASET_MODE,
            seed=round_ticket_seed(row),
            run_size="full",
            case_count=len(candidates),
            oracle_case_ids=candidates,
            minimum_screening_policy_version=contract.minimum_screening_policy_version,
            requires_screened_image=contract.requires_screened_image,
            benchmark_runtime=_generator_round_runtime(inference_settings),
            inference=v._inference_grant_offer(
                request=request, grant=grant, bench_version=bench_version
            ),
        )


async def _lease_single_pass_oracle_job(
    session,  # type: ignore[no-untyped-def]
    *,
    request: Request,
    payload: GeneratorRoundJobRequest,
    now: datetime,
    inference_config,  # type: ignore[no-untyped-def]
    inference_settings,  # type: ignore[no-untyped-def]
    slot_settings,  # type: ignore[no-untyped-def]
) -> GeneratorRoundJobResponse | None:
    """Lease the frontier oracle on one single-pass generator's unsolved cases
    (``generator_single_pass``, "Oracle"), or None.

    Tried last, so it never takes a slot a panel run needs. The job is the one
    :func:`_lease_oracle_job` issues for a round, on one column."""
    async with session.begin():
        settings = (await load_settings(session)).settings
        if not single_pass_active(settings):
            return None
        heartbeat = await session.get(ValidatorHeartbeat, payload.validator_hotkey)
        if not oracle_capable(heartbeat):
            return None

        def model_for(batch: GeneratorPrescreen) -> str | None:
            return oracle_run_model(
                {"oracle_model": settings.frontier_oracle_model},
                bench_version=batch.bench_version,
            )

        def runnable(batch: GeneratorPrescreen) -> bool:
            capacity = _round_column_capacity(
                heartbeat, now=now, bench_version=batch.bench_version
            )
            if capacity is None or batch.cases_per_column > capacity:
                return False
            model = model_for(batch)
            return model is None or oracle_model_capable(heartbeat, model)

        work = await oracle_work(
            session,
            settings,
            floor=await discrimination_floor(session),
            now=now,
            runnable=runnable,
        )
        if work is None or work.batch.dataset_sha256 is None:
            return None
        row, dataset_sha256 = work.batch, work.batch.dataset_sha256
        agent = await session.get(Agent, work.agent_id)
        refusal = oracle_screened_image_refusal(
            agent, bench_version=row.bench_version, agent_id=work.agent_id
        )
        if refusal is not None:
            logger.warning("refusing a single-pass oracle job: %s", refusal)
            return None
        slot = await v._idle_retest_slot(
            session,
            heartbeat=heartbeat,
            slot_settings=slot_settings,
            validator_hotkey=payload.validator_hotkey,
            now=now,
            lane="round",
            round_reservation_active=True,
            requested_slot_id=payload.slot_id,
        )
        if slot is None:
            return None
        ticket = await issue_generator_round_ticket(
            session,
            agent_id=work.agent_id,
            validator_hotkey=payload.validator_hotkey,
            now=now,
            ttl=ROUND_TICKET_TTL,
            seed=round_ticket_seed(row),
            dataset_sha256=dataset_sha256,
            slot_id=slot,
            bench_version=row.bench_version,
        )
        if ticket is None:
            return None
        assert agent is not None
        grant = await ensure_inference_grant(
            session,
            ticket=ticket,
            config=_oracle_inference_config(inference_config, len(work.cases)),
            model=model_for(row),
        )
        if grant is None:
            raise HTTPException(503, "ticket inference capability is unavailable")
        session.add(
            GeneratorPrescreenAttempt(
                prescreen_index=row.prescreen_index,
                agent_id=ticket.agent_id,
                validator_hotkey=payload.validator_hotkey,
                ticket_deadline=ticket.deadline,
                slot_id=ticket.slot_id,
                status="leased",
                issued_at=now,
                column_id=work.column_id,
            )
        )
        note_single_pass_oracle_lease(work)
        contract = benchmark_contract(row.bench_version)
        return GeneratorRoundJobResponse(
            round_index=row.prescreen_index,
            agent_id=agent.agent_id,
            slot_id=ticket.slot_id,
            miner_hotkey=agent.miner_hotkey,
            sha256=agent.sha256,
            deadline=ticket.deadline,
            bench_version=row.bench_version,
            dataset_sha256=dataset_sha256,
            dataset_mode=GENERATOR_FRONTIER_ORACLE_DATASET_MODE,
            seed=round_ticket_seed(row),
            run_size="full",
            case_count=len(work.cases),
            oracle_case_ids=work.cases,
            minimum_screening_policy_version=contract.minimum_screening_policy_version,
            requires_screened_image=contract.requires_screened_image,
            benchmark_runtime=_generator_round_runtime(inference_settings),
            inference=v._inference_grant_offer(
                request=request, grant=grant, bench_version=row.bench_version
            ),
        )


async def _open_round_ticket(
    session,  # type: ignore[no-untyped-def]
    *,
    agent_id: UUID,
    validator_hotkey: str,
    deadline: datetime,
    now: datetime,
) -> ValidatorTicket:
    """The open round lease the signed deadline names, at any bench version.
    Callers check the version against the round (:func:`_require_round_version`).
    """
    ticket = await session.scalar(
        select(ValidatorTicket)
        .where(
            ValidatorTicket.agent_id == agent_id,
            ValidatorTicket.validator_hotkey == validator_hotkey,
            ValidatorTicket.status == TicketStatus.ISSUED,
            ValidatorTicket.purpose == TicketPurpose.GENERATOR_ROUND,
            ValidatorTicket.deadline == deadline,
            ValidatorTicket.deadline > now,
        )
        .with_for_update()
    )
    if ticket is None:
        raise HTTPException(409, "round lease is not open")
    return ticket


def _require_round_version(ticket: ValidatorTicket, row: GeneratorRound) -> None:
    """A round lease is only ever issued at its round's frozen version."""
    if ticket.bench_version != round_bench_version(row):
        raise HTTPException(409, "round lease names another bench version")


@router.post(
    "/agent/{agent_id}/generator-round-score",
    response_model=GeneratorRoundScoreResponse,
)
async def submit_generator_round_score(
    agent_id: UUID,
    payload: GeneratorRoundScoreRequest,
    request: Request,
    response: Response,
    chain: v.ChainDep,
    session: v.SessionDep,
) -> GeneratorRoundScoreResponse:
    """Accept one panel agent's signed round results for its open lease."""
    response.headers["Cache-Control"] = "no-store"
    now = await _verify_signed(
        request=request,
        chain=chain,
        hotkey=payload.validator_hotkey,
        message=payload.signing_message(agent_id),
        signature=payload.signature,
        requested_at=None,
        what="round score",
    )
    async with session.begin():
        ticket = await _open_round_ticket(
            session,
            agent_id=agent_id,
            validator_hotkey=payload.validator_hotkey,
            deadline=payload.ticket_deadline,
            now=now,
        )
        if ticket.dataset_sha256 != payload.dataset_sha256:
            raise HTTPException(409, "round results name another dataset")
        if is_prescreen_index(payload.round_index):
            outcome = await _record_prescreen_score(
                session, agent_id=agent_id, payload=payload, ticket=ticket, now=now
            )
            logger.info(
                "generator pre-screen result prescreen=%s agent=%s validator=%s "
                "outcome=%s",
                payload.round_index,
                agent_id,
                payload.validator_hotkey,
                outcome,
            )
            return GeneratorRoundScoreResponse(
                round_index=payload.round_index,
                agent_id=agent_id,
                accepted=outcome == "accepted",
                # Neither: the run was refused, its lease is closed, and the
                # agent is leased again. Validators already back off on that.
                duplicate=outcome == "duplicate",
            )
        row = await round_for_dataset(session, payload.dataset_sha256)
        if row is None or row.round_index != payload.round_index:
            raise HTTPException(409, "round results name another round")
        row = await session.get(GeneratorRound, row.round_index, with_for_update=True)
        assert row is not None
        if is_oracle_run(row, agent_id):
            _require_round_version(ticket, row)
            attempt = await session.get(
                GeneratorRoundAttempt,
                (
                    row.round_index,
                    agent_id,
                    payload.validator_hotkey,
                    payload.ticket_deadline,
                ),
                with_for_update=True,
            )
            if attempt is None or attempt.kind != "oracle":
                raise HTTPException(409, "oracle lease is not open")
            # Read before the grant is revoked: an oracle whose model calls
            # were refused upstream answered nothing, and its 0.0 scores
            # would settle the round as if every candidate beat it (SN-496).
            refusal = await oracle_lease_inference_refusal(
                session, ticket, since=attempt.issued_at
            )
            if refusal is not None:
                logger.warning(
                    "generator round oracle result refused round=%s agent=%s "
                    "validator=%s: %s",
                    payload.round_index,
                    agent_id,
                    payload.validator_hotkey,
                    refusal,
                )
                raise HTTPException(422, refusal)
            try:
                record_oracle_results(
                    row,
                    payload.results,
                    validator_hotkey=payload.validator_hotkey,
                    run_id=payload.run_id,
                    signature=payload.signature,
                    now=now,
                )
            except FrontierRejected as exc:
                raise HTTPException(422, str(exc)) from exc
            await revoke_ticket_inference(session, ticket=ticket, now=now)
            finish_generator_round_ticket(ticket)
            attempt.status = "completed"
            attempt.finished_at = now
            logger.info(
                "generator round oracle result round=%s agent=%s validator=%s",
                payload.round_index,
                agent_id,
                payload.validator_hotkey,
            )
            return GeneratorRoundScoreResponse(
                round_index=payload.round_index, agent_id=agent_id, accepted=True
            )
        if row.status != "running":
            raise HTTPException(409, f"round is {row.status}; results are closed")
        _require_round_version(ticket, row)
        if agent_id not in {UUID(slot["agent_id"]) for slot in row.panel or ()}:
            raise HTTPException(409, "agent is not on this round's panel")
        if agent_id not in {UUID(slot["agent_id"]) for slot in active_panel(row)}:
            raise HTTPException(409, "agent was dropped from this round's panel")
        try:
            validate_round_results(row, payload.results)
        except RoundSubmissionRejected as exc:
            raise HTTPException(422, str(exc)) from exc
        await revoke_ticket_inference(session, ticket=ticket, now=now)
        finish_generator_round_ticket(ticket)
        accepted = await record_panel_result(
            session,
            row,
            agent_id=agent_id,
            validator_hotkey=payload.validator_hotkey,
            ticket_deadline=payload.ticket_deadline,
            run_id=payload.run_id,
            results=payload.results,
            signature=payload.signature,
            now=now,
        )
    logger.info(
        "generator round result round=%s agent=%s validator=%s accepted=%s",
        payload.round_index,
        agent_id,
        payload.validator_hotkey,
        accepted,
    )
    return GeneratorRoundScoreResponse(
        round_index=payload.round_index,
        agent_id=agent_id,
        accepted=accepted,
        duplicate=not accepted,
    )


@router.post(
    "/agent/{agent_id}/generator-round-fail",
    response_model=GeneratorRoundFailResponse,
)
async def fail_generator_round_job(
    agent_id: UUID,
    payload: GeneratorRoundFailRequest,
    request: Request,
    response: Response,
    chain: v.ChainDep,
    session: v.SessionDep,
) -> GeneratorRoundFailResponse:
    """Release a round lease the validator could not finish.

    The agent goes back to the round's pending set for another validator. No
    attempt is charged: a round run is never a scoring attempt.
    """
    response.headers["Cache-Control"] = "no-store"
    now = await _verify_signed(
        request=request,
        chain=chain,
        hotkey=payload.validator_hotkey,
        message=payload.signing_message(agent_id),
        signature=payload.signature,
        requested_at=payload.requested_at,
        what="round fail",
    )
    async with session.begin():
        try:
            await v.consume_validator_nonce(
                session,
                nonce=payload.nonce,
                validator_hotkey=payload.validator_hotkey,
                now=now,
                expires_at=nonce_expires_at(
                    now=now,
                    requested_at=payload.requested_at,
                    max_age=v._JOB_REQUEST_MAX_AGE,
                ),
            )
        except v.ValidatorRequestReplayError as exc:
            raise HTTPException(409, "round fail nonce has already been used") from exc
        ticket = await _open_round_ticket(
            session,
            agent_id=agent_id,
            validator_hotkey=payload.validator_hotkey,
            deadline=payload.ticket_deadline,
            now=now,
        )
        # Validate the round and find its attempt before changing anything, so
        # a payload naming another round cannot close this ticket while the
        # real attempt stays leased.
        attempt: GeneratorRoundAttempt | GeneratorPrescreenAttempt | None
        key = (
            payload.round_index,
            agent_id,
            payload.validator_hotkey,
            payload.ticket_deadline,
        )
        if is_prescreen_index(payload.round_index):
            batch = (
                await prescreen_for_dataset(session, ticket.dataset_sha256)
                if ticket.dataset_sha256 is not None
                else None
            )
            if batch is None or batch.prescreen_index != payload.round_index:
                raise HTTPException(409, "round failure names another round")
            if ticket.bench_version != batch.bench_version:
                raise HTTPException(409, "round lease names another bench version")
            attempt = await session.get(
                GeneratorPrescreenAttempt, key, with_for_update=True
            )
        else:
            row = (
                await round_for_dataset(session, ticket.dataset_sha256)
                if ticket.dataset_sha256 is not None
                else None
            )
            if row is None or row.round_index != payload.round_index:
                raise HTTPException(409, "round failure names another round")
            _require_round_version(ticket, row)
            attempt = await session.get(
                GeneratorRoundAttempt, key, with_for_update=True
            )
        if attempt is None or attempt.status != "leased":
            raise HTTPException(409, "round attempt is not open")
        await revoke_ticket_inference(session, ticket=ticket, now=now)
        finish_generator_round_ticket(ticket)
        attempt.status = "failed"
        attempt.detail = f"{payload.reason}: {payload.detail or ''}".strip()[:500]
        attempt.finished_at = now
    logger.info(
        "generator round lease released round=%s agent=%s validator=%s reason=%s",
        payload.round_index,
        agent_id,
        payload.validator_hotkey,
        payload.reason,
    )
    return GeneratorRoundFailResponse(
        round_index=payload.round_index, agent_id=agent_id, released=True
    )


@router.post(
    "/generator-round-commitment-job",
    response_model=GeneratorRoundCommitmentJobResponse,
    responses={204: {"description": "No commitment needs this validator."}},
)
async def request_generator_round_commitment_job(
    payload: GeneratorRoundCommitmentJobRequest,
    request: Request,
    response: Response,
    chain: v.ChainDep,
    session: v.SessionDep,
    x_validator_hotkey: Annotated[str | None, Header()] = None,
) -> GeneratorRoundCommitmentJobResponse | Response:
    """Claim a committed round's on-chain commitment if this validator is elected."""
    response.headers["Cache-Control"] = "no-store"
    if x_validator_hotkey != payload.validator_hotkey:
        raise v.ValidatorAuthError("commitment job header does not match signed hotkey")
    now = await _verify_signed(
        request=request,
        chain=chain,
        hotkey=payload.validator_hotkey,
        message=payload.signing_message(),
        signature=payload.signature,
        requested_at=payload.requested_at,
        what="commitment job",
    )
    async with session.begin():
        try:
            await v.consume_validator_nonce(
                session,
                nonce=payload.nonce,
                validator_hotkey=payload.validator_hotkey,
                now=now,
                expires_at=nonce_expires_at(
                    now=now,
                    requested_at=payload.requested_at,
                    max_age=v._JOB_REQUEST_MAX_AGE,
                ),
            )
        except v.ValidatorRequestReplayError as exc:
            raise HTTPException(
                409, "commitment job nonce has already been used"
            ) from exc
        resolved = await load_settings(session)
        if resolved.settings.mode == "off":
            return _no_work()
        job = await claim_commitment_publication(
            session, validator_hotkey=payload.validator_hotkey, now=now
        )
        if job is None:
            return _no_work()
    logger.info(
        "issued generator round commitment job round=%s validator=%s",
        job.round_index,
        payload.validator_hotkey,
    )
    return job


@router.post(
    "/generator-round-commitment-report",
    response_model=GeneratorRoundCommitmentReportResponse,
)
async def report_generator_round_commitment(
    payload: GeneratorRoundCommitmentReportRequest,
    request: Request,
    response: Response,
    chain: v.ChainDep,
    session: v.SessionDep,
) -> GeneratorRoundCommitmentReportResponse:
    """Record a claimed commitment publication's signed outcome."""
    response.headers["Cache-Control"] = "no-store"
    now = await _verify_signed(
        request=request,
        chain=chain,
        hotkey=payload.validator_hotkey,
        message=payload.signing_message(),
        signature=payload.signature,
        requested_at=payload.requested_at,
        what="commitment report",
    )
    async with session.begin():
        try:
            await v.consume_validator_nonce(
                session,
                nonce=payload.nonce,
                validator_hotkey=payload.validator_hotkey,
                now=now,
                expires_at=nonce_expires_at(
                    now=now,
                    requested_at=payload.requested_at,
                    max_age=v._JOB_REQUEST_MAX_AGE,
                ),
            )
        except v.ValidatorRequestReplayError as exc:
            raise HTTPException(
                409, "commitment report nonce has already been used"
            ) from exc
        try:
            result = await record_commitment_report(session, payload, now=now)
        except CommitmentReportRejected as exc:
            raise HTTPException(409, str(exc)) from exc
    logger.info(
        "generator round commitment report round=%s validator=%s outcome=%s "
        "block=%s accepted=%s confirmations=%s/%s",
        payload.round_index,
        payload.validator_hotkey,
        payload.outcome,
        payload.block_number,
        result.accepted,
        result.confirmations,
        result.target,
    )
    return result


@router.post(
    "/dueling-season-commitment-job",
    response_model=DuelingSeasonCommitmentJobResponse,
    responses={204: {"description": "No season commitment needs this validator."}},
)
async def request_dueling_season_commitment_job(
    payload: DuelingSeasonCommitmentJobRequest,
    request: Request,
    response: Response,
    chain: v.ChainDep,
    session: v.SessionDep,
    x_validator_hotkey: Annotated[str | None, Header()] = None,
) -> DuelingSeasonCommitmentJobResponse | Response:
    """Claim a committed dueling season's on-chain commitment if elected."""
    response.headers["Cache-Control"] = "no-store"
    if x_validator_hotkey != payload.validator_hotkey:
        raise v.ValidatorAuthError(
            "season commitment job header does not match signed hotkey"
        )
    now = await _verify_signed(
        request=request,
        chain=chain,
        hotkey=payload.validator_hotkey,
        message=payload.signing_message(),
        signature=payload.signature,
        requested_at=payload.requested_at,
        what="season commitment job",
    )
    async with session.begin():
        try:
            await v.consume_validator_nonce(
                session,
                nonce=payload.nonce,
                validator_hotkey=payload.validator_hotkey,
                now=now,
                expires_at=nonce_expires_at(
                    now=now,
                    requested_at=payload.requested_at,
                    max_age=v._JOB_REQUEST_MAX_AGE,
                ),
            )
        except v.ValidatorRequestReplayError as exc:
            raise HTTPException(
                409, "season commitment job nonce has already been used"
            ) from exc
        resolved = await load_settings(session)
        if resolved.settings.mode == "off":
            return _no_work()
        job = await claim_season_commitment_publication(
            session, validator_hotkey=payload.validator_hotkey, now=now
        )
        if job is None:
            return _no_work()
    logger.info(
        "issued dueling season commitment job season=%s index=%s validator=%s",
        job.season_id,
        job.season_index,
        payload.validator_hotkey,
    )
    return job


@router.post(
    "/dueling-season-commitment-report",
    response_model=DuelingSeasonCommitmentReportResponse,
)
async def report_dueling_season_commitment(
    payload: DuelingSeasonCommitmentReportRequest,
    request: Request,
    response: Response,
    chain: v.ChainDep,
    session: v.SessionDep,
) -> DuelingSeasonCommitmentReportResponse:
    """Record a claimed season commitment publication's signed outcome."""
    response.headers["Cache-Control"] = "no-store"
    now = await _verify_signed(
        request=request,
        chain=chain,
        hotkey=payload.validator_hotkey,
        message=payload.signing_message(),
        signature=payload.signature,
        requested_at=payload.requested_at,
        what="season commitment report",
    )
    async with session.begin():
        try:
            await v.consume_validator_nonce(
                session,
                nonce=payload.nonce,
                validator_hotkey=payload.validator_hotkey,
                now=now,
                expires_at=nonce_expires_at(
                    now=now,
                    requested_at=payload.requested_at,
                    max_age=v._JOB_REQUEST_MAX_AGE,
                ),
            )
        except v.ValidatorRequestReplayError as exc:
            raise HTTPException(
                409, "season commitment report nonce has already been used"
            ) from exc
        try:
            result = await record_season_commitment_report(session, payload, now=now)
        except SeasonCommitmentReportRejected as exc:
            raise HTTPException(409, str(exc)) from exc
    logger.info(
        "dueling season commitment report season=%s validator=%s outcome=%s "
        "block=%s accepted=%s confirmations=%s/%s",
        payload.season_id,
        payload.validator_hotkey,
        payload.outcome,
        payload.block_number,
        result.accepted,
        result.confirmations,
        result.target,
    )
    return result
