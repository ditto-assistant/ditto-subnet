"""Automated bounded background loop for the SN118 PoPI Multi-Model Council.

Periodically discovers recently finalized Stage-1 gate-passing submissions across
both tracks (active-bench agents meeting ``agent_gate_quality_floor`` and scored
generators meeting ``generator_gate_discrimination_floor`` within
``gate_window_days``) that do not yet have a ``popi_evaluations`` row for
``(track, submission_id, source_sha256)``.

Safety and operational invariants:
- **Gated execution:** No-op unless ``popi_settings.mode != "off"`` AND a
  council provider API key (``POPI_COUNCIL_API_KEY``, configured judge/config
  key, or ``OPENROUTER_API_KEY`` strictly when ``api_base == DEFAULT_API_BASE``)
  is present. Logs clearly and records ``last_skip_reason`` when skipped.
- **No untrusted execution:** Reads submission tarballs purely as bounded UTF-8
  text via :class:`TarSourceInspector` (same read-only path as Backroom source
  inspection) after verifying exact SHA-256 integrity.
- **No long-held transactions:** Storage downloads, archive decompression, and
  external LLM HTTP calls execute strictly outside database transactions.
- **Bounded concurrency & backoff:** Evaluates at most ``concurrency``
  submissions in parallel (default 3) and ``max_per_tick`` per sweep (default
  10), with per-submission backoff on transient fetch/runtime errors so one
  broken artifact never starves the queue.
- **Fail-closed judging, operator-gated minting:** Council errors fail closed
  to ``needs_human_review`` via :class:`PopiCouncilEvaluator` and persist via
  :func:`ditto.api_server.popi.record_evaluation`. Receipts are NEVER
  auto-minted here.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import zlib
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from time import monotonic
from typing import Any, Final, Literal, Protocol
from uuid import UUID

from sqlalchemy import Text, cast, exists, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import aliased, defer

from ditto.api_models.agent_status import AgentStatus
from ditto.api_models.popi import (
    PopiCouncilLoopRuntime,
    PopiEvaluationRow,
    PopiMode,
    PopiSettingsValues,
    PopiTrack,
)
from ditto.api_server import popi as popi_lane
from ditto.api_server.popi_council import (
    DEFAULT_API_BASE,
    DEFAULT_MAX_TOKENS,
    DEFAULT_PRIMARY_JUDGES,
    DEFAULT_REASONING_EFFORT,
    DEFAULT_TIEBREAKER_JUDGE,
    DEFAULT_TIMEOUT_SECONDS,
    VALID_REASONING_EFFORTS,
    CouncilConfig,
    CouncilJudgeSpec,
    CouncilModelClient,
    PopiCouncilEvaluator,
    SubmissionArtifact,
    _parse_judge_spec,
    load_live_capabilities,
    resolve_judge_api_key,
)
from ditto.api_server.source_inspect import (
    MAX_TARBALL_BYTES,
    SourceInspectError,
    TarSourceInspector,
)
from ditto.api_server.starter_kit import (
    align_candidate_paths,
    is_stock_kit_text,
    starter_kit_head_text,
)
from ditto.api_server.storage import ObjectDownloadFailedError
from ditto.db.models import (
    Agent,
    GeneratorSubmission,
    PopiEvaluation,
    Score,
)
from ditto.db.queries.benchmark_rollout import active_bench_version
from ditto.db.queries.payments import get_miner_coldkeys_for_agents
from ditto.db.queries.scores import MIN_ELIGIBLE_CASES

logger = logging.getLogger(__name__)

DEFAULT_POPI_COUNCIL_INTERVAL_SECONDS: Final = 30.0
DEFAULT_POPI_COUNCIL_MAX_PER_TICK: Final = 10
DEFAULT_POPI_COUNCIL_CONCURRENCY: Final = 3
DEFAULT_POPI_COUNCIL_BACKOFF_SECONDS: Final = 1800.0
AGENT_SNAPSHOT_MAX_FILES: Final = 512
AGENT_SNAPSHOT_MAX_BYTES: Final = 8 * 1024 * 1024
GENERATOR_SNAPSHOT_MAX_FILES: Final = 512
GENERATOR_SNAPSHOT_MAX_BYTES: Final = 4 * 1024 * 1024
COUNCIL_LOOP_ACTOR: Final = "platform:popi-council-loop"

_PROSE_DECLARATION_NAMES: Final[frozenset[str]] = frozenset(
    {"declaration.md", "readme.md", "design.md", "notes.md"}
)
_LOCK_NAMESPACE: Final = "popi-council-eval-v1"


class CouncilArtifactStore(Protocol):
    async def get_object(self, *, key: str, max_bytes: int) -> bytes: ...


class ArtifactFetchError(Exception):
    """Transient or permanent failure loading/unpacking a submission artifact."""


@dataclass(frozen=True)
class _PersistOutcome:
    status: Literal["persisted", "skipped_existing", "skipped_mode_off"]
    row: PopiEvaluationRow | None = None


@dataclass(frozen=True)
class _GateCandidate:
    track: PopiTrack
    submission_id: str
    submission_uuid: UUID
    miner_coldkey: str
    miner_hotkey: str
    source_sha256: str
    stage1_score: float
    finalized_at: datetime

    @property
    def identity_key(self) -> tuple[str, str, str]:
        return (self.track, self.submission_id, self.source_sha256)


def _strip_owner_prefix(owner_key: str) -> str:
    if owner_key.startswith("coldkey:"):
        return owner_key.removeprefix("coldkey:")
    if owner_key.startswith("hotkey:"):
        return owner_key.removeprefix("hotkey:")
    return owner_key


def _advisory_lock_keys(
    track: str, submission_id: str, source_sha256: str
) -> tuple[int, int]:
    """Deterministic signed-int32 pair for ``pg_advisory_xact_lock``."""
    raw = f"{_LOCK_NAMESPACE}:{track}:{submission_id}:{source_sha256}".encode()
    digest = hashlib.sha256(raw).digest()
    k1 = int.from_bytes(digest[:4], "big", signed=True)
    k2 = int.from_bytes(digest[4:8], "big", signed=True)
    return k1, k2


def _parse_env_float(name: str, default: float) -> float:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError:
        logger.warning("Ignoring invalid %s=%r; using default %s", name, raw, default)
        return default
    return value if value > 0 else default


def _parse_env_int(name: str, default: int) -> int:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        logger.warning("Ignoring invalid %s=%r; using default %s", name, raw, default)
        return default
    return value if value > 0 else default


def council_config_from_env() -> CouncilConfig:
    """Build :class:`CouncilConfig` from environment variables with safe defaults."""
    primary_raw = os.environ.get("POPI_COUNCIL_PRIMARY_MODELS", "").strip()
    primary_judges: tuple[CouncilJudgeSpec, ...] = DEFAULT_PRIMARY_JUDGES
    if primary_raw:
        parsed = tuple(
            _parse_judge_spec(item) for item in primary_raw.split(",") if item.strip()
        )
        if len(parsed) >= 2:
            primary_judges = parsed

    tiebreaker_env = os.environ.get("POPI_COUNCIL_TIEBREAKER_MODEL")
    tiebreaker: CouncilJudgeSpec | None = DEFAULT_TIEBREAKER_JUDGE
    if tiebreaker_env is not None:
        tiebreaker = (
            _parse_judge_spec(tiebreaker_env) if tiebreaker_env.strip() else None
        )

    api_base = os.environ.get("POPI_COUNCIL_API_BASE", "").strip() or DEFAULT_API_BASE
    api_key = os.environ.get("POPI_COUNCIL_API_KEY", "").strip()
    timeout_seconds = _parse_env_float(
        "POPI_COUNCIL_TIMEOUT_SECONDS", DEFAULT_TIMEOUT_SECONDS
    )
    max_tokens = _parse_env_int("POPI_COUNCIL_MAX_TOKENS", DEFAULT_MAX_TOKENS)
    reasoning_env = os.environ.get("POPI_COUNCIL_REASONING_EFFORT")
    reasoning_effort: str | None = DEFAULT_REASONING_EFFORT
    if reasoning_env is not None:
        normalized_effort = reasoning_env.strip().lower()
        if not normalized_effort or normalized_effort in ("none", "off"):
            reasoning_effort = None
        elif normalized_effort in VALID_REASONING_EFFORTS:
            reasoning_effort = normalized_effort
        else:
            logger.warning(
                "Ignoring invalid POPI_COUNCIL_REASONING_EFFORT=%r; using default %r",
                reasoning_env,
                DEFAULT_REASONING_EFFORT,
            )
    return CouncilConfig(
        primary_judges=primary_judges,
        tiebreaker_judge=tiebreaker,
        api_base=api_base,
        api_key=api_key,
        timeout_seconds=timeout_seconds,
        max_tokens=max_tokens,
        reasoning_effort=reasoning_effort,
        actor=COUNCIL_LOOP_ACTOR,
    )


def _extract_tarball_texts(
    tar_bytes: bytes,
    *,
    expected_sha256: str,
    max_files: int,
    max_total_bytes: int,
) -> dict[str, str]:
    """Verify archive digest and extract bounded UTF-8 text files (sync/CPU)."""
    actual_sha = hashlib.sha256(tar_bytes).hexdigest()
    if actual_sha != expected_sha256:
        raise ArtifactFetchError(
            f"stored tarball digest mismatch: expected {expected_sha256[:12]}, "
            f"got {actual_sha[:12]}"
        )
    try:
        inspector = TarSourceInspector(tar_bytes)
        snapshot = inspector.read_text_snapshot(
            max_files=max_files,
            max_total_bytes=max_total_bytes,
        )
    except (SourceInspectError, zlib.error) as exc:
        raise ArtifactFetchError(f"failed to unpack source tarball: {exc}") from exc
    return snapshot.texts


def _prepare_agent_files(
    raw_files: dict[str, str],
    *,
    kit_head: dict[str, str] | None,
) -> tuple[dict[str, str], dict[str, str]]:
    """Align agent paths and subtract untouched starter-kit files for clean diffs."""
    aligned = align_candidate_paths(raw_files)
    if not kit_head:
        return aligned, {}

    submission_files: dict[str, str] = {}
    base_files: dict[str, str] = {}
    for path, content in aligned.items():
        basename = path.rsplit("/", 1)[-1].lower()
        # Keep miner declaration/prose files even if small or similar; skip
        # verbatim/normalized stock starter-kit code so diff budget goes to
        # the miner's actual delta.
        if basename not in _PROSE_DECLARATION_NAMES and is_stock_kit_text(content):
            continue
        submission_files[path] = content
        if path in kit_head:
            base_files[path] = kit_head[path]
    return submission_files, base_files


class PopiCouncilLoop:
    """Bounded fail-closed background runner for the PoPI Multi-Model Council."""

    def __init__(
        self,
        *,
        session_maker: async_sessionmaker[AsyncSession],
        storage: CouncilArtifactStore | None = None,
        council_config: CouncilConfig | None = None,
        client: CouncilModelClient | None = None,
        interval_seconds: float | None = None,
        max_per_tick: int | None = None,
        concurrency: int | None = None,
        backoff_seconds: float = DEFAULT_POPI_COUNCIL_BACKOFF_SECONDS,
        now_fn: Callable[[], datetime] | None = None,
        starter_kit_loader: Callable[[], dict[str, str]] | None = None,
    ) -> None:
        resolved_interval = (
            interval_seconds
            if interval_seconds is not None
            else _parse_env_float(
                "POPI_COUNCIL_INTERVAL_SECONDS", DEFAULT_POPI_COUNCIL_INTERVAL_SECONDS
            )
        )
        resolved_max = (
            max_per_tick
            if max_per_tick is not None
            else _parse_env_int(
                "POPI_COUNCIL_MAX_PER_TICK", DEFAULT_POPI_COUNCIL_MAX_PER_TICK
            )
        )
        resolved_concurrency = (
            concurrency
            if concurrency is not None
            else _parse_env_int(
                "POPI_COUNCIL_CONCURRENCY", DEFAULT_POPI_COUNCIL_CONCURRENCY
            )
        )
        if resolved_interval <= 0:
            raise ValueError("PoPI council loop interval must be positive")
        if resolved_max <= 0:
            raise ValueError("PoPI council loop max_per_tick must be positive")
        if resolved_concurrency <= 0:
            raise ValueError("PoPI council loop concurrency must be positive")
        if backoff_seconds < 0:
            raise ValueError("PoPI council loop backoff_seconds must be non-negative")

        self._session_maker = session_maker
        self._storage = storage
        self._explicit_config = council_config
        self._client = client
        self._interval_seconds = resolved_interval
        self._max_per_tick = resolved_max
        self._concurrency = resolved_concurrency
        self._backoff_seconds = backoff_seconds
        self._now_fn = now_fn or (lambda: datetime.now(UTC))
        self._starter_kit_loader = starter_kit_loader or starter_kit_head_text

        self._stop = asyncio.Event()
        self._tick_lock = asyncio.Lock()
        self._task: asyncio.Task[None] | None = None
        self._last_started: datetime | None = None
        self._last_finished: datetime | None = None
        self._last_skip_reason: str | None = None
        self._observed_mode: PopiMode | None = None
        self._last_counters: dict[str, int] = {}
        self._last_error: str | None = None
        self._backoff: dict[tuple[str, str, str], float] = {}

    def _active_config(self) -> CouncilConfig:
        if self._explicit_config is not None:
            return self._explicit_config
        return council_config_from_env()

    def _api_key_configured(self, config: CouncilConfig) -> bool:
        """True only when every configured council judge resolves a provider key."""
        judges = list(config.primary_judges)
        if config.tiebreaker_judge is not None:
            judges.append(config.tiebreaker_judge)
        return all(resolve_judge_api_key(config, judge) is not None for judge in judges)

    def runtime(self, *, mode: PopiMode | None = None) -> PopiCouncilLoopRuntime:
        """Health snapshot surfaced in ``GET /api/v1/admin/popi/status``."""
        config = self._active_config()
        key_ok = self._api_key_configured(config)
        running = self._task is not None and not self._task.done()
        now_mono = monotonic()
        active_backoffs = sum(1 for until in self._backoff.values() if until > now_mono)
        effective_mode = mode if mode is not None else self._observed_mode
        enabled = key_ok and effective_mode is not None and effective_mode != "off"
        return PopiCouncilLoopRuntime(
            running=running,
            enabled=enabled,
            api_key_configured=key_ok,
            interval_seconds=self._interval_seconds,
            max_per_tick=self._max_per_tick,
            concurrency=self._concurrency,
            last_tick_started_at=self._last_started,
            last_tick_finished_at=self._last_finished,
            last_skip_reason=self._last_skip_reason,
            last_tick_counters=dict(self._last_counters),
            last_tick_error=self._last_error,
            backoff_count=active_backoffs,
        )

    async def start(self) -> None:
        if self._task is not None:
            return
        self._task = asyncio.create_task(self._run(), name="popi-council-loop")

    async def aclose(self) -> None:
        self._stop.set()
        task = self._task
        self._task = None
        if task is not None:
            await task

    async def _run(self) -> None:
        while not self._stop.is_set():
            try:
                await self.tick()
            except Exception as exc:  # noqa: BLE001 — keep background loop alive
                self._last_error = f"{type(exc).__name__}: {exc}"[:500]
                self._last_finished = self._now_fn()
                logger.exception("PoPI council loop tick failed")
            try:
                await asyncio.wait_for(
                    self._stop.wait(), timeout=self._interval_seconds
                )
            except TimeoutError:
                continue

    def clear_backoff(self, track: str, submission_id: str, source_sha256: str) -> None:
        """Clear any in-memory failure backoff so a retried evaluation runs promptly."""
        self._backoff.pop((track, submission_id, source_sha256), None)

    def _prune_backoff(self, now_mono: float) -> None:
        expired = [k for k, until in self._backoff.items() if until <= now_mono]
        for k in expired:
            self._backoff.pop(k, None)

    def _finish(self, counters: dict[str, int], *, skip_reason: str | None) -> None:
        self._last_counters = dict(counters)
        self._last_skip_reason = skip_reason
        self._last_finished = self._now_fn()

    async def tick(self) -> dict[str, int]:
        """Run one bounded council discovery and evaluation pass."""
        async with self._tick_lock:
            return await self._tick_unlocked()

    async def _tick_unlocked(self) -> dict[str, int]:
        started_mono = monotonic()
        now = self._now_fn()
        self._last_started = now
        self._last_error = None
        self._prune_backoff(started_mono)

        counters: dict[str, int] = {
            "candidates": 0,
            "evaluated": 0,
            "accepted": 0,
            "rejected": 0,
            "needs_human_review": 0,
            "skipped_existing": 0,
            "skipped_mode_off": 0,
            "skipped_backoff": 0,
            "fetch_errors": 0,
            "errors": 0,
        }

        async with self._session_maker() as session:
            settings, _ = await popi_lane.load_settings(session)
        self._observed_mode = settings.mode

        if settings.mode == "off":
            logger.debug("PoPI council loop skipped: popi_settings.mode == 'off'")
            self._finish(counters, skip_reason="mode_off")
            return counters

        config = self._active_config()
        if not self._api_key_configured(config):
            logger.info(
                "PoPI council loop skipped (mode=%s): "
                "no council API key configured for api_base=%s",
                settings.mode,
                config.api_base,
            )
            self._finish(counters, skip_reason="api_key_unconfigured")
            return counters

        # Build evaluator up front so invalid judge config fails clearly.
        evaluator = PopiCouncilEvaluator(config, client=self._client)

        # Short read session: discover candidates and load the live catalog.
        async with self._session_maker() as session:
            candidates = await self._select_candidates(
                session,
                settings=settings,
                now=now,
                limit=self._max_per_tick * 4,
            )
            capabilities = await load_live_capabilities(session)

        counters["candidates"] = len(candidates)
        if not candidates:
            self._finish(counters, skip_reason=None)
            return counters

        now_mono = monotonic()
        selected: list[_GateCandidate] = []
        for cand in candidates:
            if self._backoff.get(cand.identity_key, 0.0) > now_mono:
                counters["skipped_backoff"] += 1
                continue
            selected.append(cand)
            if len(selected) >= self._max_per_tick:
                break

        # Evaluate up to ``self._concurrency`` submissions in parallel outside
        # DB transactions while isolating errors and halting promptly if
        # ``popi_settings.mode`` flips to ``"off"``.
        tick_skip_reason: str | None = None
        semaphore = asyncio.Semaphore(self._concurrency)
        mode_off_event = asyncio.Event()

        async def _process_candidate(cand: _GateCandidate) -> None:
            nonlocal tick_skip_reason
            async with semaphore:
                if mode_off_event.is_set():
                    return
                try:
                    artifact = await self._load_artifact(cand)
                except ArtifactFetchError as exc:
                    counters["fetch_errors"] += 1
                    self._backoff[cand.identity_key] = (
                        monotonic() + self._backoff_seconds
                    )
                    logger.warning(
                        "PoPI council loop: artifact unavailable for track=%s "
                        "submission_id=%s: %s",
                        cand.track,
                        cand.submission_id,
                        exc,
                    )
                    return
                except Exception:  # noqa: BLE001 — isolate per submission
                    counters["errors"] += 1
                    self._backoff[cand.identity_key] = (
                        monotonic() + self._backoff_seconds
                    )
                    logger.exception(
                        "PoPI council loop: unexpected load error for track=%s "
                        "submission_id=%s",
                        cand.track,
                        cand.submission_id,
                    )
                    return

                if mode_off_event.is_set():
                    return

                try:
                    result = await evaluator.evaluate(
                        artifact,
                        capabilities,
                        allowed_target_repos=settings.security_target_repos,
                    )
                    outcome = await self._persist_idempotent(
                        cand=cand,
                        artifact=artifact,
                        result=result,
                        actor=config.actor,
                    )
                    if outcome.status == "skipped_mode_off":
                        counters["skipped_mode_off"] += 1
                        tick_skip_reason = "mode_off"
                        mode_off_event.set()
                        logger.info(
                            "PoPI council loop: popi_settings.mode switched to 'off' "
                            "during evaluation of track=%s submission_id=%s; skipping",
                            cand.track,
                            cand.submission_id,
                        )
                        return
                    if outcome.status == "skipped_existing" or outcome.row is None:
                        counters["skipped_existing"] += 1
                        return
                    counters["evaluated"] += 1
                    if outcome.row.council_status == "accepted":
                        counters["accepted"] += 1
                    elif outcome.row.council_status == "rejected":
                        counters["rejected"] += 1
                    elif outcome.row.council_status == "needs_human_review":
                        counters["needs_human_review"] += 1
                except Exception as exc:  # noqa: BLE001 — never block remaining queue
                    counters["errors"] += 1
                    self._backoff[cand.identity_key] = (
                        monotonic() + self._backoff_seconds
                    )
                    logger.exception(
                        "PoPI council loop: evaluation/persist failed for track=%s "
                        "submission_id=%s: %s",
                        cand.track,
                        cand.submission_id,
                        exc,
                    )

        await asyncio.gather(*(_process_candidate(cand) for cand in selected))

        logger.info(
            "PoPI council loop tick (mode=%s): %.2fs %s",
            settings.mode,
            monotonic() - started_mono,
            counters,
        )
        self._finish(counters, skip_reason=tick_skip_reason)
        return counters

    async def _select_candidates(
        self,
        session: AsyncSession,
        *,
        settings: PopiSettingsValues,
        now: datetime,
        limit: int,
    ) -> list[_GateCandidate]:
        """Find unevaluated Stage-1 gate-passing agents & generators plus retries."""
        window_start = now - timedelta(days=settings.gate_window_days)
        retries = await self._select_retry_candidates(session, limit=limit)
        agents = await self._select_agent_candidates(
            session, settings=settings, window_start=window_start, limit=limit
        )
        generators = await self._select_generator_candidates(
            session, settings=settings, window_start=window_start, limit=limit
        )
        fresh = [*agents, *generators]
        fresh.sort(key=lambda c: (c.finalized_at, c.track, c.submission_id))
        fresh_by_key = {c.identity_key: c for c in fresh}

        selected: list[_GateCandidate] = []
        seen: set[tuple[str, str, str]] = set()
        # Operator-requested retries go first (using live Stage-1 score when also
        # inside the rolling window) so stale-window retries are never starved.
        for cand in retries:
            if cand.identity_key in seen:
                continue
            seen.add(cand.identity_key)
            selected.append(fresh_by_key.get(cand.identity_key, cand))
            if len(selected) >= limit:
                return selected
        for cand in fresh:
            if cand.identity_key in seen:
                continue
            seen.add(cand.identity_key)
            selected.append(cand)
            if len(selected) >= limit:
                return selected
        return selected

    async def _select_retry_candidates(
        self,
        session: AsyncSession,
        *,
        limit: int,
    ) -> list[_GateCandidate]:
        """Recover operator-retried evaluations even outside ``gate_window_days``.

        Selects ``(track, submission_id, source_sha256)`` tuples with a
        superseded Stage-1 gate-passing evaluation and no active replacement,
        verifying the backing submission is still eligible for council review.
        """
        agents = await self._select_retry_agent_candidates(session, limit=limit)
        generators = await self._select_retry_generator_candidates(session, limit=limit)
        combined = [*agents, *generators]
        combined.sort(key=lambda c: (c.finalized_at, c.track, c.submission_id))
        return combined[:limit]

    async def _select_retry_agent_candidates(
        self,
        session: AsyncSession,
        *,
        limit: int,
    ) -> list[_GateCandidate]:
        if self._storage is None or limit <= 0:
            return []

        active_ev = aliased(PopiEvaluation)
        has_active = exists().where(
            active_ev.track == "agent",
            active_ev.submission_id == PopiEvaluation.submission_id,
            active_ev.source_sha256 == PopiEvaluation.source_sha256,
            active_ev.superseded_at.is_(None),
        )

        latest_superseded = (
            select(
                PopiEvaluation.submission_id.label("submission_id"),
                PopiEvaluation.source_sha256.label("source_sha256"),
                PopiEvaluation.stage1_score.label("stage1_score"),
                PopiEvaluation.superseded_at.label("superseded_at"),
                func.row_number()
                .over(
                    partition_by=(
                        PopiEvaluation.submission_id,
                        PopiEvaluation.source_sha256,
                    ),
                    order_by=(
                        PopiEvaluation.superseded_at.desc(),
                        PopiEvaluation.evaluation_id.desc(),
                    ),
                )
                .label("rn"),
            )
            .where(
                PopiEvaluation.track == "agent",
                PopiEvaluation.stage1_gate_passed.is_(True),
                PopiEvaluation.superseded_at.is_not(None),
                ~has_active,
            )
            .subquery()
        )

        rows = (
            await session.execute(
                select(
                    Agent.agent_id,
                    Agent.miner_hotkey,
                    Agent.sha256,
                    latest_superseded.c.stage1_score,
                    latest_superseded.c.superseded_at,
                )
                .join(
                    latest_superseded,
                    (latest_superseded.c.submission_id == cast(Agent.agent_id, Text))
                    & (latest_superseded.c.source_sha256 == Agent.sha256),
                )
                .where(
                    latest_superseded.c.rn == 1,
                    Agent.status == AgentStatus.SCORED,
                    Agent.shadow.is_(False),
                )
                .order_by(
                    latest_superseded.c.superseded_at.asc(),
                    Agent.agent_id.asc(),
                )
                .limit(limit)
            )
        ).all()

        if not rows:
            return []

        agent_ids: set[UUID] = {row.agent_id for row in rows}
        coldkeys = await get_miner_coldkeys_for_agents(session, agent_ids=agent_ids)
        return [
            _GateCandidate(
                track="agent",
                submission_id=str(row.agent_id),
                submission_uuid=row.agent_id,
                miner_coldkey=coldkeys.get(row.agent_id) or row.miner_hotkey,
                miner_hotkey=row.miner_hotkey,
                source_sha256=row.sha256,
                stage1_score=float(row.stage1_score or 0.0),
                finalized_at=row.superseded_at,
            )
            for row in rows
        ]

    async def _select_retry_generator_candidates(
        self,
        session: AsyncSession,
        *,
        limit: int,
    ) -> list[_GateCandidate]:
        if limit <= 0:
            return []

        active_ev = aliased(PopiEvaluation)
        has_active = exists().where(
            active_ev.track == "generator",
            active_ev.submission_id == PopiEvaluation.submission_id,
            active_ev.source_sha256 == PopiEvaluation.source_sha256,
            active_ev.superseded_at.is_(None),
        )

        latest_superseded = (
            select(
                PopiEvaluation.submission_id.label("submission_id"),
                PopiEvaluation.source_sha256.label("source_sha256"),
                PopiEvaluation.stage1_score.label("stage1_score"),
                PopiEvaluation.superseded_at.label("superseded_at"),
                func.row_number()
                .over(
                    partition_by=(
                        PopiEvaluation.submission_id,
                        PopiEvaluation.source_sha256,
                    ),
                    order_by=(
                        PopiEvaluation.superseded_at.desc(),
                        PopiEvaluation.evaluation_id.desc(),
                    ),
                )
                .label("rn"),
            )
            .where(
                PopiEvaluation.track == "generator",
                PopiEvaluation.stage1_gate_passed.is_(True),
                PopiEvaluation.superseded_at.is_not(None),
                ~has_active,
            )
            .subquery()
        )

        rows = (
            await session.execute(
                select(
                    GeneratorSubmission.submission_id,
                    GeneratorSubmission.owner_key,
                    GeneratorSubmission.miner_hotkey,
                    GeneratorSubmission.source_sha256,
                    GeneratorSubmission.round_score,
                    latest_superseded.c.stage1_score,
                    latest_superseded.c.superseded_at,
                )
                .join(
                    latest_superseded,
                    (
                        latest_superseded.c.submission_id
                        == cast(GeneratorSubmission.submission_id, Text)
                    )
                    & (
                        latest_superseded.c.source_sha256
                        == GeneratorSubmission.source_sha256
                    ),
                )
                .where(
                    latest_superseded.c.rn == 1,
                    GeneratorSubmission.status == "active",
                    GeneratorSubmission.public_default.is_(False),
                    GeneratorSubmission.copy_held_at.is_(None),
                )
                .order_by(
                    latest_superseded.c.superseded_at.asc(),
                    GeneratorSubmission.submission_id.asc(),
                )
                .limit(limit)
            )
        ).all()

        return [
            _GateCandidate(
                track="generator",
                submission_id=str(row.submission_id),
                submission_uuid=row.submission_id,
                miner_coldkey=_strip_owner_prefix(row.owner_key) or row.miner_hotkey,
                miner_hotkey=row.miner_hotkey,
                source_sha256=row.source_sha256,
                stage1_score=float(
                    row.round_score
                    if row.round_score is not None
                    else (row.stage1_score or 0.0)
                ),
                finalized_at=row.superseded_at,
            )
            for row in rows
        ]

    async def _select_agent_candidates(
        self,
        session: AsyncSession,
        *,
        settings: PopiSettingsValues,
        window_start: datetime,
        limit: int,
    ) -> list[_GateCandidate]:
        if self._storage is None:
            return []

        active_version = await active_bench_version(session)
        required_quorum = popi_lane.effective_agent_stage1_quorum(settings)
        median_composite = (
            func.percentile_disc(0.5)
            .within_group(Score.composite)
            .label("median_composite")
        )
        finalized_at = func.max(Score.created_at).label("finalized_at")

        score_agg = (
            select(
                Score.agent_id.label("agent_id"),
                median_composite,
                finalized_at,
            )
            .where(
                Score.bench_version == active_version,
                Score.n >= MIN_ELIGIBLE_CASES,
                Score.composite > 0.0,
            )
            .group_by(Score.agent_id)
            .having(
                func.count(Score.validator_hotkey) >= required_quorum,
                func.max(Score.created_at) >= window_start,
                func.percentile_disc(0.5).within_group(Score.composite)
                >= settings.agent_gate_quality_floor,
            )
            .subquery()
        )

        already_evaluated = exists().where(
            PopiEvaluation.track == "agent",
            PopiEvaluation.submission_id == cast(Agent.agent_id, Text),
            PopiEvaluation.source_sha256 == Agent.sha256,
            PopiEvaluation.superseded_at.is_(None),
        )

        rows = (
            await session.execute(
                select(
                    Agent.agent_id,
                    Agent.miner_hotkey,
                    Agent.sha256,
                    score_agg.c.median_composite,
                    score_agg.c.finalized_at,
                )
                .join(score_agg, score_agg.c.agent_id == Agent.agent_id)
                .where(
                    Agent.status == AgentStatus.SCORED,
                    Agent.shadow.is_(False),
                    ~already_evaluated,
                )
                .order_by(score_agg.c.finalized_at.asc(), Agent.agent_id.asc())
                .limit(limit)
            )
        ).all()

        if not rows:
            return []

        agent_ids: set[UUID] = {row.agent_id for row in rows}
        coldkeys = await get_miner_coldkeys_for_agents(session, agent_ids=agent_ids)
        return [
            _GateCandidate(
                track="agent",
                submission_id=str(row.agent_id),
                submission_uuid=row.agent_id,
                miner_coldkey=coldkeys.get(row.agent_id) or row.miner_hotkey,
                miner_hotkey=row.miner_hotkey,
                source_sha256=row.sha256,
                stage1_score=float(row.median_composite),
                finalized_at=row.finalized_at,
            )
            for row in rows
        ]

    async def _select_generator_candidates(
        self,
        session: AsyncSession,
        *,
        settings: PopiSettingsValues,
        window_start: datetime,
        limit: int,
    ) -> list[_GateCandidate]:
        already_evaluated = exists().where(
            PopiEvaluation.track == "generator",
            PopiEvaluation.submission_id
            == cast(GeneratorSubmission.submission_id, Text),
            PopiEvaluation.source_sha256 == GeneratorSubmission.source_sha256,
            PopiEvaluation.superseded_at.is_(None),
        )

        rows = (
            await session.scalars(
                select(GeneratorSubmission)
                .options(defer(GeneratorSubmission.source_bytes))
                .where(
                    GeneratorSubmission.status == "active",
                    GeneratorSubmission.public_default.is_(False),
                    GeneratorSubmission.copy_held_at.is_(None),
                    GeneratorSubmission.round_score.is_not(None),
                    GeneratorSubmission.round_score
                    >= settings.generator_gate_discrimination_floor,
                    GeneratorSubmission.updated_at >= window_start,
                    ~already_evaluated,
                )
                .order_by(
                    GeneratorSubmission.updated_at.asc(),
                    GeneratorSubmission.submission_id.asc(),
                )
                .limit(limit)
            )
        ).all()

        return [
            _GateCandidate(
                track="generator",
                submission_id=str(sub.submission_id),
                submission_uuid=sub.submission_id,
                miner_coldkey=_strip_owner_prefix(sub.owner_key) or sub.miner_hotkey,
                miner_hotkey=sub.miner_hotkey,
                source_sha256=sub.source_sha256,
                stage1_score=float(sub.round_score or 0.0),
                finalized_at=sub.updated_at,
            )
            for sub in rows
        ]

    async def _load_artifact(self, cand: _GateCandidate) -> SubmissionArtifact:
        if cand.track == "agent":
            if self._storage is None:
                raise ArtifactFetchError("object storage is not configured")
            try:
                tar_bytes = await self._storage.get_object(
                    key=f"{cand.submission_uuid}/agent.tar.gz",
                    max_bytes=MAX_TARBALL_BYTES,
                )
            except ObjectDownloadFailedError as exc:
                raise ArtifactFetchError(
                    f"storage download failed for agent {cand.submission_id}"
                ) from exc

            def _extract_agent() -> tuple[dict[str, str], dict[str, str]]:
                raw_files = _extract_tarball_texts(
                    tar_bytes,
                    expected_sha256=cand.source_sha256,
                    max_files=AGENT_SNAPSHOT_MAX_FILES,
                    max_total_bytes=AGENT_SNAPSHOT_MAX_BYTES,
                )
                kit_head: dict[str, str] | None
                try:
                    kit_head = self._starter_kit_loader()
                except Exception as exc:  # noqa: BLE001 — fallback to full bundle
                    logger.warning(
                        "PoPI council loop: starter-kit baseline unavailable (%s); "
                        "falling back to full source bundle",
                        exc,
                    )
                    kit_head = None
                return _prepare_agent_files(raw_files, kit_head=kit_head)

            submission_files, base_files = await asyncio.to_thread(_extract_agent)
            return SubmissionArtifact(
                track="agent",
                submission_id=cand.submission_id,
                miner_coldkey=cand.miner_coldkey,
                miner_hotkey=cand.miner_hotkey,
                source_sha256=cand.source_sha256,
                stage1_gate_passed=True,
                stage1_score=cand.stage1_score,
                submission_files=submission_files,
                base_files=base_files,
            )

        if cand.track == "generator":
            async with self._session_maker() as session:
                source_bytes = await session.scalar(
                    select(GeneratorSubmission.source_bytes).where(
                        GeneratorSubmission.submission_id == cand.submission_uuid,
                        GeneratorSubmission.source_sha256 == cand.source_sha256,
                    )
                )
                default_row = (
                    await session.execute(
                        select(
                            GeneratorSubmission.source_bytes,
                            GeneratorSubmission.source_sha256,
                        )
                        .where(
                            GeneratorSubmission.public_default.is_(True),
                            GeneratorSubmission.status == "active",
                        )
                        .limit(1)
                    )
                ).first()
            if source_bytes is None:
                raise ArtifactFetchError(
                    f"generator submission {cand.submission_id} source not found"
                )
            raw_bytes = bytes(source_bytes)
            default_bytes = bytes(default_row.source_bytes) if default_row else None
            default_sha = str(default_row.source_sha256) if default_row else None

            def _extract_generator() -> tuple[dict[str, str], dict[str, str]]:
                sub_texts = _extract_tarball_texts(
                    raw_bytes,
                    expected_sha256=cand.source_sha256,
                    max_files=GENERATOR_SNAPSHOT_MAX_FILES,
                    max_total_bytes=GENERATOR_SNAPSHOT_MAX_BYTES,
                )
                base_texts: dict[str, str] = {}
                if default_bytes is not None and default_sha is not None:
                    try:
                        raw_base = _extract_tarball_texts(
                            default_bytes,
                            expected_sha256=default_sha,
                            max_files=GENERATOR_SNAPSHOT_MAX_FILES,
                            max_total_bytes=GENERATOR_SNAPSHOT_MAX_BYTES,
                        )
                        base_texts = {
                            p: raw_base[p] for p in sub_texts if p in raw_base
                        }
                    except ArtifactFetchError as exc:
                        logger.warning(
                            "PoPI council loop: public default generator baseline "
                            "unavailable (%s); falling back to full source bundle",
                            exc,
                        )
                return sub_texts, base_texts

            submission_files, base_files = await asyncio.to_thread(_extract_generator)
            return SubmissionArtifact(
                track="generator",
                submission_id=cand.submission_id,
                miner_coldkey=cand.miner_coldkey,
                miner_hotkey=cand.miner_hotkey,
                source_sha256=cand.source_sha256,
                stage1_gate_passed=True,
                stage1_score=cand.stage1_score,
                submission_files=submission_files,
                base_files=base_files,
            )

        raise ArtifactFetchError(f"unsupported council loop track {cand.track!r}")

    async def _persist_idempotent(
        self,
        *,
        cand: _GateCandidate,
        artifact: SubmissionArtifact,
        result: Any,
        actor: str,
    ) -> _PersistOutcome:
        """Persist evaluation once per ``(track, submission_id, source_sha256)``."""
        k1, k2 = _advisory_lock_keys(cand.track, cand.submission_id, cand.source_sha256)
        async with self._session_maker() as session, session.begin():
            await session.execute(
                text("SELECT pg_advisory_xact_lock(:k1, :k2)"),
                {"k1": k1, "k2": k2},
            )
            live_settings, _ = await popi_lane.load_settings(session)
            self._observed_mode = live_settings.mode
            if live_settings.mode == "off":
                return _PersistOutcome(status="skipped_mode_off")

            existing = await session.scalar(
                select(PopiEvaluation.evaluation_id)
                .where(
                    PopiEvaluation.track == cand.track,
                    PopiEvaluation.submission_id == cand.submission_id,
                    PopiEvaluation.source_sha256 == cand.source_sha256,
                    PopiEvaluation.superseded_at.is_(None),
                )
                .limit(1)
            )
            if existing is not None:
                return _PersistOutcome(status="skipped_existing")

            req = result.to_record_request(artifact, actor=actor)
            row = await popi_lane.record_evaluation(session, req, now=self._now_fn())
            return _PersistOutcome(status="persisted", row=row)
