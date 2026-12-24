"""Operator reads and the audited rotation for dueling-bench seasons (v16+).

- ``GET /admin/generator-competition/dueling/seasons``: the dueling target
  (version, shadow, why nothing can open), the open season(s), the committed
  next season(s), and recent closed/revealed/void ones.
- ``GET /admin/generator-competition/dueling/seasons/{season_id}``: one season
  with its commitment, frozen columns, battery results, per-column means
  across in-season scores and slice counts.
- ``GET /admin/generator-competition/dueling/slices``: slice preparations with
  status, attempts, latency and digests (never the bytes).
- ``GET /admin/generator-competition/dueling/source-releases``: each pinned
  generator's source release (due time, status, policy snapshot).
- ``POST /admin/generator-competition/dueling/rotate``: close the open season
  at the next round boundary, or now with ``immediate``, under the
  confirmation ``ROTATE DUELING SEASON`` and an audited reason.
- ``POST /admin/generator-competition/dueling/seasons/{season_id}/
  republish-commitment``: re-elect validators to publish a committed season's
  ``dds1`` commitment, under ``REPUBLISH DUELING SEASON COMMITMENT``.

The season secret and seed are served only once a season is revealed.
"""

from __future__ import annotations

import math
import statistics
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import Float, delete, func, select, true
from sqlalchemy import column as sa_column
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncSession

from ditto.api_models.dueling import (
    DUELING_COLUMN_FLOOR,
    REPUBLISH_DUELING_COMMITMENT_CONFIRMATION,
    ROTATE_DUELING_SEASON_CONFIRMATION,
    AdminDuelingCommitmentRepublishRequest,
    AdminDuelingRotateRequest,
    AdminDuelingSeasonsResponse,
    AdminDuelingSliceRetryRequest,
    AdminDuelingSlicesResponse,
    AdminGeneratorSourceReleasesResponse,
    DuelingBatteryView,
    DuelingColumnMean,
    DuelingRotationSpend,
    DuelingRotationSpendView,
    DuelingRotationView,
    DuelingSeasonSpendView,
    DuelingSeasonView,
    DuelingSliceStatus,
    DuelingSliceView,
    DuelingTargetView,
    GeneratorPaymentReplayView,
    GeneratorSourceReleaseStatus,
    GeneratorSourceReleaseView,
    retry_dueling_slice_confirmation,
)
from ditto.api_models.generator_rounds import GeneratorRoundCommitmentPublicationView
from ditto.api_models.source_disclosure import SourceDisclosure
from ditto.api_server.dependencies import get_session
from ditto.api_server.dueling_season_commitments import (
    elected_season_publishers,
    season_publications,
    season_publisher_order,
)
from ditto.api_server.dueling_seasons import (
    dueling_target,
    open_season,
    retry_slice,
    slice_retry_refusal,
)
from ditto.api_server.endpoints.admin_quarantine import require_admin
from ditto.api_server.generator_competition import load_settings
from ditto.api_server.generator_source_releases import release_basis
from ditto.db.models import (
    ConfirmationScore,
    DuelingSeason,
    DuelingSeasonBattery,
    DuelingSeasonCommitmentPublication,
    DuelingSlicePreparation,
    GeneratorPaymentReplayState,
    GeneratorSourceRelease,
    Score,
    ScoreAuditEntry,
)
from ditto.db.queries.audit import (
    EVENT_SCORE_RETEST_QUEUED,
    EVENT_SCORE_RETEST_REQUESTED,
    SCORE_RETEST_EVENTS,
)
from ditto.db.queries.benchmark_rollout import SCORING_QUORUM
from ditto.db.queries.dueling_rotation_spend import (
    RotationSpend,
    rotation_spend_by_season,
    rotation_spend_since,
)
from ditto.db.queries.dueling_season_window import dueling_season_window
from ditto.db.queries.generator import record_operator_action
from ditto.db.queries.score_retests import rotation_request_id
from ditto_screening_protocol.dueling import DUELING_MIN_BENCH_VERSION

router = APIRouter(prefix="/admin/generator-competition/dueling", tags=["admin"])
SessionDep = Annotated[AsyncSession, Depends(get_session)]
AdminDep = Annotated[None, Depends(require_admin)]

_RECENT = 10
_PRIVATE_DETAIL_KEYS = frozenset(
    {"fallback", "realization_bank", "realization_attempts"}
)


async def _column_means(
    session: AsyncSession, season: DuelingSeason
) -> list[DuelingColumnMean]:
    """Each pinned column's mean case score across the season's scores."""
    if not season.columns:
        return []
    totals: dict[str, list[float]] = {
        column["column_id"]: [0, 0.0, 0] for column in season.columns
    }
    # Aggregated in PostgreSQL: one row per column, whatever the season's
    # score count.
    element = (
        func.jsonb_array_elements(Score.dueling["columns"])
        .table_valued(sa_column("value", JSONB))
        .alias("element")
    )
    column_id_label = element.c.value["column_id"].astext.label("column_id")
    for column_id, cases, total, scores in await session.execute(
        select(
            column_id_label,
            func.sum(element.c.value["n"].astext.cast(Float)),
            func.sum(element.c.value["sum"].astext.cast(Float)),
            func.count(),
        )
        .select_from(Score)
        .join(element, true())
        .where(Score.dueling_season_id == season.id, Score.dueling.is_not(None))
        .group_by(column_id_label)
    ):
        bucket = totals.get(str(column_id))
        if bucket is not None:
            bucket[0] = float(cases or 0)
            bucket[1] = float(total or 0.0)
            bucket[2] = int(scores or 0)
    means = {
        cid: (bucket[1] / bucket[0]) if bucket[0] else None
        for cid, bucket in totals.items()
    }
    defaults = [
        means[c["column_id"]]
        for c in season.columns
        if c.get("public_default") and means[c["column_id"]] is not None
    ]
    anchor = statistics.fmean(defaults) if defaults else None  # type: ignore[arg-type]
    out: list[DuelingColumnMean] = []
    for column in season.columns:
        cid = column["column_id"]
        mean = means[cid]
        out.append(
            DuelingColumnMean(
                column_id=cid,
                submission_id=str(column["submission_id"]),
                owner_key=str(column.get("owner_key") or ""),
                public_default=bool(column.get("public_default")),
                scores=int(totals[cid][2]),
                cases=int(totals[cid][0]),
                mean=mean,
                default_gap=(None if mean is None or anchor is None else mean - anchor),
                below_floor=mean is not None and mean < DUELING_COLUMN_FLOOR,
            )
        )
    return out


async def _rotation(
    session: AsyncSession, season: DuelingSeason
) -> DuelingRotationView:
    """The season-open re-scoring and its progress, from the audit log."""
    window = await dueling_season_window(session, season.bench_version)
    standing = (
        "not_opened"
        if season.status in ("committed", "void")
        else "current"
        if window is not None and window.current == season.id
        else "provisional"
        if window is not None and window.previous == season.id
        else "expired"
    )
    recorded = dict((season.detail or {}).get("rotation") or {})
    cohort = [
        UUID(str(member["agent_id"]))
        for member in recorded.get("cohort", ())
        if isinstance(member, dict) and member.get("agent_id")
    ]
    latest: dict[tuple[UUID, str | None], ScoreAuditEntry] = {}
    if cohort:
        for entry in await session.scalars(
            # Only the newest lifecycle entry per (agent, validator).
            select(ScoreAuditEntry)
            .where(
                ScoreAuditEntry.agent_id.in_(cohort),
                ScoreAuditEntry.event.in_(SCORE_RETEST_EVENTS),
                ScoreAuditEntry.payload["bench_version"].as_integer()
                == season.bench_version,
            )
            .distinct(ScoreAuditEntry.agent_id, ScoreAuditEntry.validator_hotkey)
            .order_by(
                ScoreAuditEntry.agent_id,
                ScoreAuditEntry.validator_hotkey,
                ScoreAuditEntry.seq.desc(),
            )
        ):
            latest[(entry.agent_id, entry.validator_hotkey)] = entry
    pending = running = closed = 0
    for (agent_id, validator_hotkey), entry in latest.items():
        payload = entry.payload or {}
        ours = str(rotation_request_id(season.id, agent_id, validator_hotkey or ""))
        if ours not in (payload.get("request_id"), payload.get("retest_request_id")):
            continue  # this season never queued it, or a later re-test replaced it
        if entry.event == EVENT_SCORE_RETEST_QUEUED:
            pending += 1
        elif entry.event == EVENT_SCORE_RETEST_REQUESTED:
            running += 1
        else:
            closed += 1
    per_agent = dict(
        (
            await session.execute(
                select(Score.agent_id, func.count())
                .where(
                    Score.dueling_season_id == season.id,
                    Score.agent_id.in_(cohort or [UUID(int=0)]),
                )
                .group_by(Score.agent_id)
            )
        )
        .tuples()
        .all()
    )
    scores_in_season = await session.scalar(
        select(func.count())
        .select_from(Score)
        .where(Score.dueling_season_id == season.id)
    )
    confirmations_in_season = await session.scalar(
        select(func.count())
        .select_from(ConfirmationScore)
        .where(ConfirmationScore.dueling_season_id == season.id)
    )
    return DuelingRotationView(
        standing=standing,  # type: ignore[arg-type]
        source=recorded.get("source"),
        cohort=list(recorded.get("cohort", ())),
        queued_at=recorded.get("queued_at"),
        queued=int(recorded.get("queued", 0)),
        already_current=int(recorded.get("already_current", 0)),
        busy=int(recorded.get("busy", 0)),
        error=recorded.get("error"),
        pending=pending,
        running=running,
        closed=closed,
        cohort_scores_in_season=sum(int(n) for n in per_agent.values()),
        cohort_quorum_in_season=sum(
            1 for n in per_agent.values() if int(n) >= SCORING_QUORUM
        ),
        scores_in_season=int(scores_in_season or 0),
        confirmation_scores_in_season=int(confirmations_in_season or 0),
    )


async def _commitment_publications(
    session: AsyncSession, season: DuelingSeason
) -> tuple[list[GeneratorRoundCommitmentPublicationView], list[str]]:
    """Every validator publication of ``season``'s commitment, in its
    publisher order, plus who is elected right now."""
    now = datetime.now(UTC)
    publications = await season_publications(session, season.id)
    order = {
        hotkey: rank
        for rank, hotkey in enumerate(
            season_publisher_order(
                season.season_index, (p.validator_hotkey for p in publications)
            )
        )
    }
    views = [
        GeneratorRoundCommitmentPublicationView(
            validator_hotkey=p.validator_hotkey,
            status=(
                "expired"
                if p.status == "claimed" and _aware(p.claim_expires_at) <= now
                else p.status  # type: ignore[arg-type]
            ),
            claimed_at=p.claimed_at,
            claim_expires_at=p.claim_expires_at,
            reported_at=p.reported_at,
            block_number=p.block_number,
            extrinsic_hash=p.extrinsic_hash,
            detail=p.detail,
        )
        for p in sorted(publications, key=lambda p: order[p.validator_hotkey])
    ]
    elected = await elected_season_publishers(session, season, publications, now=now)
    return views, elected


def _aware(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value


async def _view(
    session: AsyncSession, season: DuelingSeason, *, full: bool
) -> DuelingSeasonView:
    revealed = season.status == "revealed"
    detail = season.detail or {}
    view: dict[str, Any] = {
        "id": season.id,
        "bench_version": season.bench_version,
        "season_index": season.season_index,
        "shadow": season.shadow,
        "status": season.status,
        "commitment": season.commitment,
        "committed_at": season.committed_at,
        "rounds_per_season": season.rounds_per_season,
        "settings_revision": season.settings_revision,
        "anchor_block": season.anchor_block,
        "anchor_block_hash": season.anchor_block_hash,
        "opened_at": season.opened_at,
        "closes_at_round": season.closes_at_round,
        "closed_at": season.closed_at,
        "reveal_at_epoch": season.reveal_at_epoch,
        "revealed_at": season.revealed_at,
        "void_reason": season.void_reason,
        "rotation_requested_at": season.rotation_requested_at,
        "rotation_immediate": season.rotation_immediate,
        "rotation_actor": season.rotation_actor,
        "rotation_reason": season.rotation_reason,
        "columns": season.columns,
        "fallback": detail.get("fallback"),
        "detail": {
            key: value
            for key, value in detail.items()
            if key not in _PRIVATE_DETAIL_KEYS
        }
        or None,
        "secret_hex": season.secret.hex() if revealed else None,
        "season_seed": season.season_seed if revealed else None,
        "commitment_publication": season.commitment_publication,
        "commitment_published_at": season.commitment_published_at,
        "commitment_block": season.commitment_block,
        "commitment_extrinsic_hash": season.commitment_extrinsic_hash,
        "commitment_error": season.commitment_error,
    }
    if full:
        view["batteries"] = [
            DuelingBatteryView(
                submission_id=row.submission_id,
                miner_hotkey=row.miner_hotkey,
                owner_key=row.owner_key,
                tree_sha256=row.tree_sha256,
                rank=row.rank,
                evidence=row.evidence,
                status=row.status,  # type: ignore[arg-type]
                attempts=row.attempts,
                grading_bench_version=row.grading_bench_version,
                error=row.error,
                scorer_version=row.scorer_version,
                finished_at=row.finished_at,
            )
            for row in await session.scalars(
                select(DuelingSeasonBattery)
                .where(DuelingSeasonBattery.season_id == season.id)
                .order_by(DuelingSeasonBattery.rank)
            )
        ]
        (
            view["commitment_publications"],
            view["commitment_publishers_elected"],
        ) = await _commitment_publications(session, season)
        view["column_means"] = await _column_means(session, season)
        view["rotation"] = await _rotation(session, season)
        view["slices"] = {
            str(status): int(count)
            for status, count in await session.execute(
                select(DuelingSlicePreparation.status, func.count())
                .where(DuelingSlicePreparation.season_id == season.id)
                .group_by(DuelingSlicePreparation.status)
            )
        }
    return DuelingSeasonView(**view)


def _spend(spend: RotationSpend) -> DuelingRotationSpend:
    return DuelingRotationSpend(
        runs=spend.runs, priced_runs=spend.priced_runs, cost_usd=spend.cost_usd
    )


async def _rotation_spend(
    session: AsyncSession, seasons: list[DuelingSeason]
) -> DuelingRotationSpendView:
    """Opening and catch-up rotation spend per season and over the last day."""
    opened = sorted(
        (s for s in seasons if s.opened_at is not None),
        key=lambda s: s.season_index,
        reverse=True,
    )
    by_season = await rotation_spend_by_season(session, (s.id for s in opened))
    day = await rotation_spend_since(session, datetime.now(UTC) - timedelta(days=1))
    rows = []
    for season in opened:
        spend = by_season.get(season.id)
        rows.append(
            DuelingSeasonSpendView(
                season_id=season.id,
                season_index=season.season_index,
                opening=_spend(spend.opening) if spend else DuelingRotationSpend(),
                catchup=_spend(spend.catchup) if spend else DuelingRotationSpend(),
            )
        )
    return DuelingRotationSpendView(
        last_24h_opening=_spend(day.opening),
        last_24h_catchup=_spend(day.catchup),
        seasons=rows,
    )


@router.get("/seasons", response_model=AdminDuelingSeasonsResponse)
async def admin_dueling_seasons(
    _admin: AdminDep, session: SessionDep
) -> AdminDuelingSeasonsResponse:
    """The dueling target, the open and committed seasons, and recent ones."""
    resolved = await load_settings(session)
    target = await dueling_target(session, resolved.settings)

    async def _status(*statuses: str, limit: int | None = None) -> list[DuelingSeason]:
        stmt = (
            select(DuelingSeason)
            .where(DuelingSeason.status.in_(statuses))
            .order_by(
                DuelingSeason.season_index.desc(), DuelingSeason.created_at.desc()
            )
        )
        if limit is not None:
            stmt = stmt.limit(limit)
        return list(await session.scalars(stmt))

    current = await _status("open")
    recent = await _status("closed", "revealed", "void", limit=_RECENT)
    floor = DUELING_MIN_BENCH_VERSION
    missing = await session.scalar(
        select(func.count())
        .select_from(Score)
        .where(
            Score.bench_version >= floor,
            (Score.dueling_season_id.is_(None)) | (Score.dueling.is_(None)),
        )
    )
    missing_confirmations = await session.scalar(
        select(func.count())
        .select_from(ConfirmationScore)
        .where(
            ConfirmationScore.bench_version >= floor,
            (ConfirmationScore.dueling_season_id.is_(None))
            | (ConfirmationScore.dueling.is_(None)),
        )
    )
    return AdminDuelingSeasonsResponse(
        scores_without_dueling=int(missing or 0),
        confirmation_scores_without_dueling=int(missing_confirmations or 0),
        target=DuelingTargetView(
            bench_version=target.bench_version,
            shadow=target.shadow,
            blocked=target.blocked,
            live_versions=sorted(target.live_versions),
        ),
        current=[await _view(session, s, full=True) for s in current],
        next=[await _view(session, s, full=True) for s in await _status("committed")],
        recent=[await _view(session, s, full=False) for s in recent],
        rotation_spend=await _rotation_spend(session, [*current, *recent]),
    )


@router.get("/seasons/{season_id}", response_model=DuelingSeasonView)
async def admin_dueling_season(
    season_id: UUID, _admin: AdminDep, session: SessionDep
) -> DuelingSeasonView:
    season = await session.get(DuelingSeason, season_id)
    if season is None:
        raise HTTPException(status_code=404, detail="unknown dueling season")
    return await _view(session, season, full=True)


def release_status(row: GeneratorSourceRelease, *, now: datetime) -> str:
    """Where a paid or pinned generator's source release stands."""
    if row.released_at is not None:
        return "released"
    if row.disclosure == SourceDisclosure.NEVER.value:
        # No clock leads to a release under this policy.
        return "withheld"
    if row.release_at is None:
        if row.first_season_id is None:
            # Paid only, and its paid clock is held (rejected or copy-held).
            return "held"
        if row.first_closed_at is None:
            return "waiting_close"
        if row.first_paid_at is not None:
            # Pinned season unrevealed and the paid clock is held.
            return "held"
        return "waiting_reveal"
    if row.release_at <= now:
        return "due"  # Released on the next season tick.
    return "embargoed"


@router.get("/source-releases", response_model=AdminGeneratorSourceReleasesResponse)
async def admin_generator_source_releases(
    _admin: AdminDep,
    session: SessionDep,
    status: Annotated[GeneratorSourceReleaseStatus | None, Query()] = None,
    submission_id: Annotated[UUID | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> AdminGeneratorSourceReleasesResponse:
    """Every paid or pinned generator's source release: why it exists, both
    clocks, due time and status."""
    now = datetime.now(UTC)
    rows = list(
        await session.scalars(
            select(GeneratorSourceRelease).order_by(
                GeneratorSourceRelease.release_at.asc().nulls_last(),
                GeneratorSourceRelease.submission_id,
            )
        )
    )
    counts: dict[str, int] = {}
    selected: list[tuple[GeneratorSourceRelease, str]] = []
    skipped = 0
    for row in rows:
        row_status = release_status(row, now=now)
        counts[row_status] = counts.get(row_status, 0) + 1
        if status is not None and row_status != status:
            continue
        if submission_id is not None and row.submission_id != submission_id:
            continue
        if skipped < offset:
            skipped += 1
            continue
        if len(selected) >= limit:
            continue
        selected.append((row, row_status))
    first_season_ids = {
        row.first_season_id for row, _ in selected if row.first_season_id is not None
    }
    first_revealed: dict[UUID, datetime | None] = {}
    if first_season_ids:
        for sid, revealed_at in (
            await session.execute(
                select(DuelingSeason.id, DuelingSeason.revealed_at).where(
                    DuelingSeason.id.in_(first_season_ids)
                )
            )
        ).all():
            first_revealed[sid] = revealed_at
    items = [
        GeneratorSourceReleaseView(
            submission_id=row.submission_id,
            miner_hotkey=row.miner_hotkey,
            owner_key=row.owner_key,
            tree_sha256=row.tree_sha256,
            source_sha256=row.source_sha256,
            release_reason=row.release_reason,  # type: ignore[arg-type]
            release_basis=release_basis(row),
            bench_version=row.bench_version,
            first_season_id=row.first_season_id,
            last_season_id=row.last_season_id,
            seasons=row.seasons,
            first_closed_at=row.first_closed_at,
            first_revealed_at=(
                None
                if row.first_season_id is None
                else first_revealed.get(row.first_season_id)
            ),
            last_revealed_at=row.last_revealed_at,
            first_paid_at=row.first_paid_at,
            first_paid_round_index=row.first_paid_round_index,
            pinned_release_at=row.pinned_release_at,
            paid_release_at=row.paid_release_at,
            notice_release_at=row.notice_release_at,
            created_at=row.created_at,
            embargo_hours=row.embargo_hours,
            disclosure=row.disclosure,
            release_at=row.release_at,
            released_at=row.released_at,
            scorer_version=row.scorer_version,
            status=row_status,  # type: ignore[arg-type]
            updated_at=row.updated_at,
        )
        for row, row_status in selected
    ]
    replay = await session.get(GeneratorPaymentReplayState, 1)
    return AdminGeneratorSourceReleasesResponse(
        items=items,
        counts=counts,
        payment_replay=(
            None
            if replay is None
            else GeneratorPaymentReplayView(
                processed_through=replay.processed_through,
                paying_pins=replay.paying_pins,
                full_replays=replay.full_replays,
                last_full_replay_at=replay.last_full_replay_at,
                last_full_replay_reason=replay.last_full_replay_reason,  # type: ignore[arg-type]
                last_full_replay_pins=replay.last_full_replay_pins,
                last_full_replay_ms=replay.last_full_replay_ms,
                last_advanced_at=replay.last_advanced_at,
                last_advance_pins=replay.last_advance_pins,
                last_advance_ms=replay.last_advance_ms,
            )
        ),
    )


@router.get("/slices", response_model=AdminDuelingSlicesResponse)
async def admin_dueling_slices(
    _admin: AdminDep,
    session: SessionDep,
    season_id: UUID | None = None,
    status: DuelingSliceStatus | None = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0, le=100_000)] = 0,
    preparation_id: UUID | None = None,
) -> AdminDuelingSlicesResponse:
    """Slice preparations, newest first, with latency, digests and whether a
    failed one can be retried (``retry_dueling_slice_preparation``)."""
    filters = []
    if preparation_id is not None:
        filters.append(DuelingSlicePreparation.id == preparation_id)
    if season_id is not None:
        filters.append(DuelingSlicePreparation.season_id == season_id)
    if status is not None:
        filters.append(DuelingSlicePreparation.status == status)
    rows = (
        await session.execute(
            select(
                DuelingSlicePreparation.id,
                DuelingSlicePreparation.season_id,
                DuelingSlicePreparation.run_seed,
                DuelingSlicePreparation.status,
                DuelingSlicePreparation.attempts,
                DuelingSlicePreparation.slice_sha256,
                func.coalesce(
                    func.octet_length(DuelingSlicePreparation.slice_bytes),
                    DuelingSlicePreparation.archive_raw_bytes,
                ).label("size"),
                DuelingSlicePreparation.bytes_pruned_at,
                DuelingSlicePreparation.bytes_archived_at,
                DuelingSlicePreparation.archive_verified_at,
                DuelingSlicePreparation.columns,
                DuelingSlicePreparation.error,
                DuelingSlicePreparation.scorer_version,
                DuelingSlicePreparation.requested_by,
                DuelingSlicePreparation.created_at,
                DuelingSlicePreparation.first_leased_at,
                DuelingSlicePreparation.lease_expires_at,
                DuelingSlicePreparation.ready_at,
                DuelingSlicePreparation.failed_at,
                DuelingSlicePreparation.retries,
                DuelingSlicePreparation.last_retry_at,
                DuelingSlicePreparation.last_retry_actor,
                DuelingSlicePreparation.last_retry_reason,
                DuelingSeason.season_index,
                DuelingSeason.bench_version,
                DuelingSeason.status.label("season_status"),
            )
            .join(DuelingSeason, DuelingSeason.id == DuelingSlicePreparation.season_id)
            .where(*filters)
            .order_by(
                DuelingSlicePreparation.created_at.desc(), DuelingSlicePreparation.id
            )
            .offset(offset)
            .limit(limit)
        )
    ).all()
    counts = {
        str(state): int(count)
        for state, count in await session.execute(
            select(DuelingSlicePreparation.status, func.count())
            .where(*filters)
            .group_by(DuelingSlicePreparation.status)
        )
    }
    views: list[DuelingSliceView] = []
    latencies: list[float] = []
    for row in rows:
        finished = row.ready_at or row.failed_at
        latency = (
            (finished - row.created_at).total_seconds()
            if finished is not None
            else None
        )
        if row.ready_at is not None and latency is not None:
            latencies.append(latency)
        refusal = _retry_refusal(row.status, row.error, row.season_status, force=False)
        views.append(
            DuelingSliceView(
                id=row.id,
                season_id=row.season_id,
                season_index=row.season_index,
                bench_version=row.bench_version,
                run_seed=str(row.run_seed),
                status=row.status,
                attempts=row.attempts,
                slice_sha256=row.slice_sha256,
                size_bytes=row.size,
                bytes_pruned=row.bytes_pruned_at is not None,
                bytes_archived=row.bytes_archived_at is not None,
                archive_verified_at=row.archive_verified_at,
                columns=row.columns,
                error=row.error,
                scorer_version=row.scorer_version,
                requested_by=row.requested_by,
                created_at=row.created_at,
                first_leased_at=row.first_leased_at,
                lease_expires_at=row.lease_expires_at,
                ready_at=row.ready_at,
                failed_at=row.failed_at,
                latency_seconds=latency,
                retries=row.retries,
                last_retry_at=row.last_retry_at,
                last_retry_actor=row.last_retry_actor,
                last_retry_reason=row.last_retry_reason,
                retryable=row.status == "failed" and refusal is None,
                retry_refusal=refusal if row.status == "failed" else None,
            )
        )
    p95 = None
    if latencies:
        ordered = sorted(latencies)
        # Nearest rank: the smallest latency with at least 95% of the page at
        # or below it, so the reported p95 is always an observed latency.
        p95 = ordered[math.ceil(0.95 * len(ordered)) - 1]
    return AdminDuelingSlicesResponse(
        slices=views,
        counts=counts,
        latency_p50_seconds=statistics.median(latencies) if latencies else None,
        latency_p95_seconds=p95,
    )


@router.post("/rotate", response_model=DuelingSeasonView)
async def admin_rotate_dueling_season(
    payload: AdminDuelingRotateRequest, _admin: AdminDep, session: SessionDep
) -> DuelingSeasonView:
    """Rotate the open season: it closes at the next round boundary (or now,
    with ``immediate``) and the next season opens at the following boundary
    on a fresh battery. Never swaps columns in place."""
    if payload.confirmation != ROTATE_DUELING_SEASON_CONFIRMATION:
        raise HTTPException(
            status_code=409,
            detail=f"confirmation must be exactly {ROTATE_DUELING_SEASON_CONFIRMATION}",
        )
    reason = payload.reason.strip()
    actor = payload.actor.strip()
    if len(reason) < 8 or not actor:
        raise HTTPException(
            status_code=422, detail="a rotation needs a reason (8+ chars) and an actor"
        )
    if payload.season_id is not None:
        season = await session.scalar(
            select(DuelingSeason)
            .where(DuelingSeason.id == payload.season_id)
            .with_for_update()
        )
    else:
        resolved = await load_settings(session)
        target = await dueling_target(session, resolved.settings)
        season = (
            await open_season(session, target.bench_version, for_update=True)
            if target.bench_version is not None
            else None
        )
    if season is None:
        raise HTTPException(
            status_code=404,
            detail=(
                "unknown dueling season"
                if payload.season_id is not None
                else "no open dueling season to rotate"
            ),
        )
    if season.status != "open":
        raise HTTPException(
            status_code=409,
            detail=f"season is {season.status}; only an open season rotates",
        )
    if season.rotation_requested_at is not None and (
        season.rotation_immediate or not payload.immediate
    ):
        raise HTTPException(
            status_code=409,
            detail=(
                f"season already rotated by {season.rotation_actor} at "
                f"{season.rotation_requested_at.isoformat()}"
            ),
        )
    now = datetime.now(UTC)
    season.rotation_requested_at = now
    season.rotation_immediate = payload.immediate
    season.rotation_actor = actor[:120]
    season.rotation_reason = reason
    record_operator_action(
        session,
        action="rotate_dueling_season",
        subject=f"dueling_season:{season.id}",
        actor=actor,
        reason=reason,
        detail={
            "season_index": season.season_index,
            "bench_version": season.bench_version,
            "immediate": payload.immediate,
        },
    )
    await session.commit()
    await session.refresh(season)
    return await _view(session, season, full=True)


@router.post(
    "/seasons/{season_id}/republish-commitment", response_model=DuelingSeasonView
)
async def admin_republish_dueling_season_commitment(
    season_id: UUID,
    payload: AdminDuelingCommitmentRepublishRequest,
    _admin: AdminDep,
    session: SessionDep,
) -> DuelingSeasonView:
    """Ask elected validators to publish a committed season's commitment again.

    Platform never publishes a commitment itself. This reopens publication
    (``pending``) and forgets every failed or unconfirmed validator claim, so
    the season's publisher order elects again from the validators fresh now.
    Confirmed publications are kept and still count toward the target.
    """
    if payload.confirmation != REPUBLISH_DUELING_COMMITMENT_CONFIRMATION:
        raise HTTPException(
            status_code=409,
            detail=(
                "confirmation must be exactly "
                f"{REPUBLISH_DUELING_COMMITMENT_CONFIRMATION}"
            ),
        )
    reason = payload.reason.strip()
    actor = payload.actor.strip()
    if len(reason) < 8 or not actor:
        raise HTTPException(
            status_code=422, detail="a republish needs a reason (8+ chars) and an actor"
        )
    season = await session.scalar(
        select(DuelingSeason).where(DuelingSeason.id == season_id).with_for_update()
    )
    if season is None:
        raise HTTPException(status_code=404, detail="unknown dueling season")
    if season.status != "committed":
        raise HTTPException(
            status_code=409,
            detail="a commitment published after the season opened proves nothing",
        )
    if "anchor_passed_at" in (season.detail or {}):
        # A successor held committed while its predecessor's close is
        # deferred: its anchor block already exists.
        raise HTTPException(
            status_code=409,
            detail=(
                "a commitment published after the season's anchor block proves nothing"
            ),
        )
    if season.commitment_publication == "published":
        raise HTTPException(
            status_code=409,
            detail="commitment publication already reached its validator target",
        )
    cleared = await session.execute(
        delete(DuelingSeasonCommitmentPublication).where(
            DuelingSeasonCommitmentPublication.season_id == season.id,
            DuelingSeasonCommitmentPublication.status != "confirmed",
        )
    )
    record_operator_action(
        session,
        action="republish_dueling_season_commitment",
        subject=f"dueling_season:{season.id}",
        actor=actor,
        reason=reason,
        detail={
            "season_index": season.season_index,
            "bench_version": season.bench_version,
            "previous": season.commitment_publication,
            "cleared_claims": int(cleared.rowcount or 0),  # type: ignore[attr-defined]
        },
    )
    season.commitment_publication = "pending"
    season.commitment_error = None
    await session.commit()
    await session.refresh(season)
    return await _view(session, season, full=True)


def _retry_refusal(
    status: str, error: str | None, season_status: str | None, *, force: bool
) -> str | None:
    """:func:`slice_retry_refusal` on already-read columns."""
    row = DuelingSlicePreparation(status=status, error=error)
    season = None if season_status is None else DuelingSeason(status=season_status)
    return slice_retry_refusal(row, season, force=force)


@router.post("/slices/{preparation_id}/retry", response_model=DuelingSliceView)
async def admin_retry_dueling_slice(
    preparation_id: UUID,
    payload: AdminDuelingSliceRetryRequest,
    _admin: AdminDep,
    session: SessionDep,
) -> DuelingSliceView:
    """Re-queue exactly one failed slice preparation: status pending, attempts
    kept, error cleared, so the next lease of its seed reserves it again."""
    expected = retry_dueling_slice_confirmation(preparation_id)
    if payload.confirmation != expected:
        raise HTTPException(
            status_code=409, detail=f"confirmation must be exactly {expected}"
        )
    reason = payload.reason.strip()
    actor = payload.actor.strip()
    if len(reason) < 8 or not actor:
        raise HTTPException(
            status_code=422, detail="a retry needs a reason (8+ chars) and an actor"
        )
    row = await session.scalar(
        select(DuelingSlicePreparation)
        .where(DuelingSlicePreparation.id == preparation_id)
        .with_for_update()
    )
    if row is None:
        raise HTTPException(status_code=404, detail="unknown slice preparation")
    if row.status != payload.expected_status or row.error != payload.expected_error:
        raise HTTPException(
            status_code=409,
            detail=(
                f"preparation is {row.status} with error {row.error!r}; re-read "
                "list_dueling_slices and retry against what it shows"
            ),
        )
    # Locked so a season closing concurrently cannot race the open check.
    season = await session.scalar(
        select(DuelingSeason).where(DuelingSeason.id == row.season_id).with_for_update()
    )
    refused = slice_retry_refusal(row, season, force=payload.force)
    if refused is not None:
        raise HTTPException(status_code=409, detail=refused)
    previous_error = row.error
    previous_columns = row.columns
    previous_scorer_version = row.scorer_version
    retry_slice(row, actor=actor[:120], reason=reason, now=datetime.now(UTC))
    record_operator_action(
        session,
        action="retry_dueling_slice_preparation",
        subject=f"dueling_slice:{row.id}",
        actor=actor,
        reason=reason,
        detail={
            "season_id": str(row.season_id),
            "run_seed": str(row.run_seed),
            "previous_error": previous_error,
            "previous_columns": previous_columns,
            "previous_scorer_version": previous_scorer_version,
            "attempts": row.attempts,
            "retries": row.retries,
            "force": payload.force,
        },
    )
    await session.commit()
    listing = await admin_dueling_slices(
        _admin,
        session,
        season_id=None,
        status=None,
        limit=1,
        offset=0,
        preparation_id=preparation_id,
    )
    return listing.slices[0]
