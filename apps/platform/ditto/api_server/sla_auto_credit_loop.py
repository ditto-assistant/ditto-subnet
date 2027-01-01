"""Automated >SLA wait upload-credit policy and periodic sweep loop.

Issues one free upload credit via :func:`grant_upload_credit` when a paid,
non-shadow agent submission has passed Stage-1, been council-``accepted``,
still has no minted PoPI receipt and no active decline decision, and has
waited at least ``popi_settings.sla_auto_credit_wait_hours`` (default 48h).

Wait clock
----------
Wait duration is measured from ``popi_evaluations.evaluated_at`` on the active
(``superseded_at IS NULL``) ``track = 'agent'``, ``stage1_gate_passed = true``,
``council_status = 'accepted'`` row. ``evaluated_at`` is server-stamped at
council verdict time, immutable on the evaluation row, and reset if an
evaluation is superseded and retried — so it measures exact post-council review
wait time without letting miners game the clock via upload or screening delays.

Guardrails
----------
1. **Explicit policy toggle (off by default):** inert while
   ``popi_settings.sla_auto_credit_enabled`` is ``False``.
2. **Paid submissions only:** requires an ``evaluation_payments`` row with
   ``amount_rao > 0`` and ``FEE_PAID`` (``credit_origin IS DISTINCT FROM
   'operator_grant'``), preventing free credit-spent uploads from chaining into
   further free credits.
3. **One credit per upload:** enforced by ``upload_credit_grants`` primary key
   and filtered out in SQL.
4. **Per-owner fairness & manual-credit dedup:** an owner ``miner_coldkey``
   cannot receive an automated SLA credit while it holds *any* unspent,
   non-expired upload credit (manual or automated), OR while it has received
   *any* upload credit grant (manual or automated) within the last
   ``sla_auto_credit_wait_hours``.
5. **24-hour global circuit breaker:** at most
   ``popi_settings.sla_auto_credit_daily_cap`` (default 25) automated SLA
   credits may be minted in any rolling 24-hour window.
6. **Multi-replica safety & idempotency:** serialized by a transaction-scoped
   PostgreSQL advisory lock; each grant runs inside a savepoint so a concurrent
   manual grant never aborts the sweep.
"""

from __future__ import annotations

import asyncio
import logging
import os
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from time import monotonic
from typing import TYPE_CHECKING, Final
from uuid import UUID

from sqlalchemy import Text, and_, cast, exists, func, select, text

from ditto.api_models.agent_status import SCOREABLE_AGENT_STATUSES
from ditto.api_models.popi import PopiSlaAutoCreditLoopRuntime
from ditto.api_server import popi as popi_lane
from ditto.api_server import popi_declines
from ditto.db.models import (
    Agent,
    BannedHotkey,
    EvaluationPayment,
    PopiEvaluation,
    PopiReceipt,
    UploadCreditGrant,
)
from ditto.db.queries.payments import FEE_PAID, credit_expires_at
from ditto.db.queries.upload_credit_grants import (
    UploadCreditRefusedError,
    grant_upload_credit,
)
from ditto.metrics import (
    SLA_AUTO_CREDIT_GRANTED,
    SLA_AUTO_CREDIT_SKIPPED,
    SLA_AUTO_CREDIT_SWEEP_DURATION_SECONDS,
    SLA_AUTO_CREDIT_SWEEP_RUNS,
)

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

logger = logging.getLogger(__name__)

SLA_AUTO_CREDIT_ACTOR: Final = "sla_auto_credit"
SLA_AUTO_CREDIT_OPERATOR_PROOF: Final = "automated_sla_policy"
SLA_AUTO_CREDIT_LOCK_KEY: Final = "popi-sla-auto-credit-sweep"
DEFAULT_SLA_AUTO_CREDIT_INTERVAL_SECONDS: Final = 300.0


def _parse_env_float(name: str, default: float) -> float:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        return float(raw.strip())
    except ValueError:
        logger.warning("invalid float for %s=%r; using default %s", name, raw, default)
        return default


def _as_utc(value: datetime) -> datetime:
    return value.astimezone(UTC) if value.tzinfo else value.replace(tzinfo=UTC)


def format_sla_credit_reason(
    *,
    evaluation_id: UUID,
    wait_hours: float,
    sla_hours: int,
) -> str:
    """Structured audit reason recorded on every automated SLA upload credit."""
    return (
        f"Automated SLA upload credit: council-accepted evaluation "
        f"{evaluation_id} waited {wait_hours:.1f}h (>={sla_hours}h SLA) "
        f"without receipt or decline."
    )


@dataclass(frozen=True, slots=True)
class _SlaCandidate:
    agent_id: UUID
    submission_id: str
    evaluation_id: UUID
    evaluated_at: datetime
    miner_hotkey: str
    miner_coldkey: str


async def count_sla_auto_credits_since(
    session: AsyncSession,
    *,
    since: datetime,
) -> int:
    """Count automated SLA credits issued since ``since`` (inclusive)."""
    total = await session.scalar(
        select(func.count())
        .select_from(UploadCreditGrant)
        .where(
            UploadCreditGrant.granted_by == SLA_AUTO_CREDIT_ACTOR,
            UploadCreditGrant.granted_at >= _as_utc(since),
        )
    )
    return int(total or 0)


async def _try_acquire_sla_sweep_lock(session: AsyncSession) -> bool:
    """Try a non-blocking transaction-scoped advisory lock for the SLA sweep."""
    acquired = await session.scalar(
        text("SELECT pg_try_advisory_xact_lock(hashtextextended(:key, 0))"),
        {"key": SLA_AUTO_CREDIT_LOCK_KEY},
    )
    return bool(acquired)


async def _load_sla_candidates(
    session: AsyncSession,
    *,
    cutoff: datetime,
) -> list[_SlaCandidate]:
    """Load paid, non-shadow, unbanned, ungranted, unminted waiting candidates.

    Ordered oldest-waiting first (``evaluated_at ASC, agent_id ASC``) so daily
    cap pressure and per-owner rate limits always favor the longest-waiting
    submission deterministically.
    """
    agent_id_text = cast(Agent.agent_id, Text)

    has_grant = exists().where(UploadCreditGrant.original_agent_id == Agent.agent_id)
    has_receipt = exists().where(
        PopiReceipt.track == "agent",
        PopiReceipt.submission_id == PopiEvaluation.submission_id,
    )
    is_banned = exists().where(BannedHotkey.hotkey == Agent.miner_hotkey)

    rows = (
        await session.execute(
            select(
                Agent.agent_id,
                PopiEvaluation.submission_id,
                PopiEvaluation.evaluation_id,
                PopiEvaluation.evaluated_at,
                Agent.miner_hotkey,
                EvaluationPayment.miner_coldkey,
            )
            .join(
                Agent,
                and_(
                    agent_id_text == PopiEvaluation.submission_id,
                    Agent.sha256 == PopiEvaluation.source_sha256,
                ),
            )
            .join(EvaluationPayment, EvaluationPayment.agent_id == Agent.agent_id)
            .where(
                PopiEvaluation.track == "agent",
                PopiEvaluation.superseded_at.is_(None),
                PopiEvaluation.stage1_gate_passed.is_(True),
                PopiEvaluation.council_status == "accepted",
                PopiEvaluation.evaluated_at <= _as_utc(cutoff),
                Agent.shadow.is_(False),
                Agent.status.in_(SCOREABLE_AGENT_STATUSES),
                EvaluationPayment.amount_rao > 0,
                FEE_PAID,
                ~has_grant,
                ~has_receipt,
                ~is_banned,
            )
            .order_by(
                PopiEvaluation.evaluated_at.asc(),
                Agent.agent_id.asc(),
                PopiEvaluation.evaluation_id.asc(),
            )
        )
    ).all()

    candidates: list[_SlaCandidate] = []
    seen_agents: set[UUID] = set()
    for row in rows:
        if row.agent_id in seen_agents:
            continue
        seen_agents.add(row.agent_id)
        candidates.append(
            _SlaCandidate(
                agent_id=row.agent_id,
                submission_id=str(row.submission_id),
                evaluation_id=row.evaluation_id,
                evaluated_at=_as_utc(row.evaluated_at),
                miner_hotkey=str(row.miner_hotkey),
                miner_coldkey=str(row.miner_coldkey),
            )
        )
    return candidates


async def _load_owner_credit_guards(
    session: AsyncSession,
    *,
    coldkeys: set[str],
    now: datetime,
    window_start: datetime,
) -> tuple[set[str], set[str]]:
    """Return coldkeys blocked by an unspent credit or a recent grant.

    Considers ALL rows in ``upload_credit_grants`` (both manual operator grants
    and automated SLA grants) so manual grants are never double-granted by the
    automated sweep.
    """
    if not coldkeys:
        return set(), set()

    rows = (
        await session.execute(
            select(UploadCreditGrant, EvaluationPayment)
            .join(
                EvaluationPayment,
                and_(
                    EvaluationPayment.block_hash == UploadCreditGrant.block_hash,
                    EvaluationPayment.extrinsic_index
                    == UploadCreditGrant.extrinsic_index,
                ),
            )
            .where(UploadCreditGrant.miner_coldkey.in_(coldkeys))
        )
    ).tuples()

    has_unspent: set[str] = set()
    has_recent: set[str] = set()
    now_utc = _as_utc(now)
    window_utc = _as_utc(window_start)
    for grant, credit in rows:
        if credit.agent_id is None and credit_expires_at(credit) > now_utc:
            has_unspent.add(grant.miner_coldkey)
        if _as_utc(grant.granted_at) >= window_utc:
            has_recent.add(grant.miner_coldkey)
    return has_unspent, has_recent


def _empty_counters() -> dict[str, int]:
    return {
        "candidates": 0,
        "granted": 0,
        "skipped_declined": 0,
        "skipped_owner_unspent_credit": 0,
        "skipped_owner_rate_limit": 0,
        "skipped_daily_cap": 0,
        "skipped_refused": 0,
    }


class SlaAutoCreditLoop:
    """Platform-role periodic loop issuing automated >SLA upload credits."""

    def __init__(
        self,
        *,
        session_maker: async_sessionmaker[AsyncSession],
        interval_seconds: float | None = None,
        now_fn: Callable[[], datetime] | None = None,
    ) -> None:
        resolved_interval = (
            interval_seconds
            if interval_seconds is not None
            else _parse_env_float(
                "SLA_AUTO_CREDIT_INTERVAL_SECONDS",
                DEFAULT_SLA_AUTO_CREDIT_INTERVAL_SECONDS,
            )
        )
        if resolved_interval <= 0:
            raise ValueError("SLA auto-credit loop interval must be positive")

        self._session_maker = session_maker
        self._interval_seconds = resolved_interval
        self._now_fn = now_fn or (lambda: datetime.now(UTC))

        self._stop = asyncio.Event()
        self._tick_lock = asyncio.Lock()
        self._task: asyncio.Task[None] | None = None
        self._last_started: datetime | None = None
        self._last_finished: datetime | None = None
        self._last_skip_reason: str | None = None
        self._last_counters: dict[str, int] = {}
        self._last_error: str | None = None
        self._observed_enabled: bool = False
        self._observed_wait_hours: int = 48
        self._observed_daily_cap: int = 25

    def runtime(
        self,
        *,
        enabled: bool | None = None,
        wait_hours: int | None = None,
        daily_cap: int | None = None,
        granted_last_24h: int = 0,
    ) -> PopiSlaAutoCreditLoopRuntime:
        """Health snapshot surfaced in ``GET /api/v1/admin/popi/status``."""
        running = self._task is not None and not self._task.done()
        return PopiSlaAutoCreditLoopRuntime(
            running=running,
            enabled=self._observed_enabled if enabled is None else enabled,
            wait_hours=self._observed_wait_hours if wait_hours is None else wait_hours,
            daily_cap=self._observed_daily_cap if daily_cap is None else daily_cap,
            granted_last_24h=granted_last_24h,
            interval_seconds=self._interval_seconds,
            last_tick_started_at=self._last_started,
            last_tick_finished_at=self._last_finished,
            last_skip_reason=self._last_skip_reason,
            last_tick_counters=dict(self._last_counters),
            last_tick_error=self._last_error,
        )

    async def start(self) -> None:
        if self._task is not None:
            return
        self._stop = asyncio.Event()
        self._task = asyncio.create_task(self._run(), name="popi-sla-auto-credit-loop")

    async def aclose(self) -> None:
        self._stop.set()
        task, self._task = self._task, None
        if task is not None:
            await task

    async def _run(self) -> None:
        while not self._stop.is_set():
            try:
                await self.tick()
            except Exception as exc:  # noqa: BLE001 — keep background loop alive
                self._last_error = f"{type(exc).__name__}: {exc}"[:500]
                self._last_finished = self._now_fn()
                logger.exception("SLA auto upload-credit loop tick failed")
            try:
                await asyncio.wait_for(
                    self._stop.wait(), timeout=self._interval_seconds
                )
            except TimeoutError:
                continue

    def _finish(
        self,
        counters: dict[str, int],
        *,
        skip_reason: str | None,
        finished_at: datetime,
    ) -> None:
        self._last_counters = dict(counters)
        self._last_skip_reason = skip_reason
        self._last_finished = finished_at

    async def tick(self, *, now: datetime | None = None) -> dict[str, int]:
        """Run one bounded, lock-serialized SLA credit sweep."""
        async with self._tick_lock:
            return await self._tick_unlocked(now=now)

    async def _tick_unlocked(self, *, now: datetime | None = None) -> dict[str, int]:
        started_mono = monotonic()
        ts = _as_utc(now if now is not None else self._now_fn())
        self._last_started = ts
        self._last_error = None
        counters = _empty_counters()
        skip_reason: str | None = None
        outcome = "completed"
        committed = False

        try:
            async with self._session_maker() as session, session.begin():
                settings, _ = await popi_lane.load_settings(session)
                self._observed_enabled = settings.sla_auto_credit_enabled
                self._observed_wait_hours = settings.sla_auto_credit_wait_hours
                self._observed_daily_cap = settings.sla_auto_credit_daily_cap

                if not settings.sla_auto_credit_enabled:
                    skip_reason = "disabled_by_settings"
                    outcome = "disabled"
                elif not await _try_acquire_sla_sweep_lock(session):
                    skip_reason = "lock_busy"
                    outcome = "busy"
                else:
                    wait_hours = settings.sla_auto_credit_wait_hours
                    daily_cap = settings.sla_auto_credit_daily_cap
                    granted_24h = await count_sla_auto_credits_since(
                        session, since=ts - timedelta(hours=24)
                    )
                    remaining_cap = max(0, daily_cap - granted_24h)
                    if remaining_cap == 0:
                        skip_reason = "daily_cap_reached"
                        outcome = "capped"
                        logger.warning(
                            "SLA auto upload-credit sweep reached 24h daily cap "
                            "(granted_24h=%d daily_cap=%d)",
                            granted_24h,
                            daily_cap,
                        )
                    else:
                        cutoff = ts - timedelta(hours=wait_hours)
                        candidates = await _load_sla_candidates(session, cutoff=cutoff)
                        counters["candidates"] = len(candidates)
                        if candidates:
                            decisions = await popi_declines.load(
                                session, [c.submission_id for c in candidates]
                            )
                            active_candidates: list[_SlaCandidate] = []
                            for cand in candidates:
                                decision = decisions.get(
                                    ("agent", cand.submission_id), popi_declines.NONE
                                )
                                if decision.active:
                                    counters["skipped_declined"] += 1
                                    continue
                                active_candidates.append(cand)

                            if active_candidates:
                                (
                                    has_unspent,
                                    has_recent,
                                ) = await _load_owner_credit_guards(
                                    session,
                                    coldkeys={
                                        c.miner_coldkey for c in active_candidates
                                    },
                                    now=ts,
                                    window_start=cutoff,
                                )
                                for cand in active_candidates:
                                    if cand.miner_coldkey in has_unspent:
                                        counters["skipped_owner_unspent_credit"] += 1
                                        continue
                                    if cand.miner_coldkey in has_recent:
                                        counters["skipped_owner_rate_limit"] += 1
                                        continue
                                    if counters["granted"] >= remaining_cap:
                                        counters["skipped_daily_cap"] += 1
                                        skip_reason = "daily_cap_reached"
                                        outcome = "capped"
                                        continue

                                    waited_hours = max(
                                        0.0,
                                        (ts - cand.evaluated_at).total_seconds()
                                        / 3600.0,
                                    )
                                    reason = format_sla_credit_reason(
                                        evaluation_id=cand.evaluation_id,
                                        wait_hours=waited_hours,
                                        sla_hours=wait_hours,
                                    )
                                    try:
                                        async with session.begin_nested():
                                            await grant_upload_credit(
                                                session,
                                                agent_id=cand.agent_id,
                                                reason=reason,
                                                granted_by=SLA_AUTO_CREDIT_ACTOR,
                                                operator_proof=SLA_AUTO_CREDIT_OPERATOR_PROOF,
                                                now=ts,
                                            )
                                    except UploadCreditRefusedError as err:
                                        counters["skipped_refused"] += 1
                                        logger.info(
                                            "SLA auto upload-credit candidate refused "
                                            "agent_id=%s refusal=%s",
                                            cand.agent_id,
                                            err.refusal,
                                        )
                                        continue

                                    has_unspent.add(cand.miner_coldkey)
                                    has_recent.add(cand.miner_coldkey)
                                    counters["granted"] += 1
                                    logger.info(
                                        "SLA auto upload credit granted agent_id=%s "
                                        "evaluation_id=%s miner_coldkey=%s "
                                        "waited_hours=%.1f sla_hours=%d",
                                        cand.agent_id,
                                        cand.evaluation_id,
                                        cand.miner_coldkey,
                                        waited_hours,
                                        wait_hours,
                                    )
            committed = True
        except Exception as exc:
            self._last_error = f"{type(exc).__name__}: {exc}"[:500]
            outcome = "error"
            raise
        finally:
            SLA_AUTO_CREDIT_SWEEP_DURATION_SECONDS.observe(monotonic() - started_mono)
            SLA_AUTO_CREDIT_SWEEP_RUNS.labels(outcome=outcome).inc()
            if committed:
                if counters["granted"] > 0:
                    SLA_AUTO_CREDIT_GRANTED.inc(counters["granted"])
                for reason_key, metric_label in (
                    ("skipped_declined", "declined"),
                    ("skipped_owner_unspent_credit", "owner_unspent_credit"),
                    ("skipped_owner_rate_limit", "owner_rate_limit"),
                    ("skipped_daily_cap", "daily_cap"),
                    ("skipped_refused", "refused"),
                ):
                    if counters[reason_key] > 0:
                        SLA_AUTO_CREDIT_SKIPPED.labels(reason=metric_label).inc(
                            counters[reason_key]
                        )
            self._finish(
                counters if committed else _empty_counters(),
                skip_reason=skip_reason,
                finished_at=ts,
            )
        return counters
