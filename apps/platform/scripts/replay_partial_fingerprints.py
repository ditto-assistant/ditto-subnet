"""Replay the copy gate with partial fingerprints, saving nothing.

Answers one question before ``PARTIAL_HOLDS_ENABLED`` is turned on: how many past
agents would it hold, and what did operators decide about them? The sketches are
computed in memory. Every database session is read only, so Postgres itself
refuses a write.

The log shows counts. Workflow logs are public and a list of suspected copies is
not, so the agent ids go into one line encrypted to ``--report-key``.

The replay compares with every earlier scored version, not one per owner, so its
count is an upper bound. The whole process runs at the lowest priority and stops
when the API stops answering well.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import json
import os
import sys
import time
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime
from multiprocessing import get_context
from typing import TYPE_CHECKING, Any
from uuid import UUID

import httpx
from backfill_reference_fingerprints import (
    _DEFAULT_WORKERS,
    _compute,
    _init_worker,
    list_stale,
    run_until_signalled,
)
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from sqlalchemy import select

from ditto.api_models.agent_status import AgentStatus
from ditto.api_server.endpoints.upload import DEFAULT_MAX_TARBALL_SIZE_BYTES
from ditto.api_server.fingerprint import partial_sketch
from ditto.api_server.scoring_gate import (
    PublicSourceRelease,
    evaluate_duplicate_signals,
)
from ditto.api_server.storage import (
    create_storage_client,
    parse_storage_config_from_env,
)
from ditto.db import create_db_engine, create_session_maker
from ditto.db.models import AthReview, OwnerAttestation, Score
from ditto.db.queries.artifact_release import list_public_source_releases
from ditto.db.queries.benchmark_rollout import SCORING_QUORUM
from ditto.db.queries.scores import list_anti_copy_history

if TYPE_CHECKING:
    from collections.abc import Iterator

    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

    from ditto.db.queries.scores import LedgerRow

_HEALTH_URL = "https://dittobench.ai/health"
_HEALTH_INTERVAL_SECONDS = 20.0
_HEALTH_SLOW_SECONDS = 2.0
_HEALTH_STRIKES = 3
_REPLAYED = (
    AgentStatus.SCORED,
    AgentStatus.LIVE,
    AgentStatus.ATH_PENDING_REVIEW,
    AgentStatus.BANNED,
)


def load_report_key(encoded: str) -> rsa.RSAPublicKey:
    key = serialization.load_der_public_key(base64.b64decode(encoded, validate=True))
    if not isinstance(key, rsa.RSAPublicKey) or key.key_size < 3072:
        raise ValueError("the report key must be an RSA public key of 3072 bits")
    return key


def seal(key: rsa.RSAPublicKey, report: list[dict[str, Any]]) -> str:
    """Encrypt the report so that only the holder of the private key reads it."""
    secret, nonce = AESGCM.generate_key(bit_length=256), os.urandom(12)
    wrapped = key.encrypt(
        secret,
        padding.OAEP(padding.MGF1(hashes.SHA256()), hashes.SHA256(), None),
    )
    body = AESGCM(secret).encrypt(nonce, json.dumps(report).encode(), None)
    return base64.b64encode(wrapped + nonce + body).decode()


async def watch_health() -> None:
    """Return after several bad answers in a row; the caller then stops."""
    strikes = 0
    async with httpx.AsyncClient(timeout=10) as client:
        while strikes < _HEALTH_STRIKES:
            started = time.monotonic()
            try:
                ok = (await client.get(_HEALTH_URL)).status_code == 200
            except httpx.HTTPError:
                ok = False
            slow = time.monotonic() - started > _HEALTH_SLOW_SECONDS
            strikes = strikes + 1 if slow or not ok else 0
            await asyncio.sleep(_HEALTH_INTERVAL_SECONDS)


async def compute_partial(
    agent_ids: Iterator[UUID], pool: ProcessPoolExecutor, workers: int
) -> dict[UUID, dict]:
    """Partial fingerprints of the given agents, kept in memory only."""
    loop = asyncio.get_running_loop()
    found: dict[UUID, dict] = {}
    failed = done = 0
    async with create_storage_client(parse_storage_config_from_env()) as storage:

        async def work() -> None:
            nonlocal failed, done
            for agent_id in agent_ids:
                try:
                    tar_bytes = await storage.get_object(
                        key=f"{agent_id}/agent.tar.gz",
                        max_bytes=DEFAULT_MAX_TARBALL_SIZE_BYTES,
                    )
                except Exception:
                    failed += 1
                    continue
                content, _, _ = await loop.run_in_executor(pool, _compute, tar_bytes)
                if partial_sketch(content) is not None:
                    assert content is not None
                    found[agent_id] = content
                done += 1
                if done % 25 == 0:
                    print(f"partial replay computed={done}", flush=True)

        await asyncio.gather(*(work() for _ in range(workers)))
    print(
        f"partial replay sketches computed={done} partial={len(found)} "
        f"download_failed={failed}",
        flush=True,
    )
    return found


async def replay(
    session: AsyncSession, partial: dict[UUID, dict]
) -> tuple[int, list[dict[str, Any]]]:
    """Every past agent that only the partial comparison would hold."""
    linked: dict[str, set[str]] = defaultdict(set)
    for lo, hi in await session.execute(
        select(OwnerAttestation.hotkey_lo, OwnerAttestation.hotkey_hi).where(
            OwnerAttestation.revoked_at.is_(None)
        )
    ):
        linked[lo].add(hi)
        linked[hi].add(lo)
    reviews: dict[UUID, str] = {}
    for agent_id, status, resolution in await session.execute(
        select(AthReview.agent_id, AthReview.status, AthReview.resolution)
    ):
        reviews[agent_id] = resolution or status
    now = datetime.now(UTC)

    def with_partial(rows: list[LedgerRow]) -> list[LedgerRow]:
        return [
            replace(row, content_fingerprint=partial[row.agent_id])
            if row.agent_id in partial
            else row
            for row in rows
        ]

    kings = with_partial(
        await list_anti_copy_history(
            session, bench_version=0, before=now, statuses=_REPLAYED, kings_only=True
        )
    )
    compared, held = 0, []
    versions = await session.scalars(
        select(Score.bench_version)
        .where(Score.agent_id.in_(list(partial)))
        .distinct()
        .order_by(Score.bench_version)
    )
    for version in versions.all():
        rows = with_partial(
            await list_anti_copy_history(
                session, bench_version=version, before=now, statuses=_REPLAYED
            )
        )
        releases = [
            PublicSourceRelease(agent_id=agent_id, available_at=at)
            for agent_id, at in (
                await list_public_source_releases(
                    session,
                    agent_ids={row.agent_id for row in (*rows, *kings)},
                    quorum=SCORING_QUORUM,
                )
            ).items()
        ]
        pool = [row for row in rows if row.status == AgentStatus.SCORED]
        # The gate's own order: upload time, then agent id for equal times.
        first_partial = min(
            (
                (row.first_seen, row.agent_id.int)
                for row in pool
                if row.agent_id in partial
            ),
            default=(now, 0),
        )
        for row in rows:
            uploaded = (row.first_seen, row.agent_id.int)
            if row.agent_id not in partial and uploaded < first_partial:
                continue  # no partial side in any pair
            compared += 1
            decision = await asyncio.to_thread(
                evaluate_duplicate_signals,
                agent_id=row.agent_id,
                miner_hotkey=row.miner_hotkey,
                miner_coldkey=row.miner_coldkey,
                linked_owner_hotkeys=frozenset(linked[row.miner_hotkey]),
                submitted_at=row.first_seen,
                sha256=row.sha256,
                composite=row.composite,
                size_bytes=row.size_bytes,
                normalized_source_hash=row.normalized_source_hash,
                content_fingerprint=row.content_fingerprint,
                eligible=pool,
                eligible_history=pool,
                public_source_releases=releases,
                public_release_candidates=kings,
                partial_holds=True,
            )
            if decision.held and (decision.reason or "").endswith(
                "; partial fingerprint"
            ):
                held.append(
                    {
                        "agent": str(row.agent_id),
                        "bench": version,
                        "status": row.status.value,
                        "review": reviews.get(row.agent_id, "none"),
                        "partial_side": row.agent_id in partial,
                        "reason": decision.reason,
                    }
                )
    return compared, held


async def _run(*, workers: int, report_key: str) -> int:
    key = load_report_key(report_key)
    engine = create_db_engine().execution_options(postgresql_readonly=True)
    session_maker: async_sessionmaker[AsyncSession] = create_session_maker(engine)

    async def work() -> None:
        async with session_maker() as session:
            _, stale = await list_stale(session)
        missing = [row.agent_id for row in stale if row.missing]
        print(f"partial replay agents_without_fingerprint={len(missing)}", flush=True)
        with ProcessPoolExecutor(
            workers, mp_context=get_context("spawn"), initializer=_init_worker
        ) as pool:
            partial = await compute_partial(iter(missing), pool, workers)
        async with session_maker() as session:
            compared, held = await replay(session, partial)
        by_review = Counter(row["review"] for row in held)
        print(
            f"partial replay complete compared={compared} held={len(held)} "
            f"agents={len({row['agent'] for row in held})} "
            + " ".join(f"review_{k}={v}" for k, v in sorted(by_review.items())),
            flush=True,
        )
        print(f"partial replay report {seal(key, held)}", flush=True)

    try:
        job, health = asyncio.create_task(work()), asyncio.create_task(watch_health())
        await asyncio.wait({job, health}, return_when=asyncio.FIRST_COMPLETED)
        try:
            if not job.done():
                print("partial replay stopped: the API is not healthy", flush=True)
                return 1
            await job
            return 0
        finally:
            job.cancel()
            health.cancel()
            await asyncio.gather(job, health, return_exceptions=True)
    finally:
        await engine.dispose()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workers", type=int, default=_DEFAULT_WORKERS)
    parser.add_argument(
        "--report-key", required=True, help="base64 DER RSA public key for the report"
    )
    args = parser.parse_args()
    if args.workers <= 0:
        parser.error("--workers must be positive")
    os.nice(19)
    return asyncio.run(
        run_until_signalled(_run(workers=args.workers, report_key=args.report_key))
    )


if __name__ == "__main__":
    sys.exit(main())
