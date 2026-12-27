"""Recompute stored anti-copy fingerprints with the reference-aware algorithm.

The default is a read-only count: it asks the database how many rows are stale
and downloads nothing. ``--apply`` recomputes them. It changes fingerprint
metadata only; agent status, scores, duplicate attribution, and artifacts are
never mutated.

Rollout contract: deploy the matching platform version first, review the counts,
then ``--apply``, then ``--apply`` again as the catch-up pass. Until a row is
recomputed, the copy gate converts its sketches to the deployed corpus when it
compares them (``to_current_corpus``), so near-duplicate checks keep working. The
normalized source hash cannot be converted and needs the recomputed row. So rows
are recomputed in the order the gates need them:

1. ``active``: agents in flight or held, agents scored on the newest bench
   version, and every king (their released source is an alibi for later miners);
2. ``history``: every other scored or rejected-by-an-operator agent, newest first;
3. ``unread``: rows no copy gate reads, and other rows with no stored
   fingerprint (nearly all exceed the size caps and stay without one).

The run is safe beside the live API: the CPU work happens in a few processes at
the lowest priority, no transaction stays open while an artifact is processed,
and each row is saved on its own, so a stopped run resumes where it ended.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import logging
import os
import signal
import sys
import time
from collections import Counter, OrderedDict
from collections.abc import Callable, Coroutine, Iterator
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, field
from multiprocessing import get_context
from typing import TYPE_CHECKING, Any
from uuid import UUID

from sqlalchemy import ColumnElement, and_, case, func, or_, select, update

from ditto.api_models.agent_status import AgentStatus
from ditto.api_server import fingerprint
from ditto.api_server.endpoints.upload import DEFAULT_MAX_TARBALL_SIZE_BYTES
from ditto.api_server.fingerprint import (
    _FP_VERSION,
    _LINE_VERSION,
    partial_sketch,
    reference_corpus_provenance,
)
from ditto.api_server.storage import (
    create_storage_client,
    parse_storage_config_from_env,
)
from ditto.db import create_db_engine, create_session_maker
from ditto.db.models import Agent, AgentKingship, Score

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

logger = logging.getLogger(__name__)

_DEFAULT_WORKERS = 2
_HEARTBEAT_SECONDS = 15.0
_TIERS = ("active", "history", "unread")
# A few unreadable archives are reported and left for the next pass. More than
# this points at the object store, and fails the run.
_MAX_DOWNLOAD_FAILURES = 5
_CACHE_BUDGET_BYTES = 8 * 1024 * 1024
_CACHED_FILE_FUNCTIONS = (
    "_normalized_source",
    "_normalized_source_shingles",
    "_file_shingles",
    "_line_shingles",
    "_prompt_shingles",
)

Fingerprints = tuple[dict | None, str | None, dict | None]


@dataclass(frozen=True)
class StaleRow:
    """One agent whose stored fingerprints predate the deployed corpus."""

    agent_id: UUID
    tier: int
    missing: bool = False
    """Whether nothing comparable is stored at all."""


@dataclass
class Progress:
    """Aggregate counts, the only thing this script ever prints."""

    total: int
    updated: int = 0
    unfingerprintable: int = 0
    download_failed: int = 0
    done_by_tier: Counter[int] = field(default_factory=Counter)
    started: float = field(default_factory=time.monotonic)

    def line(self, label: str, stale_by_tier: Counter[int]) -> str:
        done = sum(self.done_by_tier.values())
        elapsed = time.monotonic() - self.started
        left = (self.total - done) * elapsed / done / 60 if done else 0.0
        tiers = " ".join(
            f"{name}={self.done_by_tier[i]}/{stale_by_tier[i]}"
            for i, name in enumerate(_TIERS)
        )
        return (
            f"fingerprint backfill {label} done={done}/{self.total} "
            f"updated={self.updated} unfingerprintable={self.unfingerprintable} "
            f"download_failed={self.download_failed} {tiers} "
            f"elapsed_min={elapsed / 60:.1f} eta_min={left:.0f}"
        )


def _cached_by_content(compute: Callable[[bytes], Any]) -> Callable[[bytes], Any]:
    """Memoize one pure per-file function, bounded by the bytes it has seen.

    The three channels each canonicalize every file again, and most agents share
    most files with the owner's previous version.
    """
    cache: OrderedDict[bytes, tuple[int, Any]] = OrderedDict()
    held = 0

    def cached(raw: bytes) -> Any:
        nonlocal held
        if len(raw) > _CACHE_BUDGET_BYTES // 4:
            return compute(raw)
        key = hashlib.sha256(raw).digest()
        if key in cache:
            cache.move_to_end(key)
            return cache[key][1]
        value = compute(raw)
        cache[key] = (len(raw), value)
        held += len(raw)
        while held > _CACHE_BUDGET_BYTES:
            held -= cache.popitem(last=False)[1][0]
        return value

    return cached


def _init_worker() -> None:
    """Yield the CPU to the API, and reuse per-file work, in this process only."""
    os.nice(19)
    # The parent decides when to stop; it lets the current artifact finish.
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    for name in _CACHED_FILE_FUNCTIONS:
        setattr(fingerprint, name, _cached_by_content(getattr(fingerprint, name)))


def _compute(tar_bytes: bytes) -> Fingerprints:
    content = fingerprint.compute_content_fingerprint(tar_bytes)
    if content is None:
        return None, None, None
    return (
        content,
        fingerprint.compute_normalized_source_hash(tar_bytes),
        fingerprint.compute_prompt_fingerprint(tar_bytes),
    )


async def list_stale(session: AsyncSession) -> tuple[int, list[StaleRow]]:
    """Total agent count, and every stale row in the order to recompute it."""
    corpus = reference_corpus_provenance()["corpus_id"]
    content = Agent.content_fingerprint
    newest_bench = select(func.max(Score.bench_version)).scalar_subquery()
    scored_on_newest = select(Score.agent_id).where(Score.bench_version == newest_bench)
    tier = case(
        (
            or_(
                Agent.agent_id.in_(scored_on_newest),
                Agent.agent_id.in_(select(AgentKingship.agent_id)),
            ),
            0,
        ),
        # A JSON null and an SQL NULL both read as no stored version.
        (content["v"].as_string().is_(None), 2),
        (Agent.status.in_([AgentStatus.SCORED, AgentStatus.BANNED]), 1),
        (Agent.status.in_([AgentStatus.REJECTED, AgentStatus.SCREENING_FAILED]), 2),
        else_=0,
    )

    def is_current(sketch: Any) -> ColumnElement[bool]:
        return and_(
            sketch["v"].as_string() == str(_FP_VERSION),
            sketch["corpus"].as_string() == corpus,
            sketch["lines"]["v"].as_string() == _LINE_VERSION,
            sketch["lines"]["corpus"].as_string() == corpus,
        )

    current = or_(
        func.coalesce(is_current(content), False),
        func.coalesce(is_current(content["partial"]), False),
    )
    total = await session.scalar(select(func.count()).select_from(Agent)) or 0
    rows = await session.execute(
        select(
            Agent.agent_id,
            tier.label("tier"),
            content["v"].as_string().is_(None).label("missing"),
        )
        .where(~current)
        .order_by(tier, Agent.created_at.desc(), Agent.agent_id)
    )
    return total, [
        StaleRow(agent_id=r.agent_id, tier=r.tier, missing=r.missing) for r in rows
    ]


async def _recompute(
    rows: Iterator[StaleRow],
    *,
    session_maker: async_sessionmaker[AsyncSession],
    storage: Any,
    pool: ProcessPoolExecutor,
    progress: Progress,
    partial: bool = False,
) -> None:
    """Take rows from the shared iterator until it is empty."""
    loop = asyncio.get_running_loop()
    for row in rows:
        try:
            tar_bytes = await storage.get_object(
                key=f"{row.agent_id}/agent.tar.gz",
                max_bytes=DEFAULT_MAX_TARBALL_SIZE_BYTES,
            )
        except Exception as error:
            # The client wraps S3 errors, but a connection that drops while the
            # body streams escapes it raw. One bad download must not end the pass.
            logger.warning("artifact download failed (%s)", type(error).__name__)
            progress.download_failed += 1
            progress.done_by_tier[row.tier] += 1
            continue
        content, normalized, prompt = await loop.run_in_executor(
            pool, _compute, tar_bytes
        )
        if content is None or (partial_sketch(content) is not None and not partial):
            progress.unfingerprintable += 1
        else:
            async with session_maker() as session, session.begin():
                await session.execute(
                    update(Agent)
                    .where(Agent.agent_id == row.agent_id)
                    .values(
                        content_fingerprint=content,
                        normalized_source_hash=normalized,
                        prompt_fingerprint=prompt,
                    )
                )
            progress.updated += 1
        progress.done_by_tier[row.tier] += 1


async def _heartbeat(progress: Progress, stale_by_tier: Counter[int]) -> None:
    """Report progress, and end the run when nobody is listening any more.

    ``print`` on purpose: ``logging`` swallows the broken pipe a dropped SSH
    session leaves behind, which would let a cancelled run continue unseen.
    """
    while True:
        await asyncio.sleep(_HEARTBEAT_SECONDS)
        print(progress.line("progress", stale_by_tier), flush=True)


async def _run(
    *, apply: bool, limit: int | None, workers: int, partial: bool = False
) -> int:
    engine = create_db_engine()
    session_maker = create_session_maker(engine)
    try:
        async with session_maker() as session:
            total, stale = await list_stale(session)
        stale_by_tier = Counter(row.tier for row in stale)
        counts = " ".join(f"{n}={stale_by_tier[i]}" for i, n in enumerate(_TIERS))
        print(
            f"fingerprint backfill counts agents={total} "
            f"current={total - len(stale)} stale={len(stale)} {counts}",
            flush=True,
        )
        if not apply:
            print("fingerprint backfill complete apply=False", flush=True)
            return 0

        progress = Progress(total=len(stale[:limit]))
        rows = iter(stale[:limit])
        with ProcessPoolExecutor(
            workers, mp_context=get_context("spawn"), initializer=_init_worker
        ) as pool:
            async with create_storage_client(parse_storage_config_from_env()) as store:
                heartbeat = asyncio.create_task(_heartbeat(progress, stale_by_tier))
                # One more than the pool, so a download never leaves it idle.
                jobs = [
                    asyncio.create_task(
                        _recompute(
                            rows,
                            session_maker=session_maker,
                            storage=store,
                            pool=pool,
                            progress=progress,
                            partial=partial,
                        )
                    )
                    for _ in range(workers + 1)
                ]
                work: asyncio.Future[Any] = asyncio.gather(*jobs)
                try:
                    # Whichever ends first: the work, or a heartbeat that failed.
                    waiting: set[asyncio.Future[Any]] = {work, heartbeat}
                    await asyncio.wait(waiting, return_when=asyncio.FIRST_COMPLETED)
                    if heartbeat.done():
                        heartbeat.result()
                    await work
                finally:
                    for task in (heartbeat, *jobs):
                        task.cancel()
                    await asyncio.gather(heartbeat, *jobs, return_exceptions=True)
        print(progress.line("complete apply=True", stale_by_tier), flush=True)
        if progress.download_failed:
            # A GitHub annotation, so a green run still shows it.
            print(
                f"::warning::fingerprint backfill could not download "
                f"{progress.download_failed} artifact(s); they stay stale",
                flush=True,
            )
        return 1 if progress.download_failed > _MAX_DOWNLOAD_FAILURES else 0
    finally:
        await engine.dispose()


async def run_until_signalled(run: Coroutine[Any, Any, int]) -> int:
    """Turn SIGTERM and SIGHUP into an orderly stop that reaps the workers."""
    task = asyncio.create_task(run)
    loop = asyncio.get_running_loop()
    for signum in (signal.SIGTERM, signal.SIGHUP):
        loop.add_signal_handler(signum, task.cancel)
    try:
        return await task
    except asyncio.CancelledError:
        logger.warning("stopped on request")
        return 130


def main() -> int:
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(message)s")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--apply", action="store_true", help="persist recomputed fingerprint metadata"
    )
    parser.add_argument(
        "--partial",
        action="store_true",
        help="with --apply, also save partial fingerprints",
    )
    parser.add_argument("--limit", type=int, help="maximum stale artifacts to process")
    parser.add_argument(
        "--workers",
        type=int,
        default=_DEFAULT_WORKERS,
        help=f"low-priority CPU processes (default: {_DEFAULT_WORKERS})",
    )
    args = parser.parse_args()
    if args.limit is not None and args.limit <= 0:
        parser.error("--limit must be positive")
    if args.workers <= 0:
        parser.error("--workers must be positive")
    return asyncio.run(
        run_until_signalled(
            _run(
                apply=args.apply,
                limit=args.limit,
                workers=args.workers,
                partial=args.partial,
            )
        )
    )


if __name__ == "__main__":
    sys.exit(main())
