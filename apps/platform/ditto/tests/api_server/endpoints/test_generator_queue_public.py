"""Public ``GET /api/v1/generator/queue`` challenger queue observability endpoint."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ditto.api_server.factory import create_api_server
from ditto.api_server.middleware.public_cache import is_cacheable_path
from ditto.db.models import GeneratorRound, GeneratorSubmission
from ditto.tests.api_server.endpoints.test_generator_rounds import _install


def _sub(
    *,
    hotkey: str,
    owner_key: str,
    name: str,
    qualified_at: datetime | None,
    submitted_at: datetime,
    round_score: float | None = None,
    module: str = "example.com/gen",
    file_count: int = 2,
    size_bytes: int = 2048,
) -> GeneratorSubmission:
    uid = uuid4()
    return GeneratorSubmission(
        submission_id=uid,
        miner_hotkey=hotkey,
        owner_key=owner_key,
        name=name,
        source_sha256=uid.hex * 2,
        tree_sha256=uid.hex[::-1] * 2,
        source_bytes=b"x" * size_bytes,
        size_bytes=size_bytes,
        module=module,
        go_version="1.23",
        file_count=file_count,
        status="active",
        submitted_at=submitted_at,
        next_run_at=submitted_at,
        qualified_at=qualified_at,
        round_score=round_score,
    )


def test_generator_queue_path_is_public_cacheable() -> None:
    assert is_cacheable_path("/api/v1/generator/queue") is True


@pytest.mark.asyncio
async def test_public_generator_queue_empty(
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    app = create_api_server()
    _install(app, session_maker)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport, base_url="http://testserver"
    ) as client:
        resp = await client.get("/api/v1/generator/queue")
    assert resp.status_code == 200
    assert "max-age=30" in resp.headers.get("cache-control", "")
    body = resp.json()
    assert body["waiting_count"] == 0
    assert body["in_flight_count"] == 0
    assert body["awaiting_qualification"] == 0
    assert body["aging_interval_hours"] == 12
    assert body["entries"] == []


@pytest.mark.asyncio
async def test_public_generator_queue_order_aging_in_flight_and_privacy(
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    app = create_api_server()
    _install(app, session_maker)
    now = datetime.now(UTC)

    # 5 scored incumbents fill counted_columns (default 5), including Family A's
    # first build; aged_a is Family A's follow-up build aged 36h (3 aging steps
    # -> effective_position = 1 - 3 = -2, ahead of a brand-new family).
    scored_a = _sub(
        hotkey="5" + "A" * 47,
        owner_key="coldkey-secret-A",
        name="alpha-v1",
        submitted_at=now - timedelta(hours=72),
        qualified_at=now - timedelta(hours=70),
        round_score=0.5,
        size_bytes=2000,
    )
    other_scored = [
        _sub(
            hotkey=f"5{chr(ord('F') + idx)}" + "1" * 46,
            owner_key=f"coldkey-incumbent-{idx}",
            name=f"incumbent-{idx}",
            submitted_at=now - timedelta(hours=80 + idx),
            qualified_at=now - timedelta(hours=78 + idx),
            round_score=0.4 - idx * 0.05,
            module=f"example.com/incumbent{idx}",
            file_count=3 + idx,
            size_bytes=3000 + idx * 500,
        )
        for idx in range(4)
    ]
    aged_a = _sub(
        hotkey="5" + "B" * 47,
        owner_key="coldkey-secret-A",
        name="alpha-v2",
        submitted_at=now - timedelta(hours=40),
        qualified_at=now - timedelta(hours=36),
        size_bytes=2005,
    )
    fresh_b = _sub(
        hotkey="5" + "C" * 47,
        owner_key="coldkey-secret-B",
        name="beta-v1",
        submitted_at=now - timedelta(hours=1),
        qualified_at=now,
        module="example.com/beta",
        file_count=5,
        size_bytes=9000,
    )
    in_flight_c = _sub(
        hotkey="5" + "D" * 47,
        owner_key="coldkey-secret-C",
        name="gamma-v1",
        submitted_at=now - timedelta(hours=10),
        qualified_at=now - timedelta(hours=9),
        module="example.com/gamma",
        file_count=3,
        size_bytes=5000,
    )
    unqualified_d = _sub(
        hotkey="5" + "E" * 47,
        owner_key="coldkey-secret-D",
        name="delta-unqualified",
        submitted_at=now - timedelta(minutes=10),
        qualified_at=None,
        module="example.com/delta",
        file_count=4,
        size_bytes=7000,
    )

    async with session_maker() as session, session.begin():
        session.add_all(
            [scored_a, *other_scored, aged_a, fresh_b, in_flight_c, unqualified_d]
        )
        session.add(
            GeneratorRound(
                round_index=26300,
                first_epoch_index=26300,
                committed_epoch_index=26299,
                commitment_publication="disabled",
                status="running",
                epochs_per_round=4,
                commitment="a" * 64,
                secret=b"\x01" * 32,
                seed="c" * 64,
                committed_at=now - timedelta(hours=2),
                opened_at=now - timedelta(hours=1),
                columns=[
                    {
                        "column_id": "c1",
                        "submission_id": str(in_flight_c.submission_id),
                        "miner_hotkey": in_flight_c.miner_hotkey,
                        "owner_key": in_flight_c.owner_key,
                        "counted": False,
                        "public_default": False,
                    }
                ],
                panel=[],
            )
        )

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport, base_url="http://testserver"
    ) as client:
        resp = await client.get("/api/v1/generator/queue")
    assert resp.status_code == 200
    body = resp.json()
    # aged_a shares owner_key with scored_a (a counted incumbent), so it is
    # labeled owner_has_column and does NOT get a pick position or inflate
    # waiting_count; fresh_b is the sole pickable waiting entry at #1.
    assert body["waiting_count"] == 1
    assert body["in_flight_count"] == 1
    assert body["awaiting_qualification"] == 1

    entries = body["entries"]
    assert [e["submission_id"] for e in entries] == [
        str(aged_a.submission_id),
        str(fresh_b.submission_id),
        str(in_flight_c.submission_id),
    ]

    # Aged follow-up promoted ahead of brand-new family via 3 aging steps,
    # but blocked because its owner already holds a counted column.
    assert entries[0]["status"] == "owner_has_column"
    assert entries[0]["queue_position"] is None
    assert entries[0]["family_position"] == 1
    assert entries[0]["age_steps"] == 3
    assert entries[0]["effective_position"] == -2
    assert entries[0]["name"] == "alpha-v2"

    # Pickable entry is #1 (not shifted to #2 by the blocked owner entry).
    assert entries[1]["queue_position"] == 1
    assert entries[1]["family_position"] == 0
    assert entries[1]["age_steps"] == 0
    assert entries[1]["effective_position"] == 0

    assert entries[2]["queue_position"] is None
    assert entries[2]["status"] == "in_flight"
    assert entries[2]["in_flight_round"] == 26300
    assert entries[2]["effective_position"] is None

    # Sensitive operator-only fields must never leak in the public queue.
    forbidden = {
        "owner_key",
        "family",
        "family_size",
        "family_measured",
        "novelty",
        "module",
        "file_count",
        "size_bytes",
    }
    for entry in entries:
        assert forbidden.isdisjoint(entry.keys())
