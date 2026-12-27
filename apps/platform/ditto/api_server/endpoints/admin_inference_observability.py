"""Private runtime metrics, failure taxonomy, and bounded Go profile capture."""

from __future__ import annotations

import asyncio
import logging
import re
from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal, cast
from uuid import UUID

import httpx
from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from fastapi.responses import FileResponse
from sqlalchemy.ext.asyncio import AsyncSession

from ditto.api_models.inference_concurrency_settings import (
    InferenceConcurrencySettings,
)
from ditto.api_models.inference_cost_ceiling import (
    InferenceAllowanceWallWindow,
    InferenceLedgerCostBench,
    InferenceLedgerCostDistribution,
)
from ditto.api_models.inference_costs import (
    InferenceGrantCostGroup,
    InferenceGrantCostSnapshot,
)
from ditto.api_models.inference_failure_taxonomy import (
    ConfirmationFailureGroup,
    ConfirmationFailureKind,
    ConfirmationFailureLaneWindow,
    InferenceFailureGroup,
    InferenceFailureLaneWindow,
    InferenceFailureTaxonomy,
    InferenceGateway,
    InferenceRateLimitBurst,
    InferenceRateLimitedTicket,
    InferenceRequestKind,
    InferenceRouteBasis,
)
from ditto.api_models.inference_observability import (
    DaniLabsBindingSnapshot,
    InferenceLaneCurrent,
    InferenceLaneWindow,
    InferenceRuntimeMetrics,
    ProviderCircuitSnapshot,
    RelayRuntimeSnapshot,
    RuntimeProfileArtifact,
    RuntimeProfileCaptureRequest,
    RuntimeProfileTarget,
)
from ditto.api_server.dependencies import get_session
from ditto.api_server.endpoints.admin_quarantine import require_admin
from ditto.api_server.inference_concurrency_settings import settings_from_row
from ditto.api_server.runtime_profiles import (
    RuntimeProfileBusyError,
    RuntimeProfileError,
    RuntimeProfileNotFoundError,
    RuntimeProfileStore,
)
from ditto.db.models import ProviderOutageCircuit
from ditto.db.queries.confirmation_failure_taxonomy import (
    CONFIRMATION_FAILURE_GROUP_LIMIT,
    CONFIRMATION_FAILURE_WINDOWS_SECONDS,
    load_confirmation_failure_taxonomy_rows,
)
from ditto.db.queries.inference_concurrency_settings import (
    latest_inference_concurrency_settings_revision,
)
from ditto.db.queries.inference_cost_ceiling import (
    ALLOWANCE_WALL_WINDOWS_SECONDS,
    LEDGER_COST_DEFAULT_HOURS,
    LEDGER_COST_MAX_HOURS,
    load_allowance_wall_rows,
    load_ledger_cost_distribution,
)
from ditto.db.queries.inference_costs import load_inference_grant_costs
from ditto.db.queries.inference_failure_taxonomy import (
    FAILURE_GROUP_LIMIT,
    FAILURE_WINDOWS_SECONDS,
    RATE_LIMIT_BURST_THRESHOLD,
    RATE_LIMIT_BURST_WINDOW_SECONDS,
    load_inference_failure_taxonomy_rows,
    load_rate_limit_burst_rows,
)
from ditto.db.queries.inference_observability import load_inference_runtime_rows

logger = logging.getLogger(__name__)
router = APIRouter(tags=["admin"])
SessionDep = Annotated[AsyncSession, Depends(get_session)]
AdminDep = Annotated[None, Depends(require_admin)]
ActorDep = Annotated[
    str | None,
    Header(alias="X-Admin-Actor", max_length=320),
]
CAPTURE_CONFIRMATION = "CAPTURE RUNTIME PROFILE"


@router.get(
    "/admin/inference-grant-costs",
    response_model=InferenceGrantCostSnapshot,
)
async def get_inference_grant_costs(
    _admin: AdminDep,
    session: SessionDep,
    hours: Annotated[int, Query(ge=1, le=744)] = 24,
) -> InferenceGrantCostSnapshot:
    """Full recorded cost of grants created in a bounded window, not an invoice."""
    observed_at = datetime.now(UTC)
    window_start = observed_at - timedelta(hours=hours)
    rows = await load_inference_grant_costs(
        session, window_start=window_start, window_end=observed_at
    )
    groups = [InferenceGrantCostGroup.model_validate(dict(row)) for row in rows]
    unknown = [group for group in groups if group.classification_basis == "unknown"]
    chat_cost = sum(group.chat_cost_microusd for group in groups)
    embedding_cost = sum(group.embedding_cost_microusd for group in groups)
    decision_cost = sum(group.decision_cost_microusd for group in groups)
    platform_seed_cost = sum(group.platform_seed_cost_microusd for group in groups)
    miner_seed_cost = sum(group.miner_seed_cost_microusd for group in groups)
    platform_actual_cost = sum(group.platform_actual_cost_microusd for group in groups)
    ledger_cost = sum(group.ledger_cost_microusd for group in groups)
    unclassified_actual_cost = sum(
        group.platform_actual_cost_microusd for group in unknown
    )
    unclassified_ledger_cost = sum(group.ledger_cost_microusd for group in unknown)
    return InferenceGrantCostSnapshot(
        observed_at=observed_at,
        window_start=window_start,
        window_end=observed_at,
        groups=groups,
        total_cost_microusd=platform_actual_cost,
        unclassified_cost_microusd=unclassified_actual_cost,
        chat_cost_microusd=chat_cost,
        embedding_cost_microusd=embedding_cost,
        decision_cost_microusd=decision_cost,
        platform_seed_cost_microusd=platform_seed_cost,
        miner_billed_seed_cost_microusd=miner_seed_cost,
        platform_actual_cost_microusd=platform_actual_cost,
        ledger_cost_microusd=ledger_cost,
        unclassified_ledger_cost_microusd=unclassified_ledger_cost,
        grants=sum(group.grants for group in groups),
        unclassified_grants=sum(group.grants for group in unknown),
    )


@router.get(
    "/admin/inference-ledger-cost-distribution",
    response_model=InferenceLedgerCostDistribution,
)
async def get_inference_ledger_cost_distribution(
    _admin: AdminDep,
    session: SessionDep,
    hours: Annotated[
        int, Query(ge=1, le=LEDGER_COST_MAX_HOURS)
    ] = LEDGER_COST_DEFAULT_HOURS,
) -> InferenceLedgerCostDistribution:
    """Ledger cost per run, per bench version, for sizing the cost ceiling.

    Reads leases that ended in the window, so a live run's partial spend never
    drags a percentile down. Ledger cost is list price, never the provider
    bill (#3271).
    """
    observed_at = datetime.now(UTC)
    window_start = observed_at - timedelta(hours=hours)
    rows = await load_ledger_cost_distribution(
        session, window_start=window_start, window_end=observed_at
    )
    settings = settings_from_row(
        await latest_inference_concurrency_settings_revision(session)
    )
    return InferenceLedgerCostDistribution(
        observed_at=observed_at,
        window_start=window_start,
        window_end=observed_at,
        run_cost_ceiling_microusd=settings.run_cost_ceiling_microusd,
        cost_ceiling_mode=settings.cost_ceiling_mode,
        case_cost_report_microusd=settings.case_cost_report_microusd,
        benches=[InferenceLedgerCostBench.model_validate(dict(row)) for row in rows],
    )


_CAPACITY_RE = re.compile(
    r"^ditto_inference_admission_at_capacity_total\{"
    r'lane="([^"]+)",scope="([^"]+)"\} ([0-9.eE+-]+)$'
)
_PROCESS_START_RE = re.compile(r"^process_start_time_seconds ([0-9.eE+-]+)$")
_DANILABS_BINDING_RE = re.compile(
    r"^ditto_danilabs_binding_"
    r"(key_present|scope|deadline_seconds|router_competition) ([0-9.eE+-]+)$"
)
_RELAY_PORTS: dict[RuntimeProfileTarget, int] = {
    "platform-relay-1": 8010,
    "platform-relay-2": 8011,
}


def _profile_store(request: Request) -> RuntimeProfileStore:
    return request.app.state.runtime_profiles


def _danilabs_binding(metrics: str) -> DaniLabsBindingSnapshot | None:
    """Return unknown for older relays or incomplete/invalid metric samples."""
    values: dict[str, int] = {}
    for line in metrics.splitlines():
        if match := _DANILABS_BINDING_RE.match(line):
            name, raw = match.groups()
            try:
                number = float(raw)
                value = int(number)
            except (ValueError, OverflowError):
                return None
            if name in values or number != value:
                return None
            values[name] = value
    if set(values) != {
        "key_present",
        "scope",
        "deadline_seconds",
        "router_competition",
    }:
        return None
    if (
        values["key_present"] not in (0, 1)
        or values["router_competition"] not in (0, 1)
        or values["scope"] not in (0, 1, 2)
    ):
        return None
    timestamp = values["deadline_seconds"]
    if timestamp < 0 or timestamp > 253402300799:
        return None
    scopes: tuple[Literal["unset_or_invalid", "canary", "fleet"], ...] = (
        "unset_or_invalid",
        "canary",
        "fleet",
    )
    return DaniLabsBindingSnapshot(
        key_present=bool(values["key_present"]),
        router_competition=bool(values["router_competition"]),
        scope=scopes[values["scope"]],
        deadline=datetime.fromtimestamp(timestamp, UTC) if timestamp else None,
    )


async def _relay_snapshot(
    target: RuntimeProfileTarget, port: int
) -> RelayRuntimeSnapshot:
    try:
        async with httpx.AsyncClient(
            trust_env=False,
            follow_redirects=False,
            timeout=httpx.Timeout(5),
        ) as client:
            health_response, metrics_response = await asyncio.gather(
                client.get(f"http://127.0.0.1:{port}/health"),
                client.get(f"http://127.0.0.1:{port}/metrics"),
            )
        health_response.raise_for_status()
        metrics_response.raise_for_status()
        health = health_response.json()
        capacity_declines: dict[str, int] = {}
        process_started_at: datetime | None = None
        for line in metrics_response.text.splitlines():
            if match := _CAPACITY_RE.match(line):
                capacity_declines[f"{match.group(1)}:{match.group(2)}"] = int(
                    float(match.group(3))
                )
            elif match := _PROCESS_START_RE.match(line):
                process_started_at = datetime.fromtimestamp(float(match.group(1)), UTC)
        return RelayRuntimeSnapshot(
            target=target,
            status="ok",
            source_revision=health.get("commit"),
            checked_out_revision=health.get("checked_out_commit"),
            revision_drift=health.get("commit_drift"),
            process_started_at=process_started_at,
            capacity_declines=capacity_declines,
            danilabs_binding=_danilabs_binding(metrics_response.text),
        )
    except (httpx.HTTPError, ValueError, KeyError) as error:
        return RelayRuntimeSnapshot(
            target=target,
            status="unavailable",
            error=type(error).__name__,
        )


def _lane_limits(
    settings: InferenceConcurrencySettings, kind: InferenceRequestKind
) -> tuple[int, int, int, int, int, int]:
    """Return concurrency and RPM limits (ticket, validator, global) for a lane."""
    if kind == "chat":
        return (
            settings.chat_per_ticket_concurrency,
            settings.chat_per_validator_concurrency,
            settings.chat_global_concurrency,
            settings.chat_per_ticket_requests_per_minute,
            settings.chat_per_validator_requests_per_minute,
            settings.chat_global_requests_per_minute,
        )
    if kind == "embedding":
        return (
            settings.embedding_per_ticket_concurrency,
            settings.embedding_per_validator_concurrency,
            settings.embedding_global_concurrency,
            settings.embedding_per_ticket_requests_per_minute,
            settings.embedding_per_validator_requests_per_minute,
            settings.embedding_global_requests_per_minute,
        )
    if kind == "decision":
        lane = settings.decision_lane
        return (
            lane.per_ticket_concurrency,
            lane.per_validator_concurrency,
            lane.global_concurrency,
            lane.per_ticket_requests_per_minute,
            lane.per_validator_requests_per_minute,
            lane.global_requests_per_minute,
        )
    seed = settings.seed_lane
    return (
        seed.per_ticket_concurrency,
        seed.per_validator_concurrency,
        seed.global_concurrency,
        seed.per_ticket_requests_per_minute,
        seed.per_validator_requests_per_minute,
        seed.global_requests_per_minute,
    )


@router.get(
    "/admin/inference-runtime-metrics",
    response_model=InferenceRuntimeMetrics,
)
async def get_inference_runtime_metrics(
    request: Request,
    _admin: AdminDep,
    session: SessionDep,
) -> InferenceRuntimeMetrics:
    """Current load, recent throughput/latency, headroom, and relay health."""
    config = request.app.state.config.inference_proxy
    latest = await latest_inference_concurrency_settings_revision(session)
    settings = settings_from_row(latest)
    # The relay probes share nothing with the session, so their up-to-5s
    # timeouts overlap the ledger reads instead of queueing behind them.
    (current_rows, window_rows, peak_rows), relays = await asyncio.gather(
        load_inference_runtime_rows(
            session,
            stale_after_seconds=config.timeout_seconds * 2,
        ),
        asyncio.gather(
            *(_relay_snapshot(target, port) for target, port in _RELAY_PORTS.items())
        ),
    )
    peaks = {
        (str(row["scope"]), str(row["request_kind"])): int(row["peak"])
        for row in peak_rows
    }
    windows = [
        InferenceLaneWindow(
            window_seconds=int(row["window_seconds"]),
            request_kind=cast(InferenceRequestKind, str(row["request_kind"])),
            calls=int(row["calls"]),
            calls_per_second=round(float(row["calls_per_second"]), 4),
            tokens=int(row["tokens"]),
            tokens_per_second=round(float(row["tokens_per_second"]), 2),
            completed=int(row["completed"]),
            failed=int(row["failed"]),
            canceled=int(row["canceled"]),
            timed_out=int(row["timed_out"]),
            latency_p50_ms=(
                round(float(row["latency_p50_ms"]))
                if row["latency_p50_ms"] is not None
                else None
            ),
            latency_p95_ms=(
                round(float(row["latency_p95_ms"]))
                if row["latency_p95_ms"] is not None
                else None
            ),
            latency_max_ms=row["latency_max_ms"],
            peak_global_concurrency=int(row["peak_global_concurrency"]),
        )
        for row in window_rows
    ]
    global_peaks = {
        window.request_kind: window.peak_global_concurrency
        for window in windows
        if window.window_seconds == 3600
    }
    lanes: list[InferenceLaneCurrent] = []
    for row in current_rows:
        kind = cast(InferenceRequestKind, str(row["request_kind"]))
        (
            per_ticket,
            per_validator,
            global_limit,
            per_ticket_rpm,
            per_validator_rpm,
            global_rpm,
        ) = _lane_limits(settings, kind)
        lanes.append(
            InferenceLaneCurrent(
                request_kind=kind,
                active_requests=int(row["active_requests"]),
                live_grants=int(row["live_grants"]),
                stale_started_requests=int(row["stale_started_requests"]),
                per_ticket_limit=per_ticket,
                per_validator_limit=per_validator,
                global_limit=global_limit,
                per_ticket_rpm_limit=per_ticket_rpm,
                per_validator_rpm_limit=per_validator_rpm,
                global_rpm_limit=global_rpm,
                peak_per_ticket_concurrency_60m=peaks.get(("ticket", kind), 0),
                peak_per_validator_concurrency_60m=peaks.get(("validator", kind), 0),
                peak_global_concurrency_60m=global_peaks.get(kind, 0),
            )
        )
    provider_circuit = await session.get(ProviderOutageCircuit, "openrouter")
    return InferenceRuntimeMetrics(
        observed_at=datetime.now(UTC),
        settings_revision=latest.revision if latest is not None else 0,
        settings_checksum=latest.checksum if latest is not None else "",
        lanes=lanes,
        windows=windows,
        relays=list(relays),
        provider_circuit=(
            ProviderCircuitSnapshot.model_validate(provider_circuit)
            if provider_circuit is not None
            else None
        ),
    )


@router.get(
    "/admin/inference-failure-taxonomy",
    response_model=InferenceFailureTaxonomy,
)
async def get_inference_failure_taxonomy(
    _admin: AdminDep,
    session: SessionDep,
) -> InferenceFailureTaxonomy:
    """Recent chat/embedding outcomes by model, gateway, route, and error code.

    ``/admin/inference-runtime-metrics`` already reports failures per lane per
    window; this splits the same bounded windows by the dimensions an upstream
    rate-limit burst actually moves, and flags a report-only five-minute
    ``upstream_http_429`` burst per lane with the tickets it touched. Counts
    and identifiers only.
    """
    lane_rows, group_rows = await load_inference_failure_taxonomy_rows(session)
    settled_by_lane = {
        (int(row["window_seconds"]), str(row["request_kind"])): int(row["settled"])
        for row in lane_rows
    }
    returned: dict[tuple[int, str], int] = {}
    totals: dict[tuple[int, str], int] = {}
    groups: list[InferenceFailureGroup] = []
    for row in group_rows:
        key = (int(row["window_seconds"]), str(row["request_kind"]))
        returned[key] = returned.get(key, 0) + 1
        totals[key] = int(row["groups_total"])
        settled = settled_by_lane.get(key, 0)
        calls = int(row["calls"])
        groups.append(
            InferenceFailureGroup(
                window_seconds=key[0],
                request_kind=cast(InferenceRequestKind, key[1]),
                model=str(row["model"]),
                gateway=cast(InferenceGateway, str(row["gateway"])),
                upstream_route=row["upstream_route"],
                route_basis=cast(InferenceRouteBasis, str(row["route_basis"])),
                terminal_error_code=row["terminal_error_code"],
                upstream_http_status=row["upstream_http_status"],
                calls=calls,
                completed=int(row["completed"]),
                failed=int(row["failed"]),
                canceled=int(row["canceled"]),
                timed_out=int(row["timed_out"]),
                openrouter_attempts_max=int(row["openrouter_attempts_max"] or 0),
                share_of_settled_calls=(
                    round(calls / settled, 4) if settled > 0 else 0.0
                ),
            )
        )
    lanes: list[InferenceFailureLaneWindow] = []
    for row in lane_rows:
        key = (int(row["window_seconds"]), str(row["request_kind"]))
        settled = int(row["settled"])
        failed = int(row["failed"])
        group_total = totals.get(key, 0)
        group_count = returned.get(key, 0)
        lanes.append(
            InferenceFailureLaneWindow(
                window_seconds=key[0],
                request_kind=cast(InferenceRequestKind, key[1]),
                calls=int(row["calls"]),
                settled=settled,
                completed=int(row["completed"]),
                failed=failed,
                canceled=int(row["canceled"]),
                in_flight=int(row["in_flight"]),
                timed_out=int(row["timed_out"]),
                rate_limited_failures=int(row["rate_limited_failures"]),
                failure_share=round(failed / settled, 4) if settled > 0 else 0.0,
                groups_total=group_total,
                groups_returned=group_count,
                groups_truncated=group_total > group_count,
            )
        )
    confirmation_lanes, confirmation_groups = await _confirmation_failure_rows(session)
    observed_at = datetime.now(UTC)
    allowance_walls = [
        InferenceAllowanceWallWindow.model_validate(dict(row))
        for row in await load_allowance_wall_rows(session, now=observed_at)
    ]
    return InferenceFailureTaxonomy(
        observed_at=observed_at,
        window_seconds=list(FAILURE_WINDOWS_SECONDS),
        group_limit=FAILURE_GROUP_LIMIT,
        lanes=lanes,
        groups=groups,
        rate_limit_bursts=await _rate_limit_bursts(session, lanes),
        confirmation_window_seconds=list(CONFIRMATION_FAILURE_WINDOWS_SECONDS),
        confirmation_lanes=confirmation_lanes,
        confirmation_groups=confirmation_groups,
        allowance_window_seconds=list(ALLOWANCE_WALL_WINDOWS_SECONDS),
        allowance_walls=allowance_walls,
    )


async def _confirmation_failure_rows(
    session: AsyncSession,
) -> tuple[list[ConfirmationFailureLaneWindow], list[ConfirmationFailureGroup]]:
    """Aggregate the confirmation grants the ordinary taxonomy cannot see.

    ``inference_requests`` and ``confirmation_inference_requests`` are different
    tables, so a confirmation provider rejection appears in neither ``lanes``
    nor ``groups`` above however the windows are widened. LongMem lost 83% of
    its bundles to provider rejections while this endpoint reported
    ``rate_limited_failures: 0``.
    """
    lane_rows, group_rows = await load_confirmation_failure_taxonomy_rows(
        session, group_limit=CONFIRMATION_FAILURE_GROUP_LIMIT
    )
    lanes = [
        ConfirmationFailureLaneWindow(
            window_seconds=int(row["window_seconds"]),
            lane=cast(Literal["reader", "judge", "embedding"], str(row["lane"])),
            calls=int(row["calls"]),
            settled=int(row["settled"]),
            completed=int(row["completed"]),
            failed=int(row["failed"]),
            in_flight=int(row["in_flight"]),
            failed_without_provider=int(row["failed_without_provider"]),
            failed_without_cost=int(row["failed_without_cost"]),
            bundles_with_failure=int(row["bundles_with_failure"]),
            failed_max_duration_ms=int(row["failed_max_duration_ms"]),
            failed_p50_duration_ms=int(row["failed_p50_duration_ms"]),
            failure_share=(
                round(int(row["failed"]) / int(row["settled"]), 4)
                if int(row["settled"]) > 0
                else 0.0
            ),
        )
        for row in lane_rows
    ]
    groups = [
        ConfirmationFailureGroup(
            window_seconds=int(row["window_seconds"]),
            lane=cast(Literal["reader", "judge", "embedding"], str(row["lane"])),
            model=str(row["model"]),
            upstream_provider=(
                str(row["upstream_provider"])
                if row["upstream_provider"] is not None
                else None
            ),
            provider_basis=cast(InferenceRouteBasis, str(row["provider_basis"])),
            status=str(row["status"]),
            failure_kind=cast(
                ConfirmationFailureKind | None,
                str(row["failure_kind"]) if row["failure_kind"] is not None else None,
            ),
            upstream_http_status=(
                int(row["upstream_http_status"])
                if row["upstream_http_status"] is not None
                else None
            ),
            upstream_error_code=(
                int(row["upstream_error_code"])
                if row["upstream_error_code"] is not None
                else None
            ),
            receipt_free=(
                bool(row["receipt_free"]) if row["receipt_free"] is not None else None
            ),
            max_upstream_attempts=int(row["max_upstream_attempts"]),
            calls=int(row["calls"]),
            without_cost=int(row["without_cost"]),
            bundles_affected=int(row["bundles_affected"]),
            max_duration_ms=int(row["max_duration_ms"]),
            p50_duration_ms=int(row["p50_duration_ms"]),
        )
        for row in group_rows
    ]
    return lanes, groups


async def _rate_limit_bursts(
    session: AsyncSession, lanes: list[InferenceFailureLaneWindow]
) -> list[InferenceRateLimitBurst]:
    """Five-minute 429 counts against local headroom, with affected tickets."""
    settings = settings_from_row(
        await latest_inference_concurrency_settings_revision(session)
    )
    limits: dict[InferenceRequestKind, int] = {
        "chat": settings.chat_global_concurrency,
        "embedding": settings.embedding_global_concurrency,
        "decision": settings.decision_lane.global_concurrency,
        "seed_chat": settings.seed_lane.global_concurrency,
    }
    rate_limited = {
        lane.request_kind: lane.rate_limited_failures
        for lane in lanes
        if lane.window_seconds == RATE_LIMIT_BURST_WINDOW_SECONDS
    }
    peak_rows, ticket_rows = await load_rate_limit_burst_rows(session)
    tickets: dict[str, list[InferenceRateLimitedTicket]] = {}
    tickets_total: dict[str, int] = {}
    for row in ticket_rows:
        kind = str(row["request_kind"])
        tickets_total[kind] = int(row["tickets_total"])
        tickets.setdefault(kind, []).append(
            InferenceRateLimitedTicket(
                agent_id=row["agent_id"],
                bench_version=int(row["bench_version"]),
                validator_hotkey=str(row["validator_hotkey"]),
                slot_id=str(row["slot_id"]),
                ticket_deadline=row["ticket_deadline"],
                rate_limited_failures=int(row["rate_limited_failures"]),
            )
        )
    bursts: list[InferenceRateLimitBurst] = []
    for row in peak_rows:
        kind = cast(InferenceRequestKind, str(row["request_kind"]))
        limit = limits[kind]
        count = rate_limited.get(kind, 0)
        peak = int(row["peak_global_concurrency"])
        returned = tickets.get(kind, [])
        bursts.append(
            InferenceRateLimitBurst(
                request_kind=kind,
                window_seconds=RATE_LIMIT_BURST_WINDOW_SECONDS,
                rate_limited_failures=count,
                threshold=RATE_LIMIT_BURST_THRESHOLD,
                peak_global_concurrency=peak,
                global_concurrency_limit=limit,
                active=count >= RATE_LIMIT_BURST_THRESHOLD and peak < limit,
                tickets_total=tickets_total.get(kind, 0),
                tickets_truncated=tickets_total.get(kind, 0) > len(returned),
                tickets=returned,
            )
        )
    return bursts


@router.post(
    "/admin/runtime-profiles",
    response_model=RuntimeProfileArtifact,
)
async def capture_runtime_profile(
    payload: RuntimeProfileCaptureRequest,
    request: Request,
    _admin: AdminDep,
    x_admin_actor: ActorDep = None,
) -> RuntimeProfileArtifact:
    if not x_admin_actor or not x_admin_actor.strip():
        raise HTTPException(status_code=422, detail="X-Admin-Actor is required")
    if payload.confirmation != CAPTURE_CONFIRMATION:
        raise HTTPException(
            status_code=409,
            detail=f"confirmation must be exactly {CAPTURE_CONFIRMATION}",
        )
    try:
        artifact = await _profile_store(request).capture(
            target=payload.target,
            profile_type=payload.profile_type,
            seconds=payload.seconds,
            actor=x_admin_actor.strip(),
            reason=payload.reason.strip(),
        )
    except RuntimeProfileBusyError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    except RuntimeProfileError as error:
        raise HTTPException(status_code=503, detail=str(error)) from error
    logger.info(
        "runtime profile captured target=%s type=%s seconds=%s actor=%s "
        "profile_id=%s sha256=%s bytes=%s reason=%r",
        artifact.target,
        artifact.profile_type,
        artifact.seconds,
        artifact.actor,
        artifact.profile_id,
        artifact.sha256,
        artifact.byte_size,
        artifact.reason,
    )
    return artifact


@router.get(
    "/admin/runtime-profiles/{profile_id}",
    response_model=RuntimeProfileArtifact,
)
async def get_runtime_profile(
    profile_id: UUID,
    request: Request,
    _admin: AdminDep,
) -> RuntimeProfileArtifact:
    try:
        return _profile_store(request).get(profile_id)
    except RuntimeProfileNotFoundError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error


@router.get(
    "/admin/runtime-profiles/{profile_id}/download",
    response_class=FileResponse,
)
async def download_runtime_profile(
    profile_id: UUID,
    request: Request,
    _admin: AdminDep,
    x_admin_actor: ActorDep = None,
) -> FileResponse:
    if not x_admin_actor or not x_admin_actor.strip():
        raise HTTPException(status_code=422, detail="X-Admin-Actor is required")
    try:
        artifact, path = _profile_store(request).download(profile_id)
    except RuntimeProfileNotFoundError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    logger.info(
        "runtime profile downloaded profile_id=%s actor=%s sha256=%s bytes=%s",
        artifact.profile_id,
        x_admin_actor.strip(),
        artifact.sha256,
        artifact.byte_size,
    )
    return FileResponse(
        path,
        media_type=artifact.media_type,
        filename=artifact.filename,
        headers={
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
            "X-Profile-SHA256": artifact.sha256,
        },
    )
