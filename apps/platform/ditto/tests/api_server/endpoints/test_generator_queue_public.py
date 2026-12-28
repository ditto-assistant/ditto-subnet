"""Public ``GET /api/v1/generator/queue`` challenger queue observability endpoint."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ditto.api_models.generator_rounds import GeneratorRoundSchedule
from ditto.api_models.popi import (
    PopiSettingsUpdate,
    PopiSettingsValues,
    popi_settings_confirmation,
)
from ditto.api_server import popi as popi_lane
from ditto.api_server.factory import create_api_server
from ditto.api_server.middleware.public_cache import is_cacheable_path
from ditto.db.models import GeneratorRound, GeneratorSubmission
from ditto.tests.api_server.endpoints.test_generator_rounds import (
    _apply_settings,
    _install,
)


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
        # A round records its index with the score; only a single pass does not.
        round_scored_index=None if round_score is None else 1,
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
        paused = (await client.get("/api/v1/generator/queue")).json()
        await _apply_settings(client, mode="shadow")
    assert paused["rounds_paused_reason"] == "mode_off"
    assert paused["estimated_rounds_per_day"] == 0.0

    app_open = create_api_server()  # a fresh app has no cached queue response
    _install(app_open, session_maker)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app_open), base_url="http://testserver"
    ) as client:
        resp = await client.get("/api/v1/generator/queue")
    assert resp.status_code == 200
    assert "max-age=30" in resp.headers.get("cache-control", "")
    body = resp.json()
    assert body["waiting_count"] == 0
    assert body["in_flight_count"] == 0
    assert body["awaiting_qualification"] == 0
    assert body["aging_interval_hours"] == 12
    assert body["incumbent_upgrade_count"] == 0
    assert body["estimated_rounds_per_day"] == 5.0
    assert body["rounds_paused_reason"] is None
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
        await _apply_settings(client, mode="shadow")
        resp = await client.get("/api/v1/generator/queue")
    assert resp.status_code == 200
    body = resp.json()
    # aged_a shares owner_key with scored_a (a counted incumbent), so it is
    # labeled owner_has_column and does NOT get a pick position or inflate
    # waiting_count; fresh_b is the sole pickable waiting entry at #1.
    assert body["waiting_count"] == 1
    assert body["in_flight_count"] == 1
    assert body["awaiting_qualification"] == 1
    assert body["incumbent_upgrade_count"] == 0
    assert body["estimated_rounds_per_day"] == 5.0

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
    assert entries[0]["estimated_wait_rounds"] is None
    assert entries[0]["estimated_wait_hours"] is None

    # Pickable entry is #1 (not shifted to #2 by the blocked owner entry)
    # and is seated in the next round, so wait is 0 rounds / 0.0 hours.
    assert entries[1]["queue_position"] == 1
    assert entries[1]["status"] == "challenger"
    assert entries[1]["family_position"] == 0
    assert entries[1]["age_steps"] == 0
    assert entries[1]["effective_position"] == 0
    assert entries[1]["estimated_wait_rounds"] == 0
    assert entries[1]["estimated_wait_hours"] == 0.0

    assert entries[2]["queue_position"] is None
    assert entries[2]["status"] == "in_flight"
    assert entries[2]["in_flight_round"] == 26300
    assert entries[2]["effective_position"] is None
    assert entries[2]["estimated_wait_rounds"] is None
    assert entries[2]["estimated_wait_hours"] is None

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


@pytest.mark.asyncio
async def test_public_generator_queue_eta_and_incumbent_upgrade_count(
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    """Queue reports pending incumbent_upgrade_count, cadence rounds/day, and
    per-entry estimated_wait_rounds / estimated_wait_hours cleanly."""
    app = create_api_server()
    _install(app, session_maker)
    now = datetime.now(UTC)

    # 5 incumbents scored in Round 26309 (first two supersede directly) + 3
    # extra scored generators so 5 counted + 1 exploration leave 2 challenger slots.
    incumbents = [
        _sub(
            hotkey=f"5QInc{idx}" + "A" * 42,
            owner_key=f"coldkey-qinc-{idx}",
            name=f"inc-{idx}",
            submitted_at=now - timedelta(hours=72),
            qualified_at=now - timedelta(hours=70),
            round_score=0.90 - idx * 0.04,
            module=f"example.com/qinc-{idx}",
            file_count=2 + idx,
            size_bytes=2000 + idx * 300,
        )
        for idx in range(5)
    ]
    extras = [
        _sub(
            hotkey=f"5QExt{idx}" + "B" * 42,
            owner_key=f"coldkey-qext-{idx}",
            name=f"ext-{idx}",
            submitted_at=now - timedelta(hours=72),
            qualified_at=now - timedelta(hours=70),
            round_score=0.50 - idx * 0.05,
            module=f"example.com/qext-{idx}",
            file_count=8 + idx,
            size_bytes=5000 + idx * 300,
        )
        for idx in range(3)
    ]
    for row in [*incumbents, *extras]:
        row.round_scored_index = 26309

    up0 = _sub(
        hotkey=incumbents[0].miner_hotkey,
        owner_key=incumbents[0].owner_key,
        name="inc-0-v2",
        submitted_at=now - timedelta(hours=5),
        qualified_at=now - timedelta(hours=4),
        module="example.com/qup-0",
        file_count=12,
        size_bytes=8000,
    )
    up1 = _sub(
        hotkey=incumbents[1].miner_hotkey,
        owner_key=incumbents[1].owner_key,
        name="inc-1-v2",
        submitted_at=now - timedelta(hours=4),
        qualified_at=now - timedelta(hours=3),
        module="example.com/qup-1",
        file_count=13,
        size_bytes=8500,
    )
    incumbents[0].status = "superseded"
    incumbents[0].status_reason = f"superseded by {up0.submission_id}"
    incumbents[1].status = "superseded"
    incumbents[1].status_reason = f"superseded by {up1.submission_id}"

    newcomers = [
        _sub(
            hotkey=f"5QNew{idx}" + "C" * 42,
            owner_key=f"coldkey-qnew-{idx}",
            name=f"newcomer-{idx}",
            submitted_at=now - timedelta(hours=3 - idx * 0.5),
            qualified_at=now - timedelta(minutes=120 - idx * 20),
            module=f"example.com/qnew-{idx}",
            file_count=14 + idx,
            size_bytes=9000 + idx * 400,
        )
        for idx in range(4)
    ]

    round_cols = []
    score_cols = []
    for idx, row in enumerate([*incumbents, *extras]):
        cid = f"c{idx}"
        round_cols.append(
            {
                "column_id": cid,
                "submission_id": str(row.submission_id),
                "miner_hotkey": row.miner_hotkey,
                "owner_key": row.owner_key,
                "source_sha256": row.source_sha256,
                "counted": idx < 5,
                "public_default": False,
            }
        )
        score_cols.append(
            {
                "column_id": cid,
                "pack": {
                    "status": "scored",
                    "score": row.round_score,
                    "raw_credit": row.round_score,
                    "discriminating": 1,
                    "trivial": 0,
                    "unsolved": 0,
                    "duplicate": 0,
                    "unsolved_rate": 0.0,
                    "cases": [],
                },
            }
        )

    async with session_maker() as session, session.begin():
        session.add_all([*incumbents, *extras, up0, up1, *newcomers])
        session.add(
            GeneratorRound(
                round_index=26309,
                first_epoch_index=26309,
                committed_epoch_index=26308,
                commitment_publication="disabled",
                status="scored",
                epochs_per_round=4,
                commitment="d" * 64,
                secret=b"\x04" * 32,
                seed="e" * 64,
                committed_at=now - timedelta(hours=10),
                opened_at=now - timedelta(hours=9),
                scored_at=now - timedelta(hours=6),
                columns=round_cols,
                panel=[],
                score={"columns": score_cols, "agents": []},
            )
        )

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport, base_url="http://testserver"
    ) as client:
        await _apply_settings(client, mode="shadow")
        resp = await client.get("/api/v1/generator/queue")
    assert resp.status_code == 200
    body = resp.json()
    assert body["incumbent_upgrade_count"] == 2
    assert body["estimated_rounds_per_day"] == 5.0
    assert body["waiting_count"] == 6

    by_id = {entry["submission_id"]: entry for entry in body["entries"]}
    # up0 and newcomers[0] are seated as challengers in the next round.
    assert by_id[str(up0.submission_id)]["status"] == "challenger"
    assert by_id[str(up0.submission_id)]["estimated_wait_rounds"] == 0
    assert by_id[str(up0.submission_id)]["estimated_wait_hours"] == 0.0

    assert by_id[str(newcomers[0].submission_id)]["status"] == "challenger"
    assert by_id[str(newcomers[0].submission_id)]["estimated_wait_rounds"] == 0
    assert by_id[str(newcomers[0].submission_id)]["estimated_wait_hours"] == 0.0

    # Remaining 4 waiting entries advance at 2 challenger slots / round (4.8h/round).
    waiting_entries = [e for e in body["entries"] if e["status"] == "waiting"]
    assert [e["estimated_wait_rounds"] for e in waiting_entries] == [1, 1, 2, 2]
    assert [e["estimated_wait_hours"] for e in waiting_entries] == [4.8, 4.8, 9.6, 9.6]

    # When the live loop schedule reports a faster cadence (epochs_per_round=2,
    # tempo=360 -> 10 rounds/day, 2.4h/round), wait hours and rounds/day update.
    app_fast = create_api_server()
    _install(app_fast, session_maker)
    app_fast.state.generator_round_loop = SimpleNamespace(
        schedule=GeneratorRoundSchedule(
            mode="shadow",
            epochs_per_round=2,
            tempo=360,
        )
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app_fast), base_url="http://testserver"
    ) as client:
        resp_fast = await client.get("/api/v1/generator/queue")
    assert resp_fast.status_code == 200
    fast_body = resp_fast.json()
    assert fast_body["estimated_rounds_per_day"] == 10.0
    fast_waiting = [e for e in fast_body["entries"] if e["status"] == "waiting"]
    assert [e["estimated_wait_rounds"] for e in fast_waiting] == [1, 1, 2, 2]
    assert [e["estimated_wait_hours"] for e in fast_waiting] == [2.4, 2.4, 4.8, 4.8]

    # While single_pass_generator_gate pauses rounds, the order stays visible
    # but no entry, seated or waiting, is promised a round.
    async with session_maker() as session, session.begin():
        await popi_lane.apply_settings(
            session,
            PopiSettingsUpdate(
                expected_version=0,
                settings=PopiSettingsValues(
                    mode="enforce", single_pass_generator_gate=True
                ),
                reason="test queue estimates while rounds are paused",
                actor="test@heyditto.ai",
                confirmation=popi_settings_confirmation("enforce"),
            ),
        )
    app_paused = create_api_server()  # a fresh app has no cached queue response
    _install(app_paused, session_maker)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app_paused), base_url="http://testserver"
    ) as client:
        resp_paused = await client.get("/api/v1/generator/queue")
    assert resp_paused.status_code == 200
    paused = resp_paused.json()
    assert paused["rounds_paused_reason"] == "single_pass_generator_gate_active"
    assert paused["estimated_rounds_per_day"] == 0.0
    assert paused["waiting_count"] == 6
    assert [e["queue_position"] for e in paused["entries"]] == [
        e["queue_position"] for e in body["entries"]
    ]
    assert {e["estimated_wait_rounds"] for e in paused["entries"]} == {None}
    assert {e["estimated_wait_hours"] for e in paused["entries"]} == {None}
