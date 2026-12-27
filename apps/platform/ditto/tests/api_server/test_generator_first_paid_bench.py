"""Timing of one generator source release sync tick on a realistically sized
ledger history (``slow``: excluded by default; run with ``-m slow -s -n0``,
``GENERATOR_PAYMENT_BENCH_DAYS`` to change the history length).

90 days of history by default: a ledger epoch pin every 72 minutes (1,800 pins), a
generator round every four pins (450 rounds of five columns, each carrying a
~60 KB case-verdict ``score``), 40 owners with 160 submissions. It prints the
first tick after a restart, a steady tick with nothing new, and a tick after
one new pin.
"""

from __future__ import annotations

import hashlib
import os
import time
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

import ditto.api_server.generator_source_releases as releases_mod
from ditto.api_server.generator_source_releases import sync_generator_source_releases
from ditto.db.models import GeneratorRound, GeneratorSubmission, LedgerEpochSnapshot
from ditto.tests.api_server.test_generator_source_releases import _settings_revision

pytestmark = pytest.mark.slow

_DAYS = int(os.environ.get("GENERATOR_PAYMENT_BENCH_DAYS", "90"))
_PIN_EVERY = timedelta(minutes=72)
_OWNERS = 40
_SUBS_PER_OWNER = 4
_CASES_PER_COLUMN = 200


def _pin_row(epoch: int, at: datetime) -> dict[str, object]:
    return {
        "snapshot_id": uuid4(),
        "netuid": 118,
        "epoch_index": epoch,
        "last_epoch_block": epoch * 361,
        "pinned_block": epoch * 361 + 2,
        "pinned_block_hash": "0x" + "ab" * 32,
        "pinned_at": at,
        "bench_version": 19,
        # Real pins freeze the whole ledger: a few hundred entries.
        "entries": [{"agent_id": str(uuid4()), "score": 0.5} for _ in range(200)],
        "context": {
            "served": {
                "track_shares_bps": {"memory": 7000, "generator": 3000},
                "burn_share": 0.0,
            }
        },
        "ledger_digest": "cd" * 32,
    }


async def _history(maker: async_sessionmaker[AsyncSession], end: datetime) -> datetime:
    start = end - timedelta(days=_DAYS)
    await _settings_revision(maker, mode="enforce", at=start - timedelta(days=1))
    subs: list[dict[str, object]] = []
    for owner in range(_OWNERS):
        for version in range(_SUBS_PER_OWNER):
            salt = f"bench-{owner}-{version}"
            subs.append(
                {
                    "submission_id": uuid4(),
                    "miner_hotkey": f"5Bench{owner:04d}{version:02d}",
                    "owner_key": f"coldkey:bench-{owner}",
                    "source_sha256": hashlib.sha256(salt.encode()).hexdigest(),
                    "tree_sha256": hashlib.sha256(b"t" + salt.encode()).hexdigest(),
                    "source_bytes": b"x",
                    "size_bytes": 1,
                    "module": "example.com/gen",
                    "go_version": "1.23",
                    "file_count": 2,
                    "status": "active",
                    "attempts": 0,
                    "next_run_at": start,
                    "submitted_at": start,
                    "updated_at": start,
                    # Versions qualify across the window.
                    "qualified_at": start
                    + timedelta(days=version * _DAYS / _SUBS_PER_OWNER),
                    "public_default": False,
                }
            )
    pins: list[dict[str, object]] = []
    at, epoch = start, 10_000
    while at <= end:
        pins.append(_pin_row(epoch, at))
        at += _PIN_EVERY
        epoch += 1
    rounds: list[dict[str, object]] = []
    for index in range(len(pins) // 4):
        scored_at = start + 4 * index * _PIN_EVERY + timedelta(minutes=30)
        seated = [subs[(index * 5 + i) % len(subs)] for i in range(5)]
        rounds.append(
            {
                "round_index": 1000 + index,
                "status": "scored",
                "epochs_per_round": 4,
                "first_epoch_index": (1000 + index) * 4,
                "secret": b"\x01" * 32,
                "commitment": "ab" * 32,
                "committed_at": scored_at - timedelta(hours=4),
                "committed_epoch_index": (1000 + index) * 4 - 4,
                "commitment_publication": "disabled",
                "seed": "cd" * 32,
                "columns": [
                    {
                        "column_id": f"c{i}",
                        "submission_id": str(sub["submission_id"]),
                        "owner_key": sub["owner_key"],
                        "counted": True,
                        "public_default": False,
                    }
                    for i, sub in enumerate(seated)
                ],
                "score": {
                    "columns": [
                        {
                            "column_id": f"c{i}",
                            "pack": {"score": 0.8, "discriminating": 3},
                            "cases": [
                                {
                                    "case_id": f"case-{i}-{n}",
                                    "verdicts": {"a": 0.5, "b": 1.0, "c": 0.0},
                                }
                                for n in range(_CASES_PER_COLUMN)
                            ],
                        }
                        for i in range(5)
                    ]
                },
                "scored_at": scored_at,
                "lease_attempts": 0,
            }
        )
    async with maker() as session, session.begin():
        await session.execute(insert(GeneratorSubmission), subs)
        for chunk in range(0, len(pins), 200):
            await session.execute(
                insert(LedgerEpochSnapshot), pins[chunk : chunk + 200]
            )
        for chunk in range(0, len(rounds), 50):
            await session.execute(insert(GeneratorRound), rounds[chunk : chunk + 50])
    return at


async def _tick(maker: async_sessionmaker[AsyncSession], now: datetime) -> float:
    started = time.perf_counter()
    async with maker() as session, session.begin():
        await sync_generator_source_releases(session, now=now)
    return (time.perf_counter() - started) * 1000


def _restart() -> None:
    """What a process restart loses: any in-memory state."""
    if hasattr(releases_mod, "_replay_cache"):
        releases_mod._replay_cache = None  # type: ignore[attr-defined]


async def test_sync_tick_timing(
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    now = datetime.now(UTC).replace(microsecond=0)
    next_pin_at = await _history(session_maker, now)
    _restart()
    first = await _tick(session_maker, now)
    steady = [await _tick(session_maker, now) for _ in range(5)]
    _restart()
    restarted = await _tick(session_maker, now)
    async with session_maker() as session, session.begin():
        await session.execute(
            insert(LedgerEpochSnapshot), [_pin_row(99_999, next_pin_at)]
        )
    new_pin = await _tick(session_maker, next_pin_at)
    print(
        f"\nsync tick ms: first={first:.1f} restart={restarted:.1f} "
        f"steady_median={sorted(steady)[2]:.1f} new_pin={new_pin:.1f}"
    )
