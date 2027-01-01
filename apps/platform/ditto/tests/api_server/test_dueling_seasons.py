"""Dueling-bench seasons (bench v16+): lifecycle and generator-scorer work.

Seasons commit ahead of their anchor, battery their candidates, open on a
round boundary with a frozen pin, serve slice work, and close and reveal on
schedule. Everything stays inert until dueling is enabled and a v16+ contract
is active or rolling out.
"""

from __future__ import annotations

import base64
import hashlib
import json
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import bittensor
import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

import ditto.api_server.dueling_seasons as dueling_mod
import ditto.api_server.generator_source_releases as releases_mod
from ditto.api_models.agent_status import AgentStatus
from ditto.api_models.generator import generator_settings_confirmation
from ditto.api_models.source_disclosure import SourceDisclosure
from ditto.api_models.ticket_status import TicketPurpose, TicketStatus
from ditto.api_server.confirmation_seed_anchor import (
    list_reign_seed_anchors,
    resolve_reign_seed_anchor,
)
from ditto.api_server.dueling_seasons import (
    DuelingEvidenceRejected,
    DuelingSliceUnavailable,
    advance_seasons,
    dueling_score_evidence,
    resolve_dueling_slice,
)
from ditto.api_server.endpoints.admin_dueling import release_status
from ditto.api_server.generator_competition import load_settings
from ditto.api_server.generator_rounds import ChainPosition
from ditto.api_server.generator_source_releases import (
    prune_released_slice_bytes,
    release_time,
    sync_generator_source_releases,
)
from ditto.db.models import (
    Agent,
    BenchmarkRollout,
    BenchmarkRolloutMember,
    DuelingSeason,
    DuelingSeasonBattery,
    DuelingSlicePreparation,
    GeneratorOperatorAction,
    GeneratorRound,
    GeneratorRoundCaseVerdict,
    GeneratorSourceRelease,
    GeneratorSubmission,
    Score,
    ScoreAuditEntry,
    ValidatorTicket,
)
from ditto.db.queries.artifact_release_settings import ArtifactReleasePolicy
from ditto.db.queries.confirmation_seed_anchors import NIL_SEASON_KEY
from ditto.db.queries.dueling_season_window import (
    dueling_season_window,
    season_scope_predicate,
)
from ditto.db.queries.score_retests import (
    DUELING_ROTATION_RETEST_BASIS,
    activate_next_score_retest,
    queue_dueling_rotation_retests,
    score_retest_queue_positions,
)
from ditto.tests.api_server.endpoints.test_generator_competition import (
    _ADMIN,
    _SCORER,
    _archive,
    _install,
    _open_lane,
    _settings,
)
from ditto.tests.api_server.endpoints.test_generator_rounds import _seed_agent
from ditto.tests.source_release_fixtures import set_release_policy_history
from ditto_screening_protocol.dueling import season_commitment, season_seed, slice_seed

_WORK = "/api/v1/generator-scorer/dueling-work"
_SETTINGS_URL = "/api/v1/admin/generator-competition/settings"
_POLL = {"scorer_version": "challenge-scorer/9", "dueling_work_kinds": "slice,battery"}
_ROUND = 10
_EPOCHS = 4
_BLOCK = "0x" + "7c" * 32
_DEFAULT_KEY = bittensor.Keypair.create_from_uri("//Dave").ss58_address
_MINER_KEY = bittensor.Keypair.create_from_uri("//Eve").ss58_address
_WEAK_KEY = bittensor.Keypair.create_from_uri("//Ferdie").ss58_address


def _position(epoch: int) -> ChainPosition:
    return ChainPosition(
        subnet_epoch_index=epoch,
        last_epoch_block=1000 + epoch * 360,
        last_epoch_block_hash=_BLOCK,
        tempo=360,
        block=1000 + epoch * 360 + 5,
    )


async def _tick(maker: async_sessionmaker[AsyncSession], epoch: int) -> list[str]:
    async with maker() as session, session.begin():
        resolved = await load_settings(session)
        return await advance_seasons(
            session, resolved=resolved, position=_position(epoch), now=datetime.now(UTC)
        )


async def _generator(
    maker: async_sessionmaker[AsyncSession],
    *,
    hotkey: str,
    owner: str,
    salt: str,
    public_default: bool = False,
) -> GeneratorSubmission:
    raw = _archive(salt)
    now = datetime.now(UTC)
    row = GeneratorSubmission(
        submission_id=uuid4(),
        miner_hotkey=hotkey,
        owner_key=owner,
        source_sha256=hashlib.sha256(raw).hexdigest(),
        tree_sha256=hashlib.sha256(salt.encode()).hexdigest(),
        source_bytes=raw,
        size_bytes=len(raw),
        module="example.com/gen",
        go_version="1.23",
        file_count=2,
        status="active",
        attempts=0,
        next_run_at=now,
        submitted_at=now,
        updated_at=now,
        qualified_at=now,
        public_default=public_default,
    )
    async with maker() as session, session.begin():
        session.add(row)
    return row


async def _scored_round(
    maker: async_sessionmaker[AsyncSession],
    columns: list[tuple[GeneratorSubmission, float, float]],
) -> None:
    """A scored round ``_ROUND`` whose columns scored ``(score, unsolved)``."""
    now = datetime.now(UTC)
    async with maker() as session, session.begin():
        session.add(
            GeneratorRound(
                round_index=_ROUND,
                status="scored",
                epochs_per_round=_EPOCHS,
                first_epoch_index=_ROUND * _EPOCHS,
                secret=b"\x01" * 32,
                commitment="ab" * 32,
                committed_at=now,
                committed_epoch_index=_ROUND * _EPOCHS - 4,
                commitment_publication="disabled",
                seed="cd" * 32,
                columns=[
                    {
                        "column_id": f"c{i}",
                        "submission_id": str(sub.submission_id),
                        "owner_key": sub.owner_key,
                        "counted": True,
                        "public_default": False,
                    }
                    for i, (sub, _, _) in enumerate(columns)
                ],
                score={
                    "columns": [
                        {
                            "column_id": f"c{i}",
                            "pack": {
                                "score": score,
                                "discriminating": 10,
                                "unsolved_rate": unsolved,
                            },
                        }
                        for i, (_, score, unsolved) in enumerate(columns)
                    ]
                },
                scored_at=now,
                lease_attempts=0,
            )
        )
        await session.flush()
        for i, (sub, _, _) in enumerate(columns):
            session.add(
                GeneratorRoundCaseVerdict(
                    round_index=_ROUND,
                    column_id=f"c{i}",
                    case_id="case-0",
                    submission_id=sub.submission_id,
                    position=0,
                    fingerprint=f"fp-{i}",
                    status="discriminating",
                    panel_size=5,
                    solvers=3,
                    solver_owners=3,
                    mean_score=0.6,
                    champion_failed=False,
                    credit=1.0,
                )
            )


def _active(monkeypatch: pytest.MonkeyPatch, version: int) -> None:
    async def _version(*_args: Any, **_kwargs: Any) -> int:
        return version

    monkeypatch.setattr(dueling_mod, "active_bench_version", _version)


async def _seasons(maker: async_sessionmaker[AsyncSession]) -> list[DuelingSeason]:
    async with maker() as session:
        return list(
            await session.scalars(
                select(DuelingSeason).order_by(DuelingSeason.season_index)
            )
        )


def _slice_bytes(work: dict[str, Any], *, seed_override: str | None = None) -> bytes:
    doc = {
        "contract": "dittobench-dueling-slice/v1",
        "bench_version": work["bench_version"],
        "season_id": work["season_id"],
        "season_index": work["season_index"],
        "run_seed": work["run_seed"],
        "columns": [
            {
                "column_id": column["column_id"],
                "submission_id": column["submission_id"],
                "owner_key": column["owner_key"],
                "miner_hotkey": column["miner_hotkey"],
                "grading_bench_version": column["grading_bench_version"],
                "slice_seed": seed_override or column["slice_seed"],
                "public_default": column["public_default"],
                "substituted": False,
                "pack_sha256": "ee" * 32,
                "pack": {"cases": []},
            }
            for column in work["columns"]
        ],
    }
    return json.dumps(doc, separators=(",", ":"), sort_keys=True).encode()


def _slice_post(work: dict[str, Any], raw: bytes) -> dict[str, Any]:
    return {
        "lease_id": work["lease_id"],
        "preparation_id": work["preparation_id"],
        "scorer_version": "challenge-scorer/9",
        "columns": [{"column_id": c["column_id"], "ok": True} for c in work["columns"]],
        "slice_sha256": hashlib.sha256(raw).hexdigest(),
        "slice_base64": base64.b64encode(raw).decode(),
    }


async def _open_season(
    maker: async_sessionmaker[AsyncSession],
    default: GeneratorSubmission,
    *,
    season_index: int = 5,
) -> UUID:
    """An open v16 season whose five columns are the public default."""
    season_id = uuid4()
    secret = b"\x02" * 32
    pin = {
        "column_id": "c0",
        "submission_id": str(default.submission_id),
        "miner_hotkey": default.miner_hotkey,
        "owner_key": "",
        "tree_sha256": default.tree_sha256,
        "source_sha256": default.source_sha256,
        "grading_bench_version": 15,
        "public_default": True,
    }
    async with maker() as session, session.begin():
        session.add(
            DuelingSeason(
                id=season_id,
                bench_version=16,
                season_index=season_index,
                shadow=False,
                status="open",
                commitment=season_commitment(season_index, secret),
                secret=secret,
                committed_at=datetime.now(UTC),
                rounds_per_season=4,
                anchor_block=1,
                anchor_block_hash=_BLOCK,
                season_seed=season_seed(season_index, secret, _BLOCK),
                columns=[{**pin, "column_id": f"c{i}"} for i in range(5)],
                closes_at_round=season_index + 4,
                detail={
                    "fallback": {
                        "submission_id": str(default.submission_id),
                        "source_sha256": default.source_sha256,
                    }
                },
            )
        )
    return season_id


class TestDuelingSeasons:
    async def test_commit_battery_open_slice_close_and_reveal(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _install(app, session_maker)
        await _open_lane(
            client,
            epochs_per_round=_EPOCHS,
            dueling_enabled=True,
            privacy_window_rounds=6,
            skip_unchanged_rounds=False,
        )
        _active(monkeypatch, 16)
        default = await _generator(
            session_maker,
            hotkey=_DEFAULT_KEY,
            owner="public-default",
            salt="default",
            public_default=True,
        )
        miner = await _generator(
            session_maker, hotkey=_MINER_KEY, owner="coldkey:a", salt="a"
        )
        weak = await _generator(
            session_maker, hotkey=_WEAK_KEY, owner="coldkey:b", salt="b"
        )
        await _scored_round(session_maker, [(miner, 0.4, 0.1), (weak, 0.5, 0.5)])

        # 1. Inside round 10 the season opening on round 11 commits, and its
        # eligible candidates (not the mostly unsolved one) queue a battery.
        notes = await _tick(session_maker, _ROUND * _EPOCHS + 1)
        assert any("season 11 v16: committed" in note for note in notes)
        [season] = await _seasons(session_maker)
        assert season.status == "committed" and season.shadow is False
        assert season.commitment == season_commitment(11, season.secret)
        async with session_maker() as session:
            batteries = {
                row.submission_id: row
                for row in await session.scalars(select(DuelingSeasonBattery))
            }
        assert set(batteries) == {miner.submission_id, default.submission_id}

        # 2. Only a scorer advertising the kind gets battery work.
        idle = await client.get(
            _WORK, headers=_SCORER, params={"scorer_version": "challenge-scorer/8"}
        )
        assert idle.json() == {"work": None}
        work = (await client.get(_WORK, headers=_SCORER, params=_POLL)).json()["work"]
        assert work["kind"] == "battery" and work["cases"] == 35
        assert len(work["seeds"]) == 32 and len(set(work["seeds"])) == 32
        assert {c["submission_id"] for c in work["candidates"]} == {
            str(miner.submission_id),
            str(default.submission_id),
        }
        posted = await client.post(
            "/api/v1/generator-scorer/dueling-battery",
            headers=_SCORER,
            json={
                "lease_id": work["lease_id"],
                "season_id": work["season_id"],
                "scorer_version": "challenge-scorer/9",
                "candidates": [
                    {
                        "submission_id": c["submission_id"],
                        "ok": True,
                        "grading_bench_version": 15,
                    }
                    for c in work["candidates"]
                ],
            },
        )
        assert posted.status_code == 200, posted.text
        assert len(posted.json()["passed"]) == 2

        # 3. At round 11's first epoch the season opens on that block.
        notes = await _tick(session_maker, 11 * _EPOCHS)
        assert any("season 11 v16: open (1 miner column(s))" in n for n in notes)
        seasons = await _seasons(session_maker)
        opened = next(s for s in seasons if s.season_index == 11)
        assert opened.status == "open" and opened.closes_at_round == 12
        assert opened.anchor_block == 1000 + 11 * _EPOCHS * 360
        assert opened.season_seed == season_seed(11, opened.secret, _BLOCK)
        assert [c["submission_id"] for c in opened.columns or ()] == [
            str(miner.submission_id)
        ] + [str(default.submission_id)] * 4
        assert [c["owner_key"] for c in opened.columns or ()] == ["coldkey:a"] + [
            ""
        ] * 4
        assert any(s.season_index == 12 and s.status == "committed" for s in seasons)

        # 4. A slice preparation leases with every column's slice seed; a
        # slice for another seed is refused and the lease stays current.
        prep_id = uuid4()
        async with session_maker() as session, session.begin():
            session.add(
                DuelingSlicePreparation(
                    id=prep_id,
                    season_id=opened.id,
                    run_seed=7,
                    status="pending",
                    attempts=0,
                )
            )
        work = (await client.get(_WORK, headers=_SCORER, params=_POLL)).json()["work"]
        assert work["kind"] == "slice" and work["preparation_id"] == str(prep_id)
        assert work["cases_per_column"] == 35
        assert opened.season_seed is not None
        assert [c["slice_seed"] for c in work["columns"]] == [
            slice_seed(opened.season_seed, 7, f"c{i}") for i in range(5)
        ]
        assert work["fallback"]["submission_id"] == str(default.submission_id)
        assert "secret" not in json.dumps(work) and opened.season_seed not in (
            json.dumps(work)
        )
        bad = _slice_bytes(work, seed_override="00" * 32)
        refused = await client.post(
            "/api/v1/generator-scorer/dueling-slice",
            headers=_SCORER,
            json=_slice_post(work, bad),
        )
        assert refused.status_code == 409 and "slice seed" in refused.text
        good = _slice_bytes(work)
        ready = await client.post(
            "/api/v1/generator-scorer/dueling-slice",
            headers=_SCORER,
            json=_slice_post(work, good),
        )
        assert ready.status_code == 200, ready.text
        assert ready.json()["status"] == "ready"
        async with session_maker() as session:
            row = await session.get(DuelingSlicePreparation, prep_id)
            assert row is not None and row.slice_bytes == good
            assert row.slice_sha256 == hashlib.sha256(good).hexdigest()
        # Pinned bytes win: the lease is spent, a repost is refused.
        again = await client.post(
            "/api/v1/generator-scorer/dueling-slice",
            headers=_SCORER,
            json=_slice_post(work, good),
        )
        assert again.status_code == 409

        # 5. Once its successor can open, the season closes at its boundary
        # and reveals after the window.
        assert await _pass_batteries(client) == 1
        await _tick(session_maker, 12 * _EPOCHS)
        closed = next(s for s in await _seasons(session_maker) if s.season_index == 11)
        assert closed.status == "closed" and closed.reveal_at_epoch == 48 + 6
        await _tick(session_maker, 12 * _EPOCHS + 6)
        revealed = next(
            s for s in await _seasons(session_maker) if s.season_index == 11
        )
        assert revealed.status == "revealed" and revealed.revealed_at is not None

    async def test_pausing_uploads_keeps_seasons_and_mode_off_is_refused(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """2026-12-23: ``mode=off``, set to close uploads, stopped dueling
        seasons and with them every bench v16+ lease. The upload pause does
        not, and ``mode=off`` now needs an explicit override."""
        _install(app, session_maker)
        lane: dict[str, Any] = {
            "epochs_per_round": _EPOCHS,
            "dueling_enabled": True,
            "mode": "enforce",
        }
        await _open_lane(client, **lane)
        _active(monkeypatch, 16)

        async def _write(**overrides: Any) -> httpx.Response:
            board = (await client.get(_SETTINGS_URL, headers=_ADMIN)).json()
            flags = {
                key: overrides.pop(key)
                for key in ("override_dueling_stop",)
                if key in overrides
            }
            settings = _settings(**{**lane, **overrides})
            return await client.post(
                _SETTINGS_URL,
                headers=_ADMIN,
                json={
                    "expected_revision": board["effective"]["revision"],
                    "settings": settings,
                    "reason": "close generator uploads",
                    "actor": "backroom:test",
                    "confirmation": generator_settings_confirmation(settings["mode"]),
                    **flags,
                },
            )

        stops: tuple[dict[str, Any], ...] = (
            {"mode": "off"},
            {"dueling_enabled": False},
            # A canary's shadow seasons do not stand in for the live bench.
            {"mode": "off", "dueling_shadow_bench_version": 16},
        )
        for stop in stops:
            refused = await _write(**stop)
            assert refused.status_code == 409, refused.text
            assert "uploads_paused" in refused.text
            assert "bench v16" in refused.text

        paused = await _write(uploads_paused=True)
        assert paused.status_code == 200, paused.text
        async with session_maker() as session:
            target = await dueling_mod.dueling_target(
                session, (await load_settings(session)).settings
            )
        assert (target.bench_version, target.blocked) == (16, None)
        await _tick(session_maker, _ROUND * _EPOCHS + 1)
        [season] = await _seasons(session_maker)
        assert (season.season_index, season.status) == (11, "committed")

        forced = await _write(mode="off", override_dueling_stop=True)
        assert forced.status_code == 200, forced.text
        # Already stopped: a further write changes nothing and needs no override.
        again = await _write(mode="off", window_days=8)
        assert again.status_code == 200, again.text

    async def test_mode_off_needs_no_override_below_the_dueling_bench(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _install(app, session_maker)
        await _open_lane(client, epochs_per_round=_EPOCHS, dueling_enabled=True)
        _active(monkeypatch, 15)
        await _open_lane(
            client, epochs_per_round=_EPOCHS, dueling_enabled=True, mode="off"
        )

    async def test_a_season_voided_before_its_boundary_is_recommitted(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _install(app, session_maker)
        await _open_lane(client, epochs_per_round=_EPOCHS, dueling_enabled=True)
        _active(monkeypatch, 16)
        await _tick(session_maker, _ROUND * _EPOCHS + 1)
        [first] = await _seasons(session_maker)
        assert (first.season_index, first.status) == (11, "committed")

        async def _no_rollout(*_args: Any, **_kwargs: Any) -> None:
            return None

        with monkeypatch.context() as patch:
            # The target contract goes away before the season's boundary.
            _active(patch, 15)
            patch.setattr(dueling_mod, "open_rollout", _no_rollout)
            await _tick(session_maker, _ROUND * _EPOCHS + 2)
        [voided] = await _seasons(session_maker)
        assert voided.status == "void"
        await _tick(session_maker, _ROUND * _EPOCHS + 3)
        [again] = await _seasons(session_maker)
        assert (again.season_index, again.status) == (11, "committed")
        assert again.id != first.id and again.commitment != first.commitment

    async def test_seasons_run_while_source_is_never_released(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """``disclosure = never`` used to block every season, and with it
        every bench v16+ lease (2026-12-23)."""
        _install(app, session_maker)
        await _open_lane(client, epochs_per_round=_EPOCHS, dueling_enabled=True)
        _active(monkeypatch, 16)
        async with session_maker() as session, session.begin():
            await set_release_policy_history(session, (datetime.now(UTC), "never", 48))
        async with session_maker() as session:
            target = await dueling_mod.dueling_target(
                session, (await load_settings(session)).settings
            )
        assert (target.bench_version, target.blocked) == (16, None)
        await _tick(session_maker, _ROUND * _EPOCHS + 1)
        [season] = await _seasons(session_maker)
        assert (season.season_index, season.status) == (11, "committed")

    async def test_scorer_fault_releases_a_slice_lease(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        _install(app, session_maker)
        await _open_lane(client, epochs_per_round=_EPOCHS, dueling_enabled=True)
        default = await _generator(
            session_maker,
            hotkey=_DEFAULT_KEY,
            owner="public-default",
            salt="default",
            public_default=True,
        )
        season_id = await _open_season(session_maker, default)
        async with session_maker() as session, session.begin():
            session.add(
                DuelingSlicePreparation(
                    id=uuid4(),
                    season_id=season_id,
                    run_seed=9,
                    status="pending",
                    attempts=0,
                )
            )
        work = (await client.get(_WORK, headers=_SCORER, params=_POLL)).json()["work"]
        assert work["kind"] == "slice"
        ack = await client.post(
            "/api/v1/generator-scorer/fault",
            headers=_SCORER,
            json={
                "work": "dueling",
                "lease_id": work["lease_id"],
                "error_kind": "sandbox",
                "detail": "docker daemon restarted",
                "scorer_version": "challenge-scorer/9",
            },
        )
        assert ack.status_code == 200 and ack.json()["action"] == "released"
        again = (await client.get(_WORK, headers=_SCORER, params=_POLL)).json()["work"]
        assert again["preparation_id"] == work["preparation_id"]
        assert UUID(again["lease_id"]) != UUID(work["lease_id"])
        # An unsupported request (here a digest mismatch) fails it for good.
        refused = await client.post(
            "/api/v1/generator-scorer/fault",
            headers=_SCORER,
            json={
                "work": "dueling",
                "lease_id": again["lease_id"],
                "season_id": again["season_id"],
                "preparation_id": again["preparation_id"],
                "error_kind": "unsupported_request",
                "detail": "tree digest mismatch",
                "scorer_version": "challenge-scorer/9",
            },
        )
        assert refused.status_code == 200 and refused.json()["action"] == "voided"
        assert (await client.get(_WORK, headers=_SCORER, params=_POLL)).json() == {
            "work": None
        }
        async with session_maker() as session:
            prep = await session.get(
                DuelingSlicePreparation, UUID(work["preparation_id"])
            )
            assert prep is not None and prep.status == "failed"
            assert "tree digest mismatch" in (prep.error or "")


async def _pass_batteries(client: httpx.AsyncClient) -> int:
    """Pass every queued battery candidate; returns how many batteries ran."""
    ran = 0
    while True:
        work = (await client.get(_WORK, headers=_SCORER, params=_POLL)).json()["work"]
        if work is None or work["kind"] != "battery":
            return ran
        posted = await client.post(
            "/api/v1/generator-scorer/dueling-battery",
            headers=_SCORER,
            json={
                "lease_id": work["lease_id"],
                "season_id": work["season_id"],
                "scorer_version": "challenge-scorer/9",
                "candidates": [
                    {
                        "submission_id": c["submission_id"],
                        "ok": True,
                        "grading_bench_version": 15,
                    }
                    for c in work["candidates"]
                ],
            },
        )
        assert posted.status_code == 200, posted.text
        ran += 1


class TestIdleSeasonExtension:
    async def test_an_idle_boundary_extends_the_season_and_a_change_rotates(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from ditto.api_server.season_duel import (
            season_duel_entrant_excluded,
            season_duel_excluded_entrants,
        )

        _install(app, session_maker)
        await _open_lane(
            client,
            epochs_per_round=_EPOCHS,
            dueling_enabled=True,
            privacy_window_rounds=6,
        )
        _active(monkeypatch, 16)
        incumbent = await _seed_agent(session_maker, 1)
        runner_up = await _seed_agent(session_maker, 3)
        queued: list[UUID] = []
        board = [incumbent, runner_up]

        async def _cohort(*_args: Any) -> tuple[list[UUID], str]:
            return list(board), "continual_cohort"

        async def _queue(*_args: Any, season_id: UUID, **_kwargs: Any) -> dict:
            queued.append(season_id)
            return {"queued": 1}

        monkeypatch.setattr(dueling_mod, "_rotation_cohort", _cohort)
        import ditto.db.queries.score_retests as retests_mod

        monkeypatch.setattr(retests_mod, "queue_dueling_rotation_retests", _queue)
        await _generator(
            session_maker,
            hotkey=_DEFAULT_KEY,
            owner="public-default",
            salt="default",
            public_default=True,
        )
        miner = await _generator(
            session_maker, hotkey=_MINER_KEY, owner="coldkey:a", salt="a"
        )
        await _scored_round(session_maker, [(miner, 0.4, 0.1)])

        # Season 11 commits, batteries, and opens with one rotation.
        await _tick(session_maker, _ROUND * _EPOCHS + 1)
        assert await _pass_batteries(client) == 1
        await _tick(session_maker, 11 * _EPOCHS)
        [opened] = [s for s in await _seasons(session_maker) if s.season_index == 11]
        assert opened.status == "open" and opened.closes_at_round == 12
        assert queued == [opened.id]
        async with session_maker() as session:
            window = await dueling_season_window(session, 16)
        assert window is not None and window.current == opened.id

        # Season 12's batteries pass on the same generators. Nothing else
        # changed, so its boundary extends season 11: no rotation, no new
        # season, the score window does not move and nothing reveals.
        assert await _pass_batteries(client) == 1
        notes = await _tick(session_maker, 12 * _EPOCHS)
        assert any("season 11 v16: extended to round 13 (idle" in n for n in notes)
        seasons = {s.season_index: s for s in await _seasons(session_maker)}
        assert seasons[11].status == "open" and seasons[11].closes_at_round == 13
        assert seasons[12].status == "void" and seasons[12].opened_at is None
        assert seasons[13].status == "committed"
        extensions = (seasons[11].detail or {})["idle_extensions"]
        assert extensions["count"] == 1
        assert extensions["recent"][0]["at_round"] == 12
        assert queued == [opened.id]
        async with session_maker() as session:
            window = await dueling_season_window(session, 16)
            assert window is not None
            assert (window.current, window.previous) == (opened.id, None)
            # Present since before the extension: still owes the duel seeds.
            assert not await season_duel_entrant_excluded(
                session, bench_version=16, member_agent_id=incumbent
            )
        # Idle again at round 13 even though the board reordered the same
        # cohort: membership, not rank order, decides. Extended once more.
        # Had season 11 closed at round 12 it would reveal at epoch 48 + 6;
        # extended, it stays private.
        board.reverse()
        assert await _pass_batteries(client) == 1
        notes = await _tick(session_maker, 13 * _EPOCHS)
        assert any("season 11 v16: extended to round 14" in n for n in notes)
        await _tick(session_maker, 12 * _EPOCHS + 6)
        [still] = [s for s in await _seasons(session_maker) if s.season_index == 11]
        assert still.status == "open" and still.revealed_at is None
        assert still.reveal_at_epoch is None
        assert (still.detail or {})["idle_extensions"]["count"] == 2
        assert queued == [opened.id]
        view = (
            await client.get(
                f"/api/v1/admin/generator-competition/dueling/seasons/{opened.id}",
                headers=_ADMIN,
            )
        ).json()
        assert view["detail"]["idle_extensions"]["count"] == 2

        # A new eligible upload makes the next boundary rotate: season 11
        # closes, its privacy window counts from the extended close, and
        # season 14 opens with a rotation.
        entrant = await _seed_agent(session_maker, 2)
        async with session_maker() as session:
            # Uploaded after the first extension: no duel seeds this season,
            # and no catch-up priority either (the batch form the catch-up
            # planner reads).
            assert await season_duel_entrant_excluded(
                session, bench_version=16, member_agent_id=entrant
            )
            assert await season_duel_excluded_entrants(
                session, bench_version=16, agent_ids=[incumbent, entrant]
            ) == frozenset({entrant})
        assert await _pass_batteries(client) == 1
        notes = await _tick(session_maker, 14 * _EPOCHS)
        seasons = {s.season_index: s for s in await _seasons(session_maker)}
        assert seasons[11].status == "closed", notes
        assert seasons[11].reveal_at_epoch == 14 * _EPOCHS + 6
        assert seasons[14].status == "open"
        assert queued == [opened.id, seasons[14].id]
        async with session_maker() as session:
            window = await dueling_season_window(session, 16)
            assert window is not None
            assert (window.current, window.previous) == (seasons[14].id, opened.id)
            # The new season was never extended: nobody is excluded.
            assert not await season_duel_entrant_excluded(
                session, bench_version=16, member_agent_id=entrant
            )
        await _tick(session_maker, 14 * _EPOCHS + 5)
        assert (
            next(
                s for s in await _seasons(session_maker) if s.season_index == 11
            ).status
            == "closed"
        )
        await _tick(session_maker, 14 * _EPOCHS + 6)
        assert (
            next(
                s for s in await _seasons(session_maker) if s.season_index == 11
            ).status
            == "revealed"
        )


def test_first_extension_time_is_always_timezone_aware() -> None:
    """Compared with Agent.created_at (TIMESTAMPTZ): never naive."""
    from types import SimpleNamespace
    from typing import cast

    from ditto.api_server.dueling_seasons import season_first_extended_at

    def season(first: object) -> Any:
        return SimpleNamespace(detail={"idle_extensions": {"first_extended_at": first}})

    aware = season_first_extended_at(season("2026-11-04T06:00:00+00:00"))
    naive = season_first_extended_at(season("2026-11-04T06:00:00"))
    assert aware == naive == datetime(2026, 11, 4, 6, tzinfo=UTC)
    assert aware is not None and aware.tzinfo is not None
    assert naive is not None and naive.tzinfo is not None
    assert season_first_extended_at(None) is None
    assert season_first_extended_at(cast(Any, SimpleNamespace(detail=None))) is None
    assert season_first_extended_at(season(None)) is None


class TestDuelingAdmin:
    async def test_reads_hide_the_secret_and_rotation_is_audited(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _install(app, session_maker)
        await _open_lane(client, epochs_per_round=_EPOCHS, dueling_enabled=True)
        _active(monkeypatch, 16)
        default = await _generator(
            session_maker,
            hotkey=_DEFAULT_KEY,
            owner="public-default",
            salt="default",
            public_default=True,
        )
        season_id = await _open_season(session_maker, default, season_index=20)
        agent_id = await _seed_agent(session_maker, 1)
        async with session_maker() as session, session.begin():
            session.add(
                Score(
                    agent_id=agent_id,
                    validator_hotkey=_MINER_KEY,
                    bench_version=16,
                    run_id="run-1",
                    seed=3,
                    composite=0.5,
                    tool_mean=0.5,
                    memory_mean=0.5,
                    median_ms=10,
                    n=350,
                    generated_at=datetime.now(UTC),
                    dueling_season_id=season_id,
                    dueling={
                        "columns": [
                            {
                                "column_id": f"c{i}",
                                "n": 35,
                                "sum": 7.0 + i,
                                "sum_sq": 7.0,
                            }
                            for i in range(5)
                        ]
                    },
                )
            )
            session.add(
                DuelingSlicePreparation(
                    id=uuid4(),
                    season_id=season_id,
                    run_seed=4,
                    status="pending",
                    attempts=0,
                )
            )
        base = "/api/v1/admin/generator-competition/dueling"
        assert (await client.get(f"{base}/seasons")).status_code == 401
        board = (await client.get(f"{base}/seasons", headers=_ADMIN)).json()
        assert board["target"]["bench_version"] == 16
        [current] = board["current"]
        assert current["id"] == str(season_id)
        assert current["secret_hex"] is None and current["season_seed"] is None
        means = {m["column_id"]: m for m in current["column_means"]}
        assert means["c0"]["mean"] == pytest.approx(0.2)
        assert means["c0"]["below_floor"] is False and means["c0"]["scores"] == 1
        assert current["slices"] == {"pending": 1}
        slices = (await client.get(f"{base}/slices", headers=_ADMIN)).json()
        assert slices["counts"] == {"pending": 1}
        assert slices["slices"][0]["season_index"] == 20

        rotate = {"reason": "pinned generator was banned", "confirmation": "ROTATE"}
        wrong = await client.post(f"{base}/rotate", headers=_ADMIN, json=rotate)
        assert wrong.status_code == 409 and "ROTATE DUELING SEASON" in wrong.text
        rotate["confirmation"] = "ROTATE DUELING SEASON"
        ok = await client.post(f"{base}/rotate", headers=_ADMIN, json=rotate)
        assert ok.status_code == 200, ok.text
        assert ok.json()["rotation_reason"] == "pinned generator was banned"
        again = await client.post(f"{base}/rotate", headers=_ADMIN, json=rotate)
        assert again.status_code == 409

        # The next tick moves its close to the next round boundary.
        notes = await _tick(session_maker, 21 * _EPOCHS + 1)
        assert any("rotation closes it at round 22" in note for note in notes)
        # Escalating to immediate closes it on the next tick.
        now_body = {**rotate, "immediate": True}
        assert (
            await client.post(f"{base}/rotate", headers=_ADMIN, json=now_body)
        ).status_code == 200
        await _tick(session_maker, 21 * _EPOCHS + 2)
        detail = (
            await client.get(f"{base}/seasons/{season_id}", headers=_ADMIN)
        ).json()
        assert detail["status"] == "closed"
        assert detail["detail"]["close_reason"].startswith("rotated immediately")
        await _tick(session_maker, 21 * _EPOCHS + 2 + 6)
        revealed = (
            await client.get(f"{base}/seasons/{season_id}", headers=_ADMIN)
        ).json()
        assert revealed["status"] == "revealed"
        assert revealed["secret_hex"] == ("02" * 32)
        assert revealed["season_seed"] == season_seed(20, b"\x02" * 32, _BLOCK)


def _report(season_id: UUID, sha: str) -> dict[str, Any]:
    return {
        "dueling": {
            "season_id": str(season_id),
            "season_index": 5,
            "slice_sha256": sha,
            "owner_key": "coldkey:a",
            "datagen_raw": 0.8,
            "datagen_gate": 1.0,
            "column_weight": 0.1,
            "columns": [
                {
                    "column_id": f"c{i}",
                    "owner_key": "",
                    "n": 35,
                    "sum": 20.0,
                    "sum_sq": 14.0,
                }
                for i in range(5)
            ],
            "composite_stderr": 0.01,
        }
    }


class TestDuelingLease:
    async def test_lease_reserves_then_serves_and_keeps_pinned_bytes(
        self,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        default = await _generator(
            session_maker,
            hotkey=_DEFAULT_KEY,
            owner="public-default",
            salt="default",
            public_default=True,
        )
        now = datetime.now(UTC)
        # No season: refused, nothing reserved.
        with pytest.raises(DuelingSliceUnavailable) as none:
            await resolve_dueling_slice(
                session_maker,
                bench_version=16,
                run_seed=7,
                pinned_season_id=None,
                pinned_slice_sha256=None,
                now=now,
            )
        assert "no dueling season" in none.value.detail
        season_id = await _open_season(session_maker, default)
        # Two concurrent leases of one seed share one preparation.
        for _ in range(2):
            with pytest.raises(DuelingSliceUnavailable) as pending:
                await resolve_dueling_slice(
                    session_maker,
                    bench_version=16,
                    run_seed=7,
                    pinned_season_id=None,
                    pinned_slice_sha256=None,
                    now=now,
                )
            assert pending.value.detail == "dueling slice preparation pending"
        async with session_maker() as session, session.begin():
            [row] = list(await session.scalars(select(DuelingSlicePreparation)))
            raw = b'{"slice":1}'
            row.status = "ready"
            row.slice_bytes = raw
            row.slice_sha256 = hashlib.sha256(raw).hexdigest()
        served = await resolve_dueling_slice(
            session_maker,
            bench_version=16,
            run_seed=7,
            pinned_season_id=None,
            pinned_slice_sha256=None,
            now=now,
        )
        assert served.season_id == season_id and served.slice_bytes == raw
        assert "slice" not in repr(served).replace("DuelingLeaseSlice", "")
        # The season closes; a re-lease of the pinned seed keeps its bytes.
        async with session_maker() as session, session.begin():
            season = await session.get(DuelingSeason, season_id)
            assert season is not None
            season.status = "closed"
        again = await resolve_dueling_slice(
            session_maker,
            bench_version=16,
            run_seed=7,
            pinned_season_id=season_id,
            pinned_slice_sha256=served.slice_sha256,
            now=now,
        )
        assert again == served
        # Pinned bytes that are no longer servable refuse the lease rather
        # than serving another season's slice for the same seed.
        async with session_maker() as session, session.begin():
            [row] = list(await session.scalars(select(DuelingSlicePreparation)))
            row.slice_bytes = None
            row.bytes_pruned_at = now
        with pytest.raises(DuelingSliceUnavailable) as pruned:
            await resolve_dueling_slice(
                session_maker,
                bench_version=16,
                run_seed=7,
                pinned_season_id=season_id,
                pinned_slice_sha256=served.slice_sha256,
                now=now,
            )
        assert "no longer servable" in pruned.value.detail
        # A later retest on the same ticket row (a new seed, the old pin)
        # resolves through the open season instead of the pin.
        async with session_maker() as session, session.begin():
            season = await session.get(DuelingSeason, season_id)
            assert season is not None
            season.status = "open"
        with pytest.raises(DuelingSliceUnavailable) as new_seed:
            await resolve_dueling_slice(
                session_maker,
                bench_version=16,
                run_seed=8,
                pinned_season_id=season_id,
                pinned_slice_sha256=served.slice_sha256,
                now=now,
            )
        assert new_seed.value.detail == "dueling slice preparation pending"
        with pytest.raises(DuelingSliceUnavailable) as still_new:
            await resolve_dueling_slice(
                session_maker,
                bench_version=16,
                run_seed=8,
                pinned_season_id=season_id,
                pinned_slice_sha256=served.slice_sha256,
                now=now,
            )
        assert still_new.value.detail == "dueling slice preparation pending"

    def test_score_evidence_is_bound_to_the_lease(self) -> None:
        season_id = uuid4()
        sha = "ab" * 32
        assert dueling_score_evidence(
            None, bench_version=15, season_id=None, slice_sha256=None, owner_key=None
        ) == (None, None)
        stored_season, stored = dueling_score_evidence(
            _report(season_id, sha),
            bench_version=16,
            season_id=season_id,
            slice_sha256=sha,
            owner_key="coldkey:a",
        )
        assert stored_season == season_id and stored is not None
        assert stored["slice_sha256"] == sha
        with pytest.raises(DuelingEvidenceRejected, match="owner_key"):
            dueling_score_evidence(
                _report(season_id, sha),
                bench_version=16,
                season_id=season_id,
                slice_sha256=sha,
                owner_key="coldkey:other",
            )
        for details, season, digest in (
            ({}, season_id, sha),
            (_report(uuid4(), sha), season_id, sha),
            (_report(season_id, sha), season_id, "cd" * 32),
            ({"dueling": {"season_id": "x"}}, season_id, sha),
        ):
            with pytest.raises(DuelingEvidenceRejected):
                dueling_score_evidence(
                    details,
                    bench_version=16,
                    season_id=season,
                    slice_sha256=digest,
                    owner_key="coldkey:a",
                )

    def test_score_evidence_is_weighted_for_the_ticket_version(self) -> None:
        """Bench v19 stores its 0.15 weight and datagen qualifier; a block
        weighted for another version than the ticket's is refused."""
        season_id = uuid4()
        sha = "ab" * 32
        v16 = _report(season_id, sha)
        v19 = {
            "dueling": {
                **v16["dueling"],
                "datagen_raw": 0.6,
                "column_weight": 0.15,
                "datagen_qualifier": 0.6 / 0.8,
            }
        }
        _, stored = dueling_score_evidence(
            v19,
            bench_version=19,
            season_id=season_id,
            slice_sha256=sha,
            owner_key="coldkey:a",
        )
        assert stored is not None
        assert stored["column_weight"] == 0.15
        assert stored["datagen_qualifier"] == 0.6 / 0.8
        # A v18 row stores no qualifier key at all: its bytes are unchanged.
        _, legacy = dueling_score_evidence(
            v16,
            bench_version=18,
            season_id=season_id,
            slice_sha256=sha,
            owner_key="coldkey:a",
        )
        assert legacy is not None and "datagen_qualifier" not in legacy
        for details, version in ((v16, 19), (v19, 18)):
            with pytest.raises(DuelingEvidenceRejected, match="weighting"):
                dueling_score_evidence(
                    details,
                    bench_version=version,
                    season_id=season_id,
                    slice_sha256=sha,
                    owner_key="coldkey:a",
                )


class TestShadowCanarySeasons:
    async def test_a_canary_version_gets_shadow_seasons_and_slices(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """With 16 neither active nor rolling out, an operator-named shadow
        version commits and opens shadow seasons, so a canary lease at 16 can
        get a slice before start_benchmark_rollout."""
        import ditto.api_server.endpoints.admin_generator_competition as admin_mod

        _install(app, session_maker)
        _active(monkeypatch, 15)
        current = (await client.get(_SETTINGS_URL, headers=_ADMIN)).json()
        body = {
            "expected_revision": current["effective"]["revision"],
            "settings": _settings(
                epochs_per_round=_EPOCHS,
                dueling_enabled=True,
                dueling_shadow_bench_version=99,
            ),
            "reason": "shadow dueling seasons for the v16 canary",
            "confirmation": generator_settings_confirmation("shadow"),
        }
        refused = await client.post(_SETTINGS_URL, headers=_ADMIN, json=body)
        assert refused.status_code == 422
        assert "not a shipped bench contract" in refused.text
        monkeypatch.setattr(admin_mod, "benchmark_contract", lambda version: version)
        body["settings"] = {**body["settings"], "dueling_shadow_bench_version": 16}
        ok = await client.post(_SETTINGS_URL, headers=_ADMIN, json=body)
        assert ok.status_code == 200, ok.text

        default = await _generator(
            session_maker,
            hotkey=_DEFAULT_KEY,
            owner="public-default",
            salt="default",
            public_default=True,
        )
        miner = await _generator(
            session_maker, hotkey=_MINER_KEY, owner="coldkey:a", salt="a"
        )
        await _scored_round(session_maker, [(miner, 0.4, 0.1)])

        notes = await _tick(session_maker, _ROUND * _EPOCHS + 1)
        assert any("season 11 v16: committed (shadow)" in n for n in notes)
        work = (await client.get(_WORK, headers=_SCORER, params=_POLL)).json()["work"]
        assert work["kind"] == "battery" and work["bench_version"] == 16
        posted = await client.post(
            "/api/v1/generator-scorer/dueling-battery",
            headers=_SCORER,
            json={
                "lease_id": work["lease_id"],
                "season_id": work["season_id"],
                "scorer_version": "challenge-scorer/9",
                "candidates": [
                    {
                        "submission_id": c["submission_id"],
                        "ok": True,
                        "grading_bench_version": 15,
                    }
                    for c in work["candidates"]
                ],
            },
        )
        assert posted.status_code == 200, posted.text
        await _tick(session_maker, 11 * _EPOCHS)
        [opened] = [s for s in await _seasons(session_maker) if s.status == "open"]
        assert (opened.season_index, opened.shadow) == (11, True)
        assert str(default.submission_id) in {
            c["submission_id"] for c in opened.columns or ()
        }

        now = datetime.now(UTC)
        with pytest.raises(DuelingSliceUnavailable):
            await resolve_dueling_slice(
                session_maker,
                bench_version=16,
                run_seed=42,
                pinned_season_id=None,
                pinned_slice_sha256=None,
                now=now,
            )
        async with session_maker() as session, session.begin():
            [row] = list(await session.scalars(select(DuelingSlicePreparation)))
            raw = b'{"canary":1}'
            row.status = "ready"
            row.slice_bytes = raw
            row.slice_sha256 = hashlib.sha256(raw).hexdigest()
        served = await resolve_dueling_slice(
            session_maker,
            bench_version=16,
            run_seed=42,
            pinned_season_id=None,
            pinned_slice_sha256=None,
            now=now,
        )
        assert served.season_id == opened.id and served.slice_bytes == raw

        # Clearing the shadow version closes the season on the next tick.
        body["expected_revision"] = ok.json()["revision"]
        body["settings"] = {**body["settings"], "dueling_shadow_bench_version": None}
        assert (
            await client.post(_SETTINGS_URL, headers=_ADMIN, json=body)
        ).status_code == 200
        await _tick(session_maker, 11 * _EPOCHS + 1)
        closed = next(s for s in await _seasons(session_maker) if s.id == opened.id)
        assert closed.status == "closed"


class TestDuelingSliceRetry:
    async def test_retry_requeues_one_failed_preparation_behind_its_guards(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _install(app, session_maker)
        await _open_lane(client, epochs_per_round=_EPOCHS, dueling_enabled=True)
        _active(monkeypatch, 16)
        default = await _generator(
            session_maker,
            hotkey=_DEFAULT_KEY,
            owner="public-default",
            salt="default",
            public_default=True,
        )
        season_id = await _open_season(session_maker, default)
        prep_id, refused_id, leased_id = uuid4(), uuid4(), uuid4()
        lease_expiry = datetime.now(UTC) + timedelta(minutes=8)
        async with session_maker() as session, session.begin():
            for pid, seed, error, requested_by in (
                (prep_id, 7, "c0: build failed", "season_duel"),
                (
                    refused_id,
                    8,
                    "infra: unsupported_request: tree digest mismatch",
                    "lease_priority",
                ),
            ):
                session.add(
                    DuelingSlicePreparation(
                        id=pid,
                        season_id=season_id,
                        run_seed=seed,
                        status="failed",
                        attempts=3,
                        requested_by=requested_by,
                        error=error,
                        failed_at=datetime.now(UTC),
                    )
                )
            session.add(
                DuelingSlicePreparation(
                    id=leased_id,
                    season_id=season_id,
                    run_seed=9,
                    status="leased",
                    attempts=1,
                    requested_by="lease_priority",
                    lease_id=uuid4(),
                    lease_expires_at=lease_expiry,
                    first_leased_at=datetime.now(UTC) - timedelta(minutes=2),
                )
            )
        base = "/api/v1/admin/generator-competition/dueling/slices"
        listing = (await client.get(base, headers=_ADMIN)).json()["slices"]
        views = {view["id"]: view for view in listing}
        assert views[str(prep_id)]["retryable"] is True
        assert views[str(prep_id)]["requested_by"] == "season_duel"
        assert views[str(prep_id)]["lease_expires_at"] is None
        assert views[str(refused_id)]["retryable"] is False
        assert views[str(refused_id)]["requested_by"] == "lease_priority"
        assert views[str(leased_id)]["requested_by"] == "lease_priority"
        assert views[str(leased_id)]["lease_expires_at"] is not None
        assert "rotate the season" in views[str(refused_id)]["retry_refusal"]
        assert (
            await client.get(
                base, headers=_ADMIN, params={"preparation_id": str(prep_id)}
            )
        ).json()["slices"][0]["error"] == "c0: build failed"

        def body(pid: UUID, error: str, **extra: Any) -> dict[str, Any]:
            return {
                "expected_status": "failed",
                "expected_error": error,
                "reason": "builder host was replaced",
                "confirmation": f"RETRY DUELING SLICE {pid}",
                **extra,
            }

        url = f"{base}/{prep_id}/retry"
        good = body(prep_id, "c0: build failed")
        assert (
            await client.post(url, headers=_ADMIN, json={**good, "confirmation": "x"})
        ).status_code == 409
        assert (
            await client.post(url, headers=_ADMIN, json={**good, "reason": "short"})
        ).status_code == 422
        stale = await client.post(
            url, headers=_ADMIN, json={**good, "expected_error": "something else"}
        )
        assert stale.status_code == 409 and "re-read" in stale.text
        refused_url = f"{base}/{refused_id}/retry"
        refused_body = body(
            refused_id, "infra: unsupported_request: tree digest mismatch"
        )
        unsupported = await client.post(refused_url, headers=_ADMIN, json=refused_body)
        assert unsupported.status_code == 409 and "rotate" in unsupported.text

        ok = await client.post(url, headers=_ADMIN, json=good)
        assert ok.status_code == 200, ok.text
        view = ok.json()
        assert (view["status"], view["error"], view["attempts"]) == ("pending", None, 3)
        assert view["requested_by"] == "season_duel"
        assert view["lease_expires_at"] is None
        assert view["retries"] == 1 and view["last_retry_reason"] == good["reason"]
        again = await client.post(url, headers=_ADMIN, json=good)
        assert again.status_code == 409  # no longer failed
        async with session_maker() as session:
            action = await session.scalar(
                select(GeneratorOperatorAction).where(
                    GeneratorOperatorAction.subject == f"dueling_slice:{prep_id}"
                )
            )
            assert action is not None
            assert action.action == "retry_dueling_slice_preparation"
            assert (action.detail or {})["previous_error"] == "c0: build failed"

        # The re-queued preparation leases again (its attempt cap restarted)
        # and pins a slice.
        work = (await client.get(_WORK, headers=_SCORER, params=_POLL)).json()["work"]
        assert work["kind"] == "slice" and work["preparation_id"] == str(prep_id)
        raw = _slice_bytes(work)
        ready = await client.post(
            "/api/v1/generator-scorer/dueling-slice",
            headers=_SCORER,
            json=_slice_post(work, raw),
        )
        assert ready.status_code == 200 and ready.json()["status"] == "ready"

        # force retries the scorer-refused one, recorded; a closed season's
        # slices are never retried.
        forced = await client.post(
            refused_url, headers=_ADMIN, json={**refused_body, "force": True}
        )
        assert forced.status_code == 200, forced.text
        async with session_maker() as session, session.begin():
            row = await session.get(DuelingSlicePreparation, refused_id)
            assert row is not None
            row.status, row.error = "failed", "c1: build failed"
            row.failed_at = datetime.now(UTC)
            season = await session.get(DuelingSeason, season_id)
            assert season is not None
            season.status = "closed"
        closed = await client.post(
            refused_url, headers=_ADMIN, json=body(refused_id, "c1: build failed")
        )
        assert closed.status_code == 409 and "season is closed" in closed.text


async def _season_sequence(
    maker: async_sessionmaker[AsyncSession], default: GeneratorSubmission
) -> list[UUID]:
    """Three v16 seasons: two closed, then the open one (last)."""
    ids: list[UUID] = []
    for index in (30, 31, 32):
        season_id = await _open_season(maker, default, season_index=index)
        ids.append(season_id)
        if index != 32:
            async with maker() as session, session.begin():
                season = await session.get(DuelingSeason, season_id)
                assert season is not None
                season.status = "closed"
    return ids


def _v16_score(
    agent_id: UUID, validator: str, season_id: UUID, *, composite: float
) -> Score:
    return Score(
        agent_id=agent_id,
        validator_hotkey=validator,
        bench_version=16,
        run_id=f"run-{validator}",
        seed=3,
        composite=composite,
        tool_mean=composite,
        memory_mean=composite,
        median_ms=10,
        n=350,
        generated_at=datetime.now(UTC),
        dueling_season_id=season_id,
        dueling={"columns": []},
    )


class TestDuelingSeasonRotation:
    async def test_rotation_requeues_the_cohort_and_old_seasons_expire(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _install(app, session_maker)
        default = await _generator(
            session_maker,
            hotkey=_DEFAULT_KEY,
            owner="public-default",
            salt="default",
            public_default=True,
        )
        expired, provisional, current = await _season_sequence(session_maker, default)
        agent_id = await _seed_agent(session_maker, 1)
        validators = {"5RotV1": expired, "5RotV2": provisional, "5RotV3": current}
        now = datetime.now(UTC)
        async with session_maker() as session, session.begin():
            for validator, season_id in validators.items():
                session.add(_v16_score(agent_id, validator, season_id, composite=0.6))
                session.add(
                    ValidatorTicket(
                        agent_id=agent_id,
                        validator_hotkey=validator,
                        bench_version=16,
                        slot_id="slot-0",
                        status=TicketStatus.SCORED,
                        purpose=TicketPurpose.CANONICAL_QUORUM,
                        purpose_revision=1,
                        issued_at=now,
                        deadline=now + timedelta(minutes=90),
                        attempt_count=1,
                        manual_retry_grants=0,
                        infra_retry_grants=0,
                        dueling_season_id=season_id,
                        slice_sha256="ab" * 32,
                    )
                )

        # The window is the open season plus the one before; the oldest
        # season's score no longer counts anywhere the window is read.
        async with session_maker() as session:
            window = await dueling_season_window(session, 16)
            assert window is not None
            assert (window.current, window.previous) == (current, provisional)
            assert await dueling_season_window(session, 15) is None
            counted = await session.scalar(
                select(func.count())
                .select_from(Score)
                .where(
                    await season_scope_predicate(
                        session,
                        version_column=Score.bench_version,
                        season_column=Score.dueling_season_id,
                        bench_versions=(16,),
                    )
                )
            )
            assert counted == 2

        # Season open queues the cohort's out-of-season scores, champion first.
        async def _cohort(*_args: Any) -> tuple[list[UUID], str]:
            return [agent_id], "continual_cohort"

        monkeypatch.setattr(dueling_mod, "_rotation_cohort", _cohort)
        async with session_maker() as session, session.begin():
            season = await session.get(DuelingSeason, current)
            assert season is not None
            rotation = await dueling_mod.queue_rotation_retests(
                session, season, now=now
            )
        assert rotation["queued"] == 2 and rotation["already_current"] == 1
        async with session_maker() as session, session.begin():
            again = await queue_dueling_rotation_retests(
                session, season_id=current, bench_version=16, cohort=[agent_id], now=now
            )
        assert again["queued"] == 0  # idempotent per season

        # A free slot promotes it and drops the old season's slice pin, so
        # the lease takes the open season's slice.
        async with session_maker() as session, session.begin():
            ticket = await activate_next_score_retest(
                session,
                validator_hotkey="5RotV1",
                now=now,
                supports_version=lambda version: version == 16,
                required_basis=DUELING_ROTATION_RETEST_BASIS,
                allow_parallel_ordinary=True,
                allow_parallel_contract_retests=True,
            )
            assert ticket is not None and ticket.status == TicketStatus.ISSUED
            assert ticket.dueling_season_id is None and ticket.slice_sha256 is None

        view = (
            await client.get(
                f"/api/v1/admin/generator-competition/dueling/seasons/{current}",
                headers=_ADMIN,
            )
        ).json()["rotation"]
        assert view["standing"] == "current" and view["source"] == "continual_cohort"
        assert (view["pending"], view["running"], view["closed"]) == (1, 1, 0)
        assert view["cohort_scores_in_season"] == 1
        assert view["cohort_quorum_in_season"] == 0

    async def test_a_lapsed_continual_lease_does_not_close_the_rotation(
        self,
        app: FastAPI,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """SN-497 (logan v17): the continual lane leases the same row as the
        accepted score. Its lapsed lease leaves the row ``expired``; the
        queued rotation re-test used to close there ("accepted score ticket
        is no longer reusable"), stranding that validator's row in an older
        season and splitting the quorum. It now waits out the cooldown and
        then runs on the open season."""
        _install(app, session_maker)
        default = await _generator(
            session_maker,
            hotkey=_DEFAULT_KEY,
            owner="public-default",
            salt="default",
            public_default=True,
        )
        _expired, provisional, current = await _season_sequence(session_maker, default)
        agent_id = await _seed_agent(session_maker, 1)
        now = datetime.now(UTC)
        async with session_maker() as session, session.begin():
            for validator in ("5RotV1", "5RotV2", "5RotV3"):
                session.add(_v16_score(agent_id, validator, provisional, composite=0.8))
                lapsed = validator == "5RotV1"
                session.add(
                    ValidatorTicket(
                        agent_id=agent_id,
                        validator_hotkey=validator,
                        bench_version=16,
                        slot_id="slot-0",
                        status=TicketStatus.EXPIRED if lapsed else TicketStatus.SCORED,
                        purpose=(
                            TicketPurpose.CONTINUAL_RETEST
                            if lapsed
                            else TicketPurpose.CANONICAL_QUORUM
                        ),
                        purpose_revision=2 if lapsed else 1,
                        issued_at=now - timedelta(hours=3),
                        deadline=now - timedelta(minutes=5),
                        retry_after=now + timedelta(minutes=10) if lapsed else None,
                        attempt_count=2 if lapsed else 1,
                        manual_retry_grants=0,
                        infra_retry_grants=0,
                        dueling_season_id=provisional,
                        slice_sha256="ab" * 32,
                    )
                )

        async def _cohort(*_args: Any) -> tuple[list[UUID], str]:
            return [agent_id], "continual_cohort"

        monkeypatch.setattr(dueling_mod, "_rotation_cohort", _cohort)
        async with session_maker() as session, session.begin():
            season = await session.get(DuelingSeason, current)
            assert season is not None
            rotation = await dueling_mod.queue_rotation_retests(
                session, season, now=now
            )
        assert rotation["queued"] == 3

        async def _promote(at: datetime) -> ValidatorTicket | None:
            async with session_maker() as session, session.begin():
                return await activate_next_score_retest(
                    session,
                    validator_hotkey="5RotV1",
                    now=at,
                    supports_version=lambda version: version == 16,
                    required_basis=DUELING_ROTATION_RETEST_BASIS,
                    allow_parallel_ordinary=True,
                    allow_parallel_contract_retests=True,
                )

        async def _released() -> list[str]:
            async with session_maker() as session:
                return [
                    str(entry.payload.get("reason"))
                    for entry in await session.scalars(
                        select(ScoreAuditEntry).where(
                            ScoreAuditEntry.agent_id == agent_id,
                            ScoreAuditEntry.validator_hotkey == "5RotV1",
                            ScoreAuditEntry.event == "score_retest_released",
                        )
                    )
                ]

        # Inside the lapsed lease's cooldown: still queued, never closed.
        assert await _promote(now) is None
        assert await _released() == []
        # After it: the rotation takes the row onto the open season's slice.
        ticket = await _promote(now + timedelta(minutes=11))
        assert ticket is not None and ticket.status == TicketStatus.ISSUED
        assert ticket.purpose == TicketPurpose.CANONICAL_QUORUM
        assert ticket.dueling_season_id is None and ticket.slice_sha256 is None
        assert await _released() == []

    async def test_reign_anchors_restart_per_season(
        self, session_maker: async_sessionmaker[AsyncSession]
    ) -> None:
        default = await _generator(
            session_maker,
            hotkey=_DEFAULT_KEY,
            owner="public-default",
            salt="default",
            public_default=True,
        )
        champion = await _seed_agent(session_maker, 1)
        first = await _open_season(session_maker, default, season_index=40)
        block_hash = "0x" + "9d" * 32
        now = datetime.now(UTC)

        async def _pin(season_id: UUID) -> None:
            async with session_maker() as session, session.begin():
                for version in (15, 16):
                    key = NIL_SEASON_KEY if version == 15 else season_id
                    await resolve_reign_seed_anchor(
                        session,
                        champion_agent_id=champion,
                        bench_version=version,
                        ready_block=100,
                        now=now,
                        finalized_hashes={(champion, version, key): block_hash},
                    )

        await _pin(first)
        async with session_maker() as session, session.begin():
            season = await session.get(DuelingSeason, first)
            assert season is not None
            season.status = "closed"
        second = await _open_season(session_maker, default, season_index=41)
        await _pin(second)
        async with session_maker() as session:
            served = await list_reign_seed_anchors(
                session, bench_version=16, current_season_only=True
            )
            every = await list_reign_seed_anchors(session, bench_version=16)
            legacy = await list_reign_seed_anchors(
                session, bench_version=15, current_season_only=True
            )
        # The ledger serves only the open season's reign; binding a reported
        # seed still sees both; v15 keeps one nil-keyed anchor per reign.
        assert [a.season_key for a in served] == [second]
        assert {a.season_key for a in every} == {first, second}
        assert [a.season_key for a in legacy] == [NIL_SEASON_KEY]


class TestRolloutBlockingRotationOrder:
    """An open rollout's activation-blocking quorum work leases ahead of
    season rotation re-scores of members whose quorum already counts.

    Position 1 holds a complete in-window quorum (V1, V2, V3). Position 2
    blocks activation: its V1 score is from an expired season and it has
    never been scored by V3, so V3 is a distinct validator it still needs.
    """

    async def _seed(
        self,
        maker: async_sessionmaker[AsyncSession],
        *,
        rollout_status: str | None,
        v16_validators: tuple[str, ...] = ("5BlkV1", "5BlkV2", "5BlkV3"),
    ) -> tuple[UUID, UUID]:
        from ditto.tests.db.queries.test_benchmark_rollout import _heartbeat

        default = await _generator(
            maker,
            hotkey=_DEFAULT_KEY,
            owner="public-default",
            salt="default",
            public_default=True,
        )
        expired, provisional, current = await _season_sequence(maker, default)
        complete = await _seed_agent(maker, 1)
        blocking = await _seed_agent(maker, 2)
        now = datetime.now(UTC)
        rows = {
            complete: {"5BlkV1": provisional, "5BlkV2": provisional},
            blocking: {"5BlkV1": expired, "5BlkV2": provisional},
        }
        rows[complete]["5BlkV3"] = provisional
        async with maker() as session, session.begin():
            for validator in ("5BlkV1", "5BlkV2", "5BlkV3"):
                versions = list(range(7, 17 if validator in v16_validators else 16))
                session.add(
                    _heartbeat(validator, now, versions=versions, protocol_version=18)
                )
            for agent_id, scores in rows.items():
                for validator, season_id in scores.items():
                    session.add(
                        _v16_score(agent_id, validator, season_id, composite=0.6)
                    )
                    session.add(
                        ValidatorTicket(
                            agent_id=agent_id,
                            validator_hotkey=validator,
                            bench_version=16,
                            slot_id="slot-0",
                            status=TicketStatus.SCORED,
                            purpose=TicketPurpose.CANONICAL_QUORUM,
                            purpose_revision=1,
                            issued_at=now,
                            deadline=now + timedelta(minutes=90),
                            attempt_count=1,
                            manual_retry_grants=0,
                            infra_retry_grants=0,
                            dueling_season_id=season_id,
                            slice_sha256="ab" * 32,
                        )
                    )
            if rollout_status is not None:
                rollout_id = uuid4()
                session.add(
                    BenchmarkRollout(
                        rollout_id=rollout_id,
                        from_version=15,
                        desired_version=16,
                        status=rollout_status,
                        cohort_size=5,
                        rescore_cohort_target=5,
                        priority_cohort_target=5,
                        created_at=now - timedelta(hours=1),
                        activated_at=(now if rollout_status == "activated" else None),
                    )
                )
                await session.flush()
                for position, agent_id in enumerate((complete, blocking), start=1):
                    session.add(
                        BenchmarkRolloutMember(
                            rollout_id=rollout_id,
                            agent_id=agent_id,
                            position=position,
                            frozen_miner_hotkey=f"5PanelMiner{position}",
                            frozen_composite=0.6,
                        )
                    )
        # The shadow season's rotation: the frozen cohort in position order.
        async with maker() as session, session.begin():
            await queue_dueling_rotation_retests(
                session,
                season_id=current,
                bench_version=16,
                cohort=[complete, blocking],
                now=now,
            )
        return complete, blocking

    @staticmethod
    async def _promote(
        maker: async_sessionmaker[AsyncSession], validator: str, slot_id: str
    ) -> ValidatorTicket | None:
        async with maker() as session, session.begin():
            return await activate_next_score_retest(
                session,
                validator_hotkey=validator,
                now=datetime.now(UTC),
                supports_version=lambda version: version == 16,
                slot_id=slot_id,
                required_basis=DUELING_ROTATION_RETEST_BASIS,
                allow_parallel_ordinary=True,
                allow_parallel_contract_retests=True,
            )

    async def test_a_rescore_never_takes_the_blocking_members_third_validator(
        self, session_maker: async_sessionmaker[AsyncSession]
    ) -> None:
        complete, blocking = await self._seed(
            session_maker, rollout_status="collecting"
        )
        # V3 is the only validator left that can add the blocking member's
        # missing score; the complete member's re-score waits, still queued.
        assert await self._promote(session_maker, "5BlkV3", "slot-0") is None
        async with session_maker() as session:
            assert await score_retest_queue_positions(
                session, validator_hotkey="5BlkV3"
            ) == {complete: 1}

        # Once the blocking member's quorum lease is out on V3 the re-score
        # runs on the next free slot.
        now = datetime.now(UTC)
        async with session_maker() as session, session.begin():
            session.add(
                ValidatorTicket(
                    agent_id=blocking,
                    validator_hotkey="5BlkV3",
                    bench_version=16,
                    slot_id="slot-0",
                    status=TicketStatus.ISSUED,
                    purpose=TicketPurpose.CANONICAL_QUORUM,
                    purpose_revision=1,
                    issued_at=now,
                    deadline=now + timedelta(minutes=90),
                    attempt_count=1,
                    manual_retry_grants=0,
                    infra_retry_grants=0,
                )
            )
        ticket = await self._promote(session_maker, "5BlkV3", "slot-1")
        assert ticket is not None and ticket.agent_id == complete

    async def test_a_validator_that_cannot_serve_the_rollout_does_not_defer(
        self, session_maker: async_sessionmaker[AsyncSession]
    ) -> None:
        # V3's heartbeat no longer serves v16, so it cannot take the blocking
        # member's lease; a caller that can still run the re-score (operator
        # promotion) is not held behind work this validator cannot lease.
        complete, _blocking = await self._seed(
            session_maker,
            rollout_status="collecting",
            v16_validators=("5BlkV1", "5BlkV2"),
        )
        ticket = await self._promote(session_maker, "5BlkV3", "slot-0")
        assert ticket is not None and ticket.agent_id == complete

    async def test_blocking_quorum_rescores_order_before_complete_members(
        self, session_maker: async_sessionmaker[AsyncSession]
    ) -> None:
        complete, blocking = await self._seed(
            session_maker, rollout_status="collecting"
        )
        # On V1 the blocking member's row expired, so its rotation re-score
        # restores a quorum score and goes ahead of the champion-rank re-score.
        async with session_maker() as session:
            assert await score_retest_queue_positions(
                session, validator_hotkey="5BlkV1"
            ) == {blocking: 1, complete: 2}
        ticket = await self._promote(session_maker, "5BlkV1", "slot-0")
        assert ticket is not None and ticket.agent_id == blocking
        # V2 can add nothing for the blocking member (both rows count), so
        # rotation keeps its rank order there.
        ticket = await self._promote(session_maker, "5BlkV2", "slot-0")
        assert ticket is not None and ticket.agent_id == complete


class TestDuelingReveal:
    async def test_revealed_season_publishes_pins_slices_and_released_sources(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        _install(app, session_maker)
        default = await _generator(
            session_maker,
            hotkey=_DEFAULT_KEY,
            owner="public-default",
            salt="default",
            public_default=True,
        )
        miner = await _generator(
            session_maker, hotkey=_MINER_KEY, owner="coldkey:eve", salt="miner"
        )
        late = await _generator(
            session_maker, hotkey=_WEAK_KEY, owner="coldkey:ferdie", salt="late"
        )
        revealed = await _open_season(session_maker, default, season_index=50)
        current = None
        now = datetime.now(UTC)
        miner_pin = {
            "column_id": "c0",
            "submission_id": str(miner.submission_id),
            "miner_hotkey": miner.miner_hotkey,
            "owner_key": miner.owner_key,
            "tree_sha256": miner.tree_sha256,
            "source_sha256": miner.source_sha256,
            "grading_bench_version": 16,
            "public_default": False,
        }
        fallback = {
            "submission_id": str(default.submission_id),
            "miner_hotkey": default.miner_hotkey,
            "source_sha256": default.source_sha256,
            "tree_sha256": default.tree_sha256,
            "grading_bench_version": 15,
        }
        async with session_maker() as session, session.begin():
            season = await session.get(DuelingSeason, revealed)
            assert season is not None
            season.columns = [miner_pin, *(season.columns or [])[1:]]
            season.detail = {"fallback": fallback}
            season.status = "revealed"
            season.closed_at = now - timedelta(days=60)
            season.revealed_at = now - timedelta(hours=1)
            session.add(
                DuelingSlicePreparation(
                    id=uuid4(),
                    season_id=revealed,
                    run_seed=7,
                    status="ready",
                    attempts=1,
                    slice_sha256=hashlib.sha256(b"{}").hexdigest(),
                    slice_bytes=b"{}",
                    ready_at=now,
                    columns=[
                        {"column_id": "c0", "substituted": False},
                        {"column_id": "c1", "substituted": True},
                    ],
                )
            )
        # The miner's release row appeared while its season was open (the
        # notice clock: 48h after the row first existed).
        async with session_maker() as session, session.begin():
            await sync_generator_source_releases(session, now=now - timedelta(days=61))
        current = await _open_season(session_maker, default, season_index=51)
        async with session_maker() as session, session.begin():
            season = await session.get(DuelingSeason, current)
            assert season is not None
            season.columns = [
                {**miner_pin, "submission_id": str(late.submission_id)},
                *(season.columns or [])[1:],
            ]
            notes = await sync_generator_source_releases(session, now=now)
        assert notes == [f"generator {miner.submission_id}: source released (pinned)"]

        base = "/api/v1/public/dueling"
        # An unrevealed season is not public at all.
        assert (await client.get(f"{base}/seasons/{current}")).status_code == 404
        [season_view] = (await client.get(f"{base}/seasons")).json()["seasons"]
        assert season_view["id"] == str(revealed)
        # The (index, version) cursor keeps a tied index; the index alone skips it.
        tied = {"before_index": 50, "before_bench_version": 17}
        assert (
            len((await client.get(f"{base}/seasons", params=tied)).json()["seasons"])
            == 1
        )
        older = {"before_index": 50}
        assert (await client.get(f"{base}/seasons", params=older)).json()[
            "seasons"
        ] == []
        assert season_view["secret_hex"] == ("02" * 32)
        assert season_view["slices"] == 1
        assert season_view["pins"]["columns"][0]["submission_id"] == str(
            miner.submission_id
        )
        sources = {s["submission_id"]: s for s in season_view["sources"]}
        assert sources[str(miner.submission_id)]["available"] is True
        assert sources[str(default.submission_id)]["public_default"] is True

        page = (await client.get(f"{base}/seasons/{revealed}/slices")).json()
        [entry] = page["slices"]
        assert entry["run_seed"] == "7"
        filtered = await client.get(
            f"{base}/seasons/{revealed}/slices", params={"run_seed": "8"}
        )
        assert filtered.json()["total"] == 0
        # The late generator is pinned only by an open season: no public status.
        status = await client.get(f"{base}/generator-sources/{late.submission_id}")
        assert status.status_code == 404
        assert entry["slice_sha256"] == hashlib.sha256(b"{}").hexdigest()
        c0, c1 = entry["pins"]["columns"][:2]
        assert c0["substituted"] is False and c0["owner_key"] == "coldkey:eve"
        assert c1["substituted"] is True and c1["public_default"] is True
        assert c1["submission_id"] == str(default.submission_id)
        assert c1["owner_key"] == "" and c1["grading_bench_version"] == 15
        assert c1["slice_seed"] == slice_seed(
            season_seed(50, b"\x02" * 32, _BLOCK), 7, "c1"
        )

        archive = await client.get(
            f"{base}/generator-sources/{miner.submission_id}/archive"
        )
        assert archive.status_code == 200
        assert hashlib.sha256(archive.content).hexdigest() == miner.source_sha256
        # Pinned only by an open season: not public at all yet.
        held = await client.get(
            f"{base}/generator-sources/{late.submission_id}/archive"
        )
        assert held.status_code == 404
        unknown = await client.get(f"{base}/generator-sources/{uuid4()}/archive")
        assert unknown.status_code == 404

        board = (
            await client.get(
                "/api/v1/admin/generator-competition/dueling/source-releases",
                headers=_ADMIN,
            )
        ).json()
        assert board["counts"] == {"released": 1, "waiting_close": 1}

    async def test_slice_bytes_are_pruned_once_every_source_is_public(
        self,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        default = await _generator(
            session_maker,
            hotkey=_DEFAULT_KEY,
            owner="public-default",
            salt="default",
            public_default=True,
        )
        miner = await _generator(
            session_maker, hotkey=_MINER_KEY, owner="coldkey:eve", salt="miner"
        )
        season_id = await _open_season(session_maker, default, season_index=60)
        now = datetime.now(UTC)
        raw = b'{"slice":1}'
        prep_id = uuid4()
        async with session_maker() as session, session.begin():
            season = await session.get(DuelingSeason, season_id)
            assert season is not None
            season.columns = [
                {
                    **(season.columns or [])[0],
                    "submission_id": str(miner.submission_id),
                    "public_default": False,
                },
                *(season.columns or [])[1:],
            ]
            season.status = "revealed"
            season.closed_at = now - timedelta(days=30)
            season.revealed_at = now - timedelta(days=10)
            session.add(
                DuelingSlicePreparation(
                    id=prep_id,
                    season_id=season_id,
                    run_seed=9,
                    status="ready",
                    attempts=1,
                    slice_sha256=hashlib.sha256(raw).hexdigest(),
                    slice_bytes=raw,
                    ready_at=now,
                )
            )

        async def _prune(at: datetime) -> list[str]:
            async with session_maker() as session, session.begin():
                return await prune_released_slice_bytes(session, now=at)

        # The pinned miner source is not released: the bytes stay.
        assert await _prune(now) == []
        async with session_maker() as session, session.begin():
            # Its row appeared while the season was open (the notice clock).
            await sync_generator_source_releases(session, now=now - timedelta(days=31))
            await sync_generator_source_releases(session, now=now)
        # Released just now: still inside the score dispute window.
        assert await _prune(now) == []

        # A withholding policy keeps every byte: nobody else can regenerate.
        async def _withheld(*_args: Any, **_kwargs: Any) -> ArtifactReleasePolicy:
            return ArtifactReleasePolicy(
                disclosure=SourceDisclosure.NEVER, embargo_hours=48
            )

        with monkeypatch.context() as patch:
            patch.setattr(releases_mod, "artifact_release_policy", _withheld)
            assert await _prune(now + timedelta(days=8)) == []
        notes = await _prune(now + timedelta(days=8))
        assert notes == ["season 60 v16: pruned 1 slice(s); digests kept"]
        async with session_maker() as session:
            row = await session.get(DuelingSlicePreparation, prep_id)
            assert row is not None
            assert row.slice_bytes is None and row.bytes_pruned_at is not None
            assert row.slice_sha256 == hashlib.sha256(raw).hexdigest()

    def test_release_time_uses_first_season_close_and_reveal(self) -> None:
        t0 = datetime(2026, 12, 5, 11, 13, tzinfo=UTC)
        assert (
            release_time(first_closed_at=None, first_revealed_at=None, embargo_hours=48)
            is None
        )
        assert (
            release_time(first_closed_at=t0, first_revealed_at=None, embargo_hours=48)
            is None
        )
        assert (
            release_time(
                first_closed_at=None,
                first_revealed_at=t0 + timedelta(hours=7),
                embargo_hours=48,
            )
            is None
        )
        # Embargo dominates when embargo_hours > privacy window.
        assert release_time(
            first_closed_at=t0,
            first_revealed_at=t0 + timedelta(hours=7),
            embargo_hours=48,
        ) == t0 + timedelta(hours=48)
        # First reveal dominates when reveal is later than close + embargo.
        assert release_time(
            first_closed_at=t0,
            first_revealed_at=t0 + timedelta(hours=7),
            embargo_hours=0,
        ) == t0 + timedelta(hours=7)

    async def test_repinned_generator_releases_while_open_season_stays_private(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        """A top-5 generator re-pinned across consecutive seasons (with an open
        latest season whose ``last.revealed_at`` is ``None``) still transitions
        from ``embargoed`` to ``released`` on ``max(first.revealed_at,
        first.closed_at + embargo_hours)`` and becomes publicly downloadable
        without leaking the open season's secret or slices.
        """
        _install(app, session_maker)
        default = await _generator(
            session_maker,
            hotkey=_DEFAULT_KEY,
            owner="public-default",
            salt="default",
            public_default=True,
        )
        repinned = await _generator(
            session_maker, hotkey=_MINER_KEY, owner="coldkey:eve", salt="repinned"
        )
        waiting_reveal_gen = await _generator(
            session_maker,
            hotkey=_WEAK_KEY,
            owner="coldkey:ferdie",
            salt="waiting-reveal",
        )
        s1 = await _open_season(session_maker, default, season_index=70)
        now = datetime.now(UTC)
        # First season closed 20h ago and revealed 12h ago (still inside 48h embargo).
        s1_closed = now - timedelta(hours=20)
        s1_revealed = now - timedelta(hours=12)
        expected_release_at = s1_closed + timedelta(hours=48)

        def _pin(gen: GeneratorSubmission) -> dict[str, Any]:
            return {
                "column_id": "c0",
                "submission_id": str(gen.submission_id),
                "miner_hotkey": gen.miner_hotkey,
                "owner_key": gen.owner_key,
                "tree_sha256": gen.tree_sha256,
                "source_sha256": gen.source_sha256,
                "grading_bench_version": 16,
                "public_default": False,
            }

        async with session_maker() as session, session.begin():
            season1 = await session.get(DuelingSeason, s1)
            assert season1 is not None
            season1.columns = [_pin(repinned), *(season1.columns or [])[1:]]
            season1.status = "revealed"
            season1.closed_at = s1_closed
            season1.revealed_at = s1_revealed

        s2 = await _open_season(session_maker, default, season_index=71)
        async with session_maker() as session, session.begin():
            season2 = await session.get(DuelingSeason, s2)
            assert season2 is not None
            # Season 2 is closed (not yet revealed) and pins both generators.
            season2.columns = [
                _pin(repinned),
                {**_pin(waiting_reveal_gen), "column_id": "c1"},
                *(season2.columns or [])[2:],
            ]
            season2.status = "closed"
            season2.closed_at = now - timedelta(hours=2)
            season2.revealed_at = None

        s3 = await _open_season(session_maker, default, season_index=72)
        async with session_maker() as session, session.begin():
            season3 = await session.get(DuelingSeason, s3)
            assert season3 is not None
            # Season 3 is open and still pins both (last.revealed_at is None).
            season3.columns = [
                _pin(repinned),
                {**_pin(waiting_reveal_gen), "column_id": "c1"},
                *(season3.columns or [])[2:],
            ]
            season3.status = "open"
            season3.closed_at = None
            season3.revealed_at = None
            session.add(
                DuelingSlicePreparation(
                    id=uuid4(),
                    season_id=s3,
                    run_seed=42,
                    status="ready",
                    attempts=1,
                    slice_sha256=hashlib.sha256(b'{"open":1}').hexdigest(),
                    slice_bytes=b'{"open":1}',
                    ready_at=now,
                )
            )
            # The rows appeared before s1 closed (the notice clock).
            await sync_generator_source_releases(
                session, now=s1_closed - timedelta(hours=1)
            )
            notes = await sync_generator_source_releases(session, now=now)

        assert notes == []
        base = "/api/v1/public/dueling"

        # 1. Inside embargo (20h after s1 close, s3 still open):
        # Admin reports `embargoed` for repinned (NOT `waiting_reveal`), and
        # `waiting_reveal` for waiting_reveal_gen (first season s2 unrevealed).
        board = (
            await client.get(
                "/api/v1/admin/generator-competition/dueling/source-releases",
                headers=_ADMIN,
            )
        ).json()
        assert board["counts"] == {"embargoed": 1, "waiting_reveal": 1}
        by_id = {item["submission_id"]: item for item in board["items"]}
        rep_item = by_id[str(repinned.submission_id)]
        assert rep_item["status"] == "embargoed"
        assert rep_item["seasons"] == 3
        assert rep_item["first_season_id"] == str(s1)
        assert rep_item["last_season_id"] == str(s3)
        assert rep_item["first_revealed_at"] is not None
        assert rep_item["last_revealed_at"] is None
        assert rep_item["release_at"] is not None
        assert rep_item["released_at"] is None

        wr_item = by_id[str(waiting_reveal_gen.submission_id)]
        assert wr_item["status"] == "waiting_reveal"
        assert wr_item["first_revealed_at"] is None
        assert wr_item["last_revealed_at"] is None
        assert wr_item["release_at"] is None

        # Public status for repinned is visible; archive is 425 embargoed.
        pub_status = await client.get(
            f"{base}/generator-sources/{repinned.submission_id}"
        )
        assert pub_status.status_code == 200
        assert pub_status.json()["available"] is False
        assert pub_status.json()["release_at"] is not None
        pub_archive = await client.get(
            f"{base}/generator-sources/{repinned.submission_id}/archive"
        )
        assert pub_archive.status_code == 425
        assert "embargoed" in pub_archive.text

        # Unrevealed first-pin generator stays 404 on public endpoints.
        assert (
            await client.get(
                f"{base}/generator-sources/{waiting_reveal_gen.submission_id}"
            )
        ).status_code == 404
        assert (
            await client.get(
                f"{base}/generator-sources/{waiting_reveal_gen.submission_id}/archive"
            )
        ).status_code == 404

        # 2. Simulate pre-fix stuck production row (first season closed >76h ago
        # and revealed, still pinned in open s3, with stale release_at=None):
        # next tick must immediately release it even though s3 is still open!
        later = expected_release_at + timedelta(hours=1)
        async with session_maker() as session, session.begin():
            row = await session.get(GeneratorSourceRelease, repinned.submission_id)
            assert row is not None
            row.release_at = None
            row.released_at = None
            await session.flush()
            notes = await sync_generator_source_releases(session, now=later)

        assert notes == [
            f"generator {repinned.submission_id}: source released (pinned)"
        ]

        # Admin status is now `released`, even though last_revealed_at is still None.
        board_after = (
            await client.get(
                "/api/v1/admin/generator-competition/dueling/source-releases",
                headers=_ADMIN,
            )
        ).json()
        assert board_after["counts"] == {"released": 1, "waiting_reveal": 1}
        by_id_after = {item["submission_id"]: item for item in board_after["items"]}
        assert by_id_after[str(repinned.submission_id)]["status"] == "released"
        assert by_id_after[str(repinned.submission_id)]["last_revealed_at"] is None
        assert by_id_after[str(repinned.submission_id)]["released_at"] is not None

        # Public download serves the exact archive while s3 is STILL open.
        pub_status_after = await client.get(
            f"{base}/generator-sources/{repinned.submission_id}"
        )
        assert pub_status_after.status_code == 200
        assert pub_status_after.json()["available"] is True
        pub_archive_after = await client.get(
            f"{base}/generator-sources/{repinned.submission_id}/archive"
        )
        assert pub_archive_after.status_code == 200
        assert (
            hashlib.sha256(pub_archive_after.content).hexdigest()
            == repinned.source_sha256
        )

        # Open season s3 and closed season s2 stay strictly private.
        assert (await client.get(f"{base}/seasons/{s3}")).status_code == 404
        assert (await client.get(f"{base}/seasons/{s3}/slices")).status_code == 404
        assert (await client.get(f"{base}/seasons/{s2}")).status_code == 404
        listed = (await client.get(f"{base}/seasons")).json()["seasons"]
        assert [s["id"] for s in listed] == [str(s1)]

    def test_release_status_transitions_independent_of_last_revealed_at(self) -> None:
        now = datetime(2026, 12, 8, 12, 0, tzinfo=UTC)

        def _row(**overrides: Any) -> GeneratorSourceRelease:
            base: dict[str, Any] = {
                "submission_id": uuid4(),
                "miner_hotkey": _MINER_KEY,
                "owner_key": "coldkey:eve",
                "tree_sha256": "a" * 64,
                "source_sha256": "b" * 64,
                "bench_version": 19,
                "first_season_id": uuid4(),
                "last_season_id": uuid4(),
                "seasons": 5,
                "first_closed_at": now - timedelta(hours=72),
                "last_revealed_at": None,  # still pinned in an open season
                "embargo_hours": 48,
                "disclosure": SourceDisclosure.PUBLIC.value,
                "release_at": None,
                "released_at": None,
                "updated_at": now,
            }
            base.update(overrides)
            return GeneratorSourceRelease(**base)

        assert release_status(_row(first_closed_at=None), now=now) == "waiting_close"
        assert release_status(_row(release_at=None), now=now) == "waiting_reveal"
        assert (
            release_status(_row(release_at=now + timedelta(hours=6)), now=now)
            == "embargoed"
        )
        assert (
            release_status(_row(release_at=now - timedelta(hours=1)), now=now) == "due"
        )
        assert (
            release_status(
                _row(
                    release_at=now - timedelta(hours=1),
                    disclosure=SourceDisclosure.NEVER.value,
                ),
                now=now,
            )
            == "withheld"
        )
        assert (
            release_status(
                _row(
                    release_at=now - timedelta(hours=24),
                    released_at=now - timedelta(hours=23),
                ),
                now=now,
            )
            == "released"
        )

    async def test_slice_pruning_keeps_open_and_unaged_seasons(
        self,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        """Even when a re-pinned generator was released more than
        ``SLICE_SCORE_DISPUTE_WINDOW`` ago, pruning only drops bytes for seasons
        whose own ``status == 'revealed'`` and ``revealed_at <= cutoff``.
        """
        default = await _generator(
            session_maker,
            hotkey=_DEFAULT_KEY,
            owner="public-default",
            salt="default",
            public_default=True,
        )
        miner = await _generator(
            session_maker, hotkey=_MINER_KEY, owner="coldkey:eve", salt="miner"
        )
        now = datetime.now(UTC)
        prep_old, prep_recent, prep_closed, prep_open = (
            uuid4(),
            uuid4(),
            uuid4(),
            uuid4(),
        )
        raw = b'{"slice":1}'
        digest = hashlib.sha256(raw).hexdigest()

        for season_index, status, closed_at, revealed_at, prep_id in (
            (
                80,
                "revealed",
                now - timedelta(days=20),
                now - timedelta(days=19),
                prep_old,
            ),
            (
                81,
                "revealed",
                now - timedelta(days=3),
                now - timedelta(days=2),
                prep_recent,
            ),
            (
                82,
                "closed",
                now - timedelta(hours=2),
                None,
                prep_closed,
            ),
            (
                83,
                "open",
                None,
                None,
                prep_open,
            ),
        ):
            sid = await _open_season(session_maker, default, season_index=season_index)
            async with session_maker() as session, session.begin():
                season = await session.get(DuelingSeason, sid)
                assert season is not None
                season.columns = [
                    {
                        **(season.columns or [])[0],
                        "submission_id": str(miner.submission_id),
                        "public_default": False,
                    },
                    *(season.columns or [])[1:],
                ]
                season.status = status
                season.closed_at = closed_at
                season.revealed_at = revealed_at
                session.add(
                    DuelingSlicePreparation(
                        id=prep_id,
                        season_id=sid,
                        run_seed=9,
                        status="ready",
                        attempts=1,
                        slice_sha256=digest,
                        slice_bytes=raw,
                        ready_at=now,
                    )
                )
        async with session_maker() as session, session.begin():
            # Its row appeared while season 80 was open (the notice clock).
            await sync_generator_source_releases(session, now=now - timedelta(days=21))
            # Release the generator 10 days ago (past the 7-day dispute window).
            await sync_generator_source_releases(session, now=now - timedelta(days=10))
            notes = await prune_released_slice_bytes(session, now=now)

        assert notes == ["season 80 v16: pruned 1 slice(s); digests kept"]
        async with session_maker() as session:
            row_old = await session.get(DuelingSlicePreparation, prep_old)
            row_recent = await session.get(DuelingSlicePreparation, prep_recent)
            row_closed = await session.get(DuelingSlicePreparation, prep_closed)
            row_open = await session.get(DuelingSlicePreparation, prep_open)
            assert row_old is not None and row_old.slice_bytes is None
            assert row_recent is not None and row_recent.slice_bytes == raw
            assert row_closed is not None and row_closed.slice_bytes == raw
            assert row_open is not None and row_open.slice_bytes == raw


class TestSeasonSeededRotation:
    """Phase B2 (docs/title-duels.md): rotation re-scores on the duel seeds."""

    async def _board(
        self, maker: async_sessionmaker[AsyncSession], *, pin: bool = True
    ) -> tuple[UUID, UUID, list[str]]:
        """An open season, its anchor (pinned or waiting) and one member whose
        three quorum scores are queued for rotation. Returns
        ``(season_id, agent_id, validators)``."""
        default = await _generator(
            maker,
            hotkey=_DEFAULT_KEY,
            owner="public-default",
            salt="default",
            public_default=True,
        )
        previous = await _open_season(maker, default, season_index=60)
        async with maker() as session, session.begin():
            season = await session.get(DuelingSeason, previous)
            assert season is not None
            season.status = "closed"
        current = await _open_season(maker, default, season_index=61)
        agent_id = await _seed_agent(maker, 1)
        validators = ["5B2V1", "5B2V2", "5B2V3"]
        now = datetime.now(UTC)
        async with maker() as session, session.begin():
            season = await session.get(DuelingSeason, current)
            assert season is not None
            season.opened_at = now
            for validator in validators:
                session.add(_v16_score(agent_id, validator, previous, composite=0.6))
                session.add(
                    ValidatorTicket(
                        agent_id=agent_id,
                        validator_hotkey=validator,
                        bench_version=16,
                        slot_id="slot-0",
                        status=TicketStatus.SCORED,
                        purpose=TicketPurpose.CANONICAL_QUORUM,
                        purpose_revision=1,
                        issued_at=now,
                        deadline=now + timedelta(minutes=90),
                        attempt_count=1,
                        manual_retry_grants=0,
                        infra_retry_grants=0,
                        seed=3,
                        dueling_season_id=previous,
                        slice_sha256="ab" * 32,
                    )
                )
            await queue_dueling_rotation_retests(
                session, season_id=current, bench_version=16, cohort=[agent_id], now=now
            )
            await resolve_reign_seed_anchor(
                session,
                champion_agent_id=agent_id,
                bench_version=16,
                ready_block=100,
                now=now,
                finalized_hashes=(
                    {(agent_id, 16, current): "0x" + "5e" * 32} if pin else None
                ),
            )
        return current, agent_id, validators

    @staticmethod
    def _settings(**overrides: Any) -> Any:
        from ditto.api_models.continual_retest_settings import (
            ContinualRetestSettings,
        )

        fields: dict[str, Any] = {
            "retest_mode": "season_duel",
            "season_duel_rotation_seeds": True,
            **overrides,
        }
        return ContinualRetestSettings(**fields)

    async def test_each_quorum_validator_takes_its_own_duel_seed(
        self, session_maker: async_sessionmaker[AsyncSession]
    ) -> None:
        from ditto.api_server.crn import champion_anchored_seeds
        from ditto.api_server.rotation_duel_seeds import (
            assign_rotation_seed,
            season_seed_binding,
        )

        _season, agent_id, validators = await self._board(session_maker)
        duel = champion_anchored_seeds(
            agent_id, version=16, max_seeds=3, block_hash="0x" + "5e" * 32
        )
        assigned: list[int] = []
        for validator in validators:
            async with session_maker() as session, session.begin():
                ticket = await activate_next_score_retest(
                    session,
                    validator_hotkey=validator,
                    now=datetime.now(UTC),
                    supports_version=lambda version: version == 16,
                    required_basis=DUELING_ROTATION_RETEST_BASIS,
                    allow_parallel_ordinary=True,
                    allow_parallel_contract_retests=True,
                )
                assert ticket is not None
                seed = await assign_rotation_seed(
                    session, ticket, settings=self._settings(), protocol_version=35
                )
                assert seed is not None and ticket.seed == seed
                assert ticket.dataset_sha256 is None
                binding = await season_seed_binding(session, ticket)
                assert binding is not None
                assert binding.anchor_agent_id == agent_id
                assert duel[binding.seed_index] == seed
                assigned.append(seed)
        # The three rotation re-scores cover the season's three duel seeds.
        assert sorted(assigned) == sorted(duel)

    async def test_older_validators_and_the_setting_off_keep_canonical_seeds(
        self, session_maker: async_sessionmaker[AsyncSession]
    ) -> None:
        from ditto.api_server.rotation_duel_seeds import (
            assign_rotation_seed,
            season_seed_binding,
        )

        await self._board(session_maker)
        async with session_maker() as session, session.begin():
            ticket = await activate_next_score_retest(
                session,
                validator_hotkey="5B2V1",
                now=datetime.now(UTC),
                supports_version=lambda version: version == 16,
                required_basis=DUELING_ROTATION_RETEST_BASIS,
                allow_parallel_ordinary=True,
                allow_parallel_contract_retests=True,
            )
            assert ticket is not None
            # A protocol-34 validator cannot verify a season seed.
            assert (
                await assign_rotation_seed(
                    session, ticket, settings=self._settings(), protocol_version=34
                )
                is None
            )
            assert ticket.seed == 3
            # Season-scoped, then the setting goes off: back to canonical.
            assert await assign_rotation_seed(
                session, ticket, settings=self._settings(), protocol_version=35
            )
            assert await season_seed_binding(session, ticket) is not None
            off = self._settings(season_duel_rotation_seeds=False)
            assert (
                await assign_rotation_seed(
                    session, ticket, settings=off, protocol_version=35
                )
                is None
            )
            assert ticket.seed is None and ticket.seed_block_hash is None
            assert await season_seed_binding(session, ticket) is None

    async def test_an_accepted_season_score_is_mirrored_and_ends_the_pending_rotation(
        self, session_maker: async_sessionmaker[AsyncSession]
    ) -> None:
        from ditto.api_server.rotation_duel_seeds import (
            agents_with_pending_rotation,
            assign_rotation_seed,
            mirror_season_seeded_score,
        )
        from ditto.db.models import ConfirmationScore, ValidatorHeartbeat
        from ditto.db.queries.audit import (
            EVENT_SCORE_RETEST_RELEASED,
            append_audit_entry,
        )

        season, agent_id, validators = await self._board(session_maker)

        async def pending_now() -> frozenset[UUID]:
            async with session_maker() as session:
                return await agents_with_pending_rotation(
                    session, agent_ids=[agent_id], season_id=season, bench_version=16
                )

        # Queued for validators that cannot run a season seed: those re-scores
        # cover no duel seed, so they must not hold the member's duel work.
        assert await pending_now() == frozenset()
        async with session_maker() as session, session.begin():
            for validator in validators:
                session.add(
                    ValidatorHeartbeat(
                        validator_hotkey=validator,
                        software_version="0.451.0",
                        protocol_version=35,
                        code_digest="ab" * 32,
                        state="idle",
                        reported_at=datetime.now(UTC),
                        seen_at=datetime.now(UTC),
                        signature="cd" * 64,
                    )
                )
        assert await pending_now() == frozenset({agent_id})
        now = datetime.now(UTC)
        async with session_maker() as session, session.begin():
            ticket = await activate_next_score_retest(
                session,
                validator_hotkey="5B2V1",
                now=now,
                supports_version=lambda version: version == 16,
                required_basis=DUELING_ROTATION_RETEST_BASIS,
                allow_parallel_ordinary=True,
                allow_parallel_contract_retests=True,
            )
            assert ticket is not None
            seed = await assign_rotation_seed(
                session, ticket, settings=self._settings(), protocol_version=35
            )
            assert seed is not None
            report = {"season_id": str(season), "columns": []}
            assert await mirror_season_seeded_score(
                session,
                ticket,
                validator_hotkey="5B2V1",
                seed=seed,
                composite=0.71,
                run_id="b2-run",
                signature=None,
                dueling_season_id=season,
                dueling=report,
                created_at=now,
                v9_efficiency_token_total=1234,
                v9_efficiency_cost_eligible=True,
            )
        async with session_maker() as session:
            mirrored = (
                await session.scalars(
                    select(ConfirmationScore).where(
                        ConfirmationScore.agent_id == agent_id
                    )
                )
            ).all()
        assert [
            (
                row.seed,
                row.composite,
                row.dueling_season_id,
                row.v9_efficiency_token_total,
                row.v9_efficiency_cost_eligible,
            )
            for row in mirrored
        ] == [(seed, 0.71, season, 1234, True)]
        # A canonical ticket mirrors nothing.
        async with session_maker() as session, session.begin():
            canonical = await session.get(ValidatorTicket, (agent_id, 16, "5B2V2"))
            assert canonical is not None
            assert not await mirror_season_seeded_score(
                session,
                canonical,
                validator_hotkey="5B2V2",
                seed=3,
                composite=0.5,
                run_id="canonical",
                signature=None,
                dueling_season_id=season,
                dueling=report,
                created_at=now,
            )
        # Once every rotation entry closes the member is no longer pending.
        async with session_maker() as session, session.begin():
            for validator in validators:
                await append_audit_entry(
                    session,
                    agent_id=agent_id,
                    validator_hotkey=validator,
                    event=EVENT_SCORE_RETEST_RELEASED,
                    payload={"request_id": str(uuid4()), "reason": "test close"},
                    recorded_at=now,
                )
        assert await pending_now() == frozenset()

    async def test_rotation_waits_briefly_for_an_unpinned_anchor(
        self, session_maker: async_sessionmaker[AsyncSession]
    ) -> None:
        from ditto.api_server.rotation_duel_seeds import (
            ROTATION_ANCHOR_GRACE,
            defer_for_season_anchor,
        )

        season_id, _agent, _validators = await self._board(session_maker, pin=False)
        async with session_maker() as session:
            season = await session.get(DuelingSeason, season_id)
            assert season is not None and season.opened_at is not None
            opened = season.opened_at

            async def defer(**kwargs: Any) -> bool:
                return await defer_for_season_anchor(
                    session, bench_version=16, season=season, **kwargs
                )

            assert await defer(
                settings=self._settings(), protocol_version=35, now=opened
            )
            # Older validators never wait; they keep canonical seeds anyway.
            assert not await defer(
                settings=self._settings(), protocol_version=34, now=opened
            )
            assert not await defer(
                settings=self._settings(season_duel_rotation_seeds=False),
                protocol_version=35,
                now=opened,
            )
            # Past the grace the season's quorum is not held any longer.
            assert not await defer(
                settings=self._settings(),
                protocol_version=35,
                now=opened + ROTATION_ANCHOR_GRACE,
            )

    async def test_an_unpinned_anchor_leaves_queued_rotations_uncovering(
        self, session_maker: async_sessionmaker[AsyncSession]
    ) -> None:
        """Queued rotations cover duel seeds only once the anchor is pinned."""
        from ditto.api_server.rotation_duel_seeds import agents_with_pending_rotation
        from ditto.db.models import ValidatorHeartbeat

        season, agent_id, validators = await self._board(session_maker, pin=False)
        async with session_maker() as session, session.begin():
            for validator in validators:
                session.add(
                    ValidatorHeartbeat(
                        validator_hotkey=validator,
                        software_version="0.451.0",
                        protocol_version=35,
                        code_digest="ab" * 32,
                        state="idle",
                        reported_at=datetime.now(UTC),
                        seen_at=datetime.now(UTC),
                        signature="cd" * 64,
                    )
                )
        async with session_maker() as session:
            assert (
                await agents_with_pending_rotation(
                    session, agent_ids=[agent_id], season_id=season, bench_version=16
                )
                == frozenset()
            )

    async def test_the_job_poll_elects_and_pins_the_season_anchor(
        self,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """With no lane claim at all, the canonical poll's bootstrap creates
        the season anchor on the board champion and pins it once final, so
        rotation re-scores take duel seeds instead of timing out to canonical
        (season 26279, 2026-12-15)."""
        from types import SimpleNamespace

        import ditto.api_server.endpoints.validator as validator_mod
        from ditto.api_server.rotation_duel_seeds import (
            assign_rotation_seed,
            current_season_anchor,
            defer_for_season_anchor,
        )

        season_id, agent_id, _validators = await self._board(session_maker, pin=False)
        async with session_maker() as session, session.begin():
            row = await current_season_anchor(session, bench_version=16)
            assert row is not None
            await session.delete(row)

        async def _version(_session: Any) -> int:
            return 16

        async def _entries(_session: Any, **_kwargs: Any) -> Any:
            return SimpleNamespace()

        async def _cohort(_session: Any, **_kwargs: Any) -> Any:
            leader = (SimpleNamespace(agent_id=agent_id),)
            return leader, leader, leader, frozenset()

        monkeypatch.setattr(validator_mod, "active_bench_version", _version)
        monkeypatch.setattr(validator_mod, "_current_koth_entries", _entries)
        monkeypatch.setattr(validator_mod, "_current_retest_cohort", _cohort)

        class _Chain:
            latest = 200

            async def get_latest_block(self) -> Any:
                return SimpleNamespace(number=self.latest)

            async def get_finalized_block_hash(self, height: int) -> str:
                assert height <= self.latest
                return "0x" + "7a" * 32

        chain = _Chain()

        async def bootstrap() -> None:
            monkeypatch.setattr(
                validator_mod, "_season_anchor_bootstrap_checked_at", 0.0
            )
            async with session_maker() as session:
                await validator_mod._bootstrap_season_duel_anchor(
                    session,
                    chain,  # type: ignore[arg-type]
                    settings=self._settings(),
                    efficiency_config=None,
                    now=datetime.now(UTC),
                )

        # First poll: the anchor is elected (still in its finality wait).
        await bootstrap()
        async with session_maker() as session:
            row = await current_season_anchor(session, bench_version=16)
            assert row is not None
            assert row.champion_agent_id == agent_id
            assert row.season_key == season_id
            assert row.anchor_block_hash is None
        # Once the head passes the anchor height, the next poll pins it.
        chain.latest = 400
        await bootstrap()
        async with session_maker() as session, session.begin():
            row = await current_season_anchor(session, bench_version=16)
            assert row is not None and row.anchor_block_hash == "0x" + "7a" * 32
            season = await session.get(DuelingSeason, season_id)
            assert not await defer_for_season_anchor(
                session,
                settings=self._settings(),
                bench_version=16,
                protocol_version=35,
                season=season,
                now=datetime.now(UTC),
            )
            ticket = await activate_next_score_retest(
                session,
                validator_hotkey="5B2V1",
                now=datetime.now(UTC),
                supports_version=lambda version: version == 16,
                required_basis=DUELING_ROTATION_RETEST_BASIS,
                allow_parallel_ordinary=True,
                allow_parallel_contract_retests=True,
            )
            assert ticket is not None
            assert (
                await assign_rotation_seed(
                    session, ticket, settings=self._settings(), protocol_version=35
                )
                is not None
            )

    async def test_the_season_anchor_bootstrap_is_inert_when_off(
        self,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        import ditto.api_server.endpoints.validator as validator_mod
        from ditto.api_server.rotation_duel_seeds import current_season_anchor

        await self._board(session_maker, pin=False)
        async with session_maker() as session, session.begin():
            row = await current_season_anchor(session, bench_version=16)
            assert row is not None
            await session.delete(row)

        async def _version(_session: Any) -> int:
            return 16

        class _NoChain:
            async def get_latest_block(self) -> Any:
                raise AssertionError("the chain must not be read when off")

        monkeypatch.setattr(validator_mod, "active_bench_version", _version)
        monkeypatch.setattr(validator_mod, "_season_anchor_bootstrap_checked_at", 0.0)
        async with session_maker() as session:
            await validator_mod._bootstrap_season_duel_anchor(
                session,
                _NoChain(),  # type: ignore[arg-type]
                settings=self._settings(season_duel_rotation_seeds=False),
                efficiency_config=None,
                now=datetime.now(UTC),
            )
        async with session_maker() as session:
            assert await current_season_anchor(session, bench_version=16) is None


_CATCHUP_VALIDATORS = ("5CatV1", "5CatV2", "5CatV3")


class TestRotationCohortAtClose:
    """The opening cohort is the board at the close, read before the score
    window advances: a late scorer in the top five is re-scored on the new
    set instead of expiring unscored."""

    async def test_a_late_scorer_in_the_top_five_at_close_is_in_the_cohort(
        self,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from types import SimpleNamespace

        from ditto.api_models.generator import GeneratorCompetitionSettings
        from ditto.api_server.generator_competition import ResolvedSettings
        from ditto.db.models import ScoreAuditEntry
        from ditto.db.queries.audit import EVENT_SCORE_RETEST_QUEUED

        default = await _generator(
            session_maker,
            hotkey=_DEFAULT_KEY,
            owner="public-default",
            salt="default",
            public_default=True,
        )
        await _scored_round(session_maker, [(default, 0.5, 0.0)])
        _expired, provisional, closing = await _season_sequence(session_maker, default)
        # logan-style: scored after season 32's opening cohort was picked, so
        # its only scores are in 31. It still counts at the close of 32 and
        # tops the board; opening 33 expires 31.
        late = await _seed_agent(session_maker, 1)
        # Its only scores are in the closing season, also in the top five.
        current = [await _seed_agent(session_maker, 2 + i) for i in range(4)]
        sixth = await _seed_agent(session_maker, 9)
        composites = {late: 0.97, sixth: 0.80}
        composites.update({a: 0.93 - i / 100 for i, a in enumerate(current)})
        now = datetime.now(UTC)
        async with session_maker() as session, session.begin():
            for agent_id, composite in composites.items():
                season_id = provisional if agent_id == late else closing
                for validator in _CATCHUP_VALIDATORS:
                    session.add(
                        _v16_score(agent_id, validator, season_id, composite=composite)
                    )
                    session.add(
                        ValidatorTicket(
                            agent_id=agent_id,
                            validator_hotkey=validator,
                            bench_version=16,
                            slot_id="slot-0",
                            status=TicketStatus.SCORED,
                            purpose=TicketPurpose.CANONICAL_QUORUM,
                            purpose_revision=1,
                            issued_at=now,
                            deadline=now + timedelta(minutes=90),
                            attempt_count=1,
                            manual_retry_grants=0,
                            infra_retry_grants=0,
                            dueling_season_id=season_id,
                            slice_sha256="ab" * 32,
                        )
                    )
            season = await session.get(DuelingSeason, closing)
            assert season is not None
            season.status = "closed"
        opening = await _open_season(session_maker, default, season_index=33)
        async with session_maker() as session, session.begin():
            season = await session.get(DuelingSeason, opening)
            assert season is not None
            _uncommit(season)

        async def _board(
            session: AsyncSession, *, canonical_version: int, **_kwargs: Any
        ) -> Any:
            # The board the window allows when it is read: one entry per
            # agent with a counted score, best first.
            window = await dueling_season_window(session, canonical_version)
            assert window is not None
            rows = await session.execute(
                select(Score.agent_id, func.max(Score.composite))
                .where(Score.dueling_season_id.in_(sorted(window.comparable)))
                .group_by(Score.agent_id)
                .order_by(func.max(Score.composite).desc())
            )
            board = tuple(SimpleNamespace(agent_id=a) for a, _ in rows)
            return board[:1], board[:5], board[:5], frozenset()

        monkeypatch.setattr(
            "ditto.api_server.endpoints.validator._current_retest_cohort", _board
        )

        async def _columns(_session: Any, season: DuelingSeason) -> Any:
            pins = [{**column} for column in season.columns or ()]
            return pins, {"submission_id": str(default.submission_id)}

        monkeypatch.setattr(dueling_mod, "freeze_columns", _columns)
        settings = GeneratorCompetitionSettings(dueling_enabled=True)
        async with session_maker() as session, session.begin():
            season = await session.get(DuelingSeason, opening)
            assert season is not None
            outcome = await dueling_mod._open(
                session,
                season,
                resolved=ResolvedSettings(
                    settings=settings, revision=1, checksum="", valid=True
                ),
                position=_position(33 * _EPOCHS),
                anchor=(1, _BLOCK),
                now=now,
            )
        assert "15 rotation re-test(s) queued" in outcome

        async with session_maker() as session:
            season = await session.get(DuelingSeason, opening)
            assert season is not None and season.status == "open"
            assert season.detail is not None
            rotation = season.detail["rotation"]
            cohort = [UUID(member["agent_id"]) for member in rotation["cohort"]]
            # Champion first, then by rank: the late scorer and the four
            # current-season agents. Nobody outside the top five at close.
            assert cohort == [late, *current]
            assert sixth not in cohort
            assert rotation["queued"] == 15
            # The same read once the window has advanced has lost the late
            # scorer: that was the cohort before this change.
            after = await dueling_mod.read_rotation_cohort(session, season)
            assert late not in after.members and sixth in after.members
            # Nothing is left for the season catch-up: it is in the cohort.
            catchup = season.detail["catchup"]
            assert catchup["in_opening_cohort"] == [str(late)]
            assert catchup["agents"] == [] and catchup.get("queued", 0) == 0

        async with session_maker() as session:
            queued = list(
                await session.execute(
                    select(ScoreAuditEntry.agent_id, ScoreAuditEntry.validator_hotkey)
                    .where(ScoreAuditEntry.event == EVENT_SCORE_RETEST_QUEUED)
                    .order_by(ScoreAuditEntry.seq)
                )
            )
        assert len(queued) == 15
        assert sorted(v for a, v in queued if a == late) == sorted(_CATCHUP_VALIDATORS)


class TestSeasonCatchup:
    """At a season boundary, a paid or public top-five agent with no score in
    the season that just closed gets one catch-up re-score on the new set."""

    async def _boundary(
        self,
        maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
        *,
        stale: int,
        fresh: int = 1,
        opening_cohort: tuple[int, ...] = (),
    ) -> tuple[list[UUID], list[UUID], UUID, UUID]:
        """``stale`` paid agents scored only in the provisional season (31),
        ``fresh`` scored in the closing one (32). Returns them, the closed
        season and the newly opened one (33) whose opening cohort holds the
        stale agents at ``opening_cohort`` positions."""
        from types import SimpleNamespace

        default = await _generator(
            maker,
            hotkey=_DEFAULT_KEY,
            owner="public-default",
            salt="default",
            public_default=True,
        )
        _expired, provisional, closing = await _season_sequence(maker, default)
        stale_ids = [await _seed_agent(maker, 10 + i) for i in range(stale)]
        fresh_ids = [await _seed_agent(maker, 30 + i) for i in range(fresh)]
        now = datetime.now(UTC)
        async with maker() as session, session.begin():
            for agent_id in [*stale_ids, *fresh_ids]:
                season_id = provisional if agent_id in stale_ids else closing
                for validator in _CATCHUP_VALIDATORS:
                    session.add(
                        _v16_score(agent_id, validator, season_id, composite=0.9)
                    )
                    session.add(
                        ValidatorTicket(
                            agent_id=agent_id,
                            validator_hotkey=validator,
                            bench_version=16,
                            slot_id="slot-0",
                            status=TicketStatus.SCORED,
                            purpose=TicketPurpose.CANONICAL_QUORUM,
                            purpose_revision=1,
                            issued_at=now,
                            deadline=now + timedelta(minutes=90),
                            attempt_count=1,
                            manual_retry_grants=0,
                            infra_retry_grants=0,
                            dueling_season_id=season_id,
                            slice_sha256="ab" * 32,
                        )
                    )
            season = await session.get(DuelingSeason, closing)
            assert season is not None
            season.status = "closed"

        # The paid set (folded emission) and the public top five overlap.
        paid = [SimpleNamespace(agent_id=a) for a in [*fresh_ids, *stale_ids][:3]]
        top5 = [SimpleNamespace(agent_id=a) for a in [*stale_ids, *fresh_ids][:5]]

        async def _board(*_args: Any, **_kwargs: Any) -> Any:
            return tuple(paid), tuple(top5), (), frozenset()

        monkeypatch.setattr(
            "ditto.api_server.endpoints.validator._current_retest_cohort", _board
        )
        cohort = [stale_ids[i] for i in opening_cohort]

        async def _cohort(*_args: Any) -> tuple[list[UUID], str]:
            return cohort, "continual_cohort"

        monkeypatch.setattr(dueling_mod, "_rotation_cohort", _cohort)
        return stale_ids, fresh_ids, closing, await self._next(maker, default)

    async def _next(
        self, maker: async_sessionmaker[AsyncSession], default: GeneratorSubmission
    ) -> UUID:
        season_id = await _open_season(maker, default, season_index=33)
        async with maker() as session, session.begin():
            season = await session.get(DuelingSeason, season_id)
            assert season is not None
            _uncommit(season)
        return season_id

    async def _open(
        self,
        maker: async_sessionmaker[AsyncSession],
        season_id: UUID,
        settings: Any,
    ) -> tuple[Any, dict[str, Any], dict[str, Any]]:
        now = datetime.now(UTC)
        async with maker() as session, session.begin():
            season = await session.get(DuelingSeason, season_id)
            assert season is not None
            candidates = await dueling_mod._catchup_candidates(
                session, season, settings=settings
            )
            season.status = "open"
            season.opened_at = now
            season.anchor_block = 1
            season.anchor_block_hash = _BLOCK
            season.season_seed = season_seed(33, season.secret, _BLOCK)
            await session.flush()
            rotation = await dueling_mod.queue_rotation_retests(
                session, season, now=now
            )
            catchup = await dueling_mod.queue_catchup_retests(
                session, season, candidates=candidates, settings=settings, now=now
            )
        return candidates, rotation, catchup

    async def _queued(
        self, maker: async_sessionmaker[AsyncSession], *, catch_up: bool
    ) -> list[tuple[UUID, str | None]]:
        from ditto.db.models import ScoreAuditEntry
        from ditto.db.queries.audit import EVENT_SCORE_RETEST_QUEUED

        async with maker() as session:
            rows = await session.scalars(
                select(ScoreAuditEntry).where(
                    ScoreAuditEntry.event == EVENT_SCORE_RETEST_QUEUED,
                    ScoreAuditEntry.payload["catch_up"].as_boolean() == catch_up,
                )
            )
            return sorted((e.agent_id, e.validator_hotkey) for e in rows)

    async def test_cap_and_kill_switch(
        self,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from ditto.api_models.generator import GeneratorCompetitionSettings

        stale, _fresh, _closed, opened = await self._boundary(
            session_maker, monkeypatch, stale=3, fresh=0
        )
        off = GeneratorCompetitionSettings(season_catchup_enabled=False)
        candidates, _rotation, catchup = await self._open(session_maker, opened, off)
        assert candidates.missing == ()
        assert catchup["skipped"] == "season_catchup_enabled is off"
        assert await self._queued(session_maker, catch_up=True) == []

        # Reopen the same boundary with the switch on and a cap of two.
        async with session_maker() as session, session.begin():
            season = await session.get(DuelingSeason, opened)
            assert season is not None
            _uncommit(season)
        # No overflow budget: past the cap, nothing queues.
        capped = GeneratorCompetitionSettings(
            season_catchup_max_agents=2, season_catchup_budget_usd=0.0
        )
        _candidates, _rotation, catchup = await self._open(
            session_maker, opened, capped
        )
        assert catchup["agents"] == [str(a) for a in stale[:2]]
        assert catchup["capped"] == [str(stale[2])]
        assert catchup["overflow"] == []
        assert catchup["over_budget"] == [
            {"agent_id": str(stale[2]), "source": "board_overflow"}
        ]
        assert {a for a, _ in await self._queued(session_maker, catch_up=True)} == set(
            stale[:2]
        )

        with pytest.raises(ValueError):
            GeneratorCompetitionSettings(season_catchup_max_agents=11)

    async def _sources(
        self, maker: async_sessionmaker[AsyncSession]
    ) -> dict[UUID, set[str]]:
        from ditto.db.models import ScoreAuditEntry
        from ditto.db.queries.audit import EVENT_SCORE_RETEST_QUEUED

        out: dict[UUID, set[str]] = {}
        async with maker() as session:
            for entry in await session.scalars(
                select(ScoreAuditEntry).where(
                    ScoreAuditEntry.event == EVENT_SCORE_RETEST_QUEUED,
                    ScoreAuditEntry.payload["catch_up"].as_boolean().is_(True),
                )
            ):
                out.setdefault(entry.agent_id, set()).add(
                    entry.payload["catch_up_source"]
                )
        return out

    async def _off_board_agent(
        self,
        maker: async_sessionmaker[AsyncSession],
        rank: int,
        *,
        season_index: int,
        composite: float,
        hotkey: str | None = None,
    ) -> UUID:
        """A scored agent off the board with a 3/3 quorum in one season."""
        agent_id = await _seed_agent(maker, rank)
        async with maker() as session, session.begin():
            season_id = await session.scalar(
                select(DuelingSeason.id).where(
                    DuelingSeason.bench_version == 16,
                    DuelingSeason.season_index == season_index,
                )
            )
            assert season_id is not None
            if hotkey is not None:
                agent = await session.get(Agent, agent_id)
                assert agent is not None
                agent.miner_hotkey = hotkey
            for validator in _CATCHUP_VALIDATORS:
                session.add(
                    _v16_score(agent_id, validator, season_id, composite=composite)
                )
        return agent_id

    async def test_off_board_agents_whose_scores_expire_are_caught_up(
        self,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """SN-486: an agent cut from the board (or never on it) whose
        in-window scores expire at this boundary, or already expired, is
        re-scored once within the budget if a re-score could place it."""
        from ditto.api_models.generator import GeneratorCompetitionSettings

        (late,), (fresh,), _closed, opened = await self._boundary(
            session_maker, monkeypatch, stale=1
        )
        # Board medians are 0.9: that is the floor.
        expiring = await self._off_board_agent(
            session_maker, 50, season_index=31, composite=0.95
        )
        expired = await self._off_board_agent(
            session_maker, 51, season_index=30, composite=0.92
        )
        below = await self._off_board_agent(
            session_maker, 52, season_index=31, composite=0.5
        )
        # Same owner as the fresh board agent, which scores at least as well.
        sibling = await self._off_board_agent(
            session_maker, 53, season_index=31, composite=0.9, hotkey="5PanelMiner30"
        )
        # Scored in the closing season: still counts after the boundary.
        current = await self._off_board_agent(
            session_maker, 54, season_index=32, composite=0.99
        )
        candidates, _rotation, catchup = await self._open(
            session_maker, opened, GeneratorCompetitionSettings()
        )
        assert [c.agent_id for c in candidates.off_board] == [expiring, expired]
        assert [c.expired for c in candidates.off_board] == [False, True]
        assert dict(candidates.off_board_skipped) == {
            below: "below_board_floor",
            sibling: "owner_has_better_agent",
        }
        assert current not in {c.agent_id for c in candidates.off_board}
        assert [item["agent_id"] for item in catchup["overflow"]] == [
            str(expiring),
            str(expired),
        ]
        assert catchup["off_board_skipped_counts"] == {
            "below_board_floor": 1,
            "owner_has_better_agent": 1,
        }
        assert await self._sources(session_maker) == {
            late: {"board"},
            expiring: {"off_board"},
            expired: {"off_board"},
        }
        assert fresh not in await self._sources(session_maker)

        from ditto.db.models import ScoreAuditEntry
        from ditto.db.queries.audit import (
            EVENT_SCORE_RETEST_QUEUED,
            append_audit_entry,
        )
        from ditto.db.queries.dueling_season_window import dueling_season_window

        async def _next_boundary() -> tuple[list[UUID], dict[UUID, str]]:
            async with session_maker() as session:
                window = await dueling_season_window(session, 16)
                assert window is not None
                off_board, skipped = await dueling_mod._off_board_candidates(
                    session, 16, window=window, board=(late, fresh)
                )
            return [c.agent_id for c in off_board], dict(skipped)

        # SN-497: a catch-up still queued (never promoted) at the next
        # boundary has not been served, so it spends nothing yet.
        pending, skipped = await _next_boundary()
        assert {expiring, expired} <= set(pending)
        assert expiring not in skipped and expired not in skipped

        # Once every queued re-score is promoted to a lease, that is the one
        # off-board catch-up per agent and bench version: the next boundary
        # passes over both, with the reason.
        async with session_maker() as session, session.begin():
            for entry in list(
                await session.scalars(
                    select(ScoreAuditEntry).where(
                        ScoreAuditEntry.event == EVENT_SCORE_RETEST_QUEUED,
                        ScoreAuditEntry.agent_id.in_([expiring, expired]),
                    )
                )
            ):
                await append_audit_entry(
                    session,
                    agent_id=entry.agent_id,
                    validator_hotkey=entry.validator_hotkey,
                    event="score_retest_requested",
                    payload=dict(entry.payload),
                    recorded_at=datetime.now(UTC),
                )
        off_board, skipped = await _next_boundary()
        # Only the agent whose scores now sit in the provisional season (32)
        # is owed one at the next boundary.
        assert off_board == [current]
        assert skipped[expiring] == "already_retested"
        assert skipped[expired] == "already_retested"

    async def test_a_catchup_the_platform_cut_short_is_not_spent(
        self, session_maker: async_sessionmaker[AsyncSession]
    ) -> None:
        """SN-497: an off-board catch-up only spends the agent's one catch-up
        when every queued re-score ran. One the platform closed before a
        validator re-scored it left a split quorum through no fault of the
        agent, so a later boundary may try again, at most
        MAX_OFF_BOARD_CATCHUP_ATTEMPTS seasons in all."""
        from ditto.db.queries.audit import append_audit_entry
        from ditto.db.queries.score_retests import (
            CATCH_UP_SOURCE_OFF_BOARD,
            ROTATION_ALREADY_CURRENT_REASON,
            rotation_request_id,
        )

        full, cut, current_only, exhausted, never, pending = [
            await _seed_agent(session_maker, 60 + i) for i in range(6)
        ]
        now = datetime.now(UTC)
        seasons = [uuid4() for _ in range(dueling_mod.MAX_OFF_BOARD_CATCHUP_ATTEMPTS)]

        async def _catchup(
            session: AsyncSession,
            agent_id: UUID,
            season_id: UUID,
            *,
            close: dict[str, str] | None = None,
            promote: bool = True,
        ) -> None:
            for validator in _CATCHUP_VALIDATORS:
                request_id = str(rotation_request_id(season_id, agent_id, validator))
                await append_audit_entry(
                    session,
                    agent_id=agent_id,
                    validator_hotkey=validator,
                    event="score_retest_queued",
                    payload={
                        "request_id": request_id,
                        "basis": DUELING_ROTATION_RETEST_BASIS,
                        "bench_version": 16,
                        "dueling_season_id": str(season_id),
                        "catch_up": True,
                        "catch_up_source": CATCH_UP_SOURCE_OFF_BOARD,
                    },
                    recorded_at=now,
                )
                reason = (close or {}).get(validator)
                if promote and reason != ROTATION_ALREADY_CURRENT_REASON:
                    await append_audit_entry(
                        session,
                        agent_id=agent_id,
                        validator_hotkey=validator,
                        event="score_retest_requested",
                        payload={
                            "request_id": request_id,
                            "basis": DUELING_ROTATION_RETEST_BASIS,
                            "bench_version": 16,
                            "dueling_season_id": str(season_id),
                        },
                        recorded_at=now,
                    )
                if reason is not None:
                    await append_audit_entry(
                        session,
                        agent_id=agent_id,
                        validator_hotkey=validator,
                        event="score_retest_released",
                        payload={
                            "request_id": request_id,
                            "retest_request_id": request_id,
                            "reason": reason,
                            "automatic": True,
                        },
                        recorded_at=now,
                    )

        lapsed = {"5CatV1": "accepted score ticket is no longer reusable"}
        async with session_maker() as session, session.begin():
            await _catchup(session, full, seasons[0])
            await _catchup(session, cut, seasons[0], close=lapsed)
            await _catchup(
                session,
                current_only,
                seasons[0],
                close={"5CatV2": ROTATION_ALREADY_CURRENT_REASON},
            )
            for season_id in seasons:
                await _catchup(session, exhausted, season_id, close=lapsed)
            # Queued, never promoted or released by the next boundary: still
            # pending (ditto-code on #3606), so nothing is spent.
            await _catchup(session, pending, seasons[0], promote=False)
        async with session_maker() as session:
            used = await dueling_mod._off_board_catchups_used(
                session,
                agent_ids=[full, cut, current_only, exhausted, never, pending],
                bench_version=16,
            )
            # Another bench version's catch-up is not this one's.
            other = await dueling_mod._off_board_catchups_used(
                session, agent_ids=[full], bench_version=17
            )
        assert used == {full, current_only, exhausted}
        assert other == set()

    async def test_an_older_rerun_of_one_artifact_is_not_the_one_retested(
        self,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """SN-485 x SN-486: reruns of one artifact are represented by the
        newest run, never the best draw, so only the newest is re-scored."""
        from ditto.api_models.generator import GeneratorCompetitionSettings

        _board, _fresh, _closed, opened = await self._boundary(
            session_maker, monkeypatch, stale=1
        )
        lucky = await self._off_board_agent(
            session_maker, 50, season_index=31, composite=0.97, hotkey="5Rerun"
        )
        newest = await self._off_board_agent(
            session_maker, 51, season_index=31, composite=0.93, hotkey="5Rerun"
        )
        async with session_maker() as session, session.begin():
            older = await session.get(Agent, lucky)
            newer = await session.get(Agent, newest)
            assert older is not None and newer is not None
            newer.sha256 = older.sha256
            newer.created_at = older.created_at + timedelta(hours=1)
        candidates, _rotation, _catchup = await self._open(
            session_maker, opened, GeneratorCompetitionSettings()
        )
        assert [c.agent_id for c in candidates.off_board] == [newest]
        assert dict(candidates.off_board_skipped)[lucky] == "superseded_rerun"

    async def test_a_failed_overflow_batch_keeps_the_board_catchup(
        self,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Each catch-up source has its own savepoint: an off-board batch that
        fails never rolls back the board catch-ups queued before it."""
        import ditto.db.queries.score_retests as retests_mod
        from ditto.api_models.generator import GeneratorCompetitionSettings

        (late,), _fresh, _closed, opened = await self._boundary(
            session_maker, monkeypatch, stale=1
        )
        expiring = await self._off_board_agent(
            session_maker, 50, season_index=31, composite=0.95
        )
        real = retests_mod.queue_dueling_rotation_retests

        async def _flaky(*args: Any, **kwargs: Any) -> dict[str, int]:
            if kwargs.get("catch_up_source") == "off_board":
                raise RuntimeError("off-board write failed")
            return await real(*args, **kwargs)

        monkeypatch.setattr(retests_mod, "queue_dueling_rotation_retests", _flaky)
        _candidates, _rotation, catchup = await self._open(
            session_maker, opened, GeneratorCompetitionSettings()
        )
        assert catchup["queued"] == 3
        assert catchup["errors"] == {
            "off_board": "RuntimeError: off-board write failed"
        }
        assert catchup["error"] == "RuntimeError: off-board write failed"
        sources = await self._sources(session_maker)
        assert sources == {late: {"board"}}
        assert expiring not in sources

    async def test_expired_agent_label_explains_the_retest_state(
        self,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Miners see why an expired agent is or is not being re-scored."""
        from ditto.api_models.generator import GeneratorCompetitionSettings
        from ditto.db.queries.dueling_season_expiry import (
            season_coverage,
            season_retest_states,
        )

        (_late,), _fresh, _closed, opened = await self._boundary(
            session_maker, monkeypatch, stale=1
        )
        queued = await self._off_board_agent(
            session_maker, 50, season_index=30, composite=0.95
        )
        below = await self._off_board_agent(
            session_maker, 51, season_index=30, composite=0.4
        )
        await self._open(session_maker, opened, GeneratorCompetitionSettings())
        async with session_maker() as session:
            coverage = await season_coverage(
                session, bench_version=16, agent_ids=[queued, below]
            )
            states = await season_retest_states(session, coverage.values())
        assert states[queued].state == "queued"
        assert states[queued].reason == "off_board"
        assert states[queued].dueling_season_id == opened
        assert states[below].state == "not_queued"
        assert states[below].reason == "below_board_floor"
        assert states[below].dueling_season_id == opened

    async def _shadow_boundary(
        self,
        maker: async_sessionmaker[AsyncSession],
        *,
        stale: int,
        members: tuple[int, ...] = (),
        rollout: bool = True,
    ) -> tuple[list[UUID], UUID, UUID]:
        """Shadow v16 seasons of a rollout to v16 (or of a canary when not
        ``rollout``): ``stale`` agents hold a 3/3 quorum only in the
        provisional season, best first; one more scored in the closing one.
        The rollout's frozen members are the stale agents at ``members``.
        Returns the stale agents, the fresh one and the season to open."""
        default = await _generator(
            maker,
            hotkey=_DEFAULT_KEY,
            owner="public-default",
            salt="default",
            public_default=True,
        )
        _expired, provisional, closing = await _season_sequence(maker, default)
        stale_ids = [await _seed_agent(maker, 10 + i) for i in range(stale)]
        fresh = await _seed_agent(maker, 30)
        now = datetime.now(UTC)
        async with maker() as session, session.begin():
            for season in await session.scalars(select(DuelingSeason)):
                season.shadow = True
                if season.id == closing:
                    season.status = "closed"
            for rank, agent_id in enumerate([*stale_ids, fresh]):
                season_id = closing if agent_id == fresh else provisional
                for validator in _CATCHUP_VALIDATORS:
                    session.add(
                        _v16_score(
                            agent_id, validator, season_id, composite=0.9 - rank / 100
                        )
                    )
            if rollout:
                rollout_id = uuid4()
                session.add(
                    BenchmarkRollout(
                        rollout_id=rollout_id,
                        from_version=15,
                        desired_version=16,
                        status="collecting",
                        cohort_size=5,
                        rescore_cohort_target=5,
                        priority_cohort_target=5,
                        created_at=now - timedelta(hours=1),
                    )
                )
                await session.flush()
                for position, index in enumerate(members, start=1):
                    session.add(
                        BenchmarkRolloutMember(
                            rollout_id=rollout_id,
                            agent_id=stale_ids[index],
                            position=position,
                            frozen_miner_hotkey=f"5PanelMiner{10 + index}",
                            frozen_composite=0.6,
                        )
                    )
        opened = await self._next(maker, default)
        async with maker() as session, session.begin():
            opening = await session.get(DuelingSeason, opened)
            assert opening is not None
            opening.shadow = True
        return stale_ids, fresh, opened

    async def test_rollout_members_are_left_to_the_opening_cohort(
        self, session_maker: async_sessionmaker[AsyncSession]
    ) -> None:
        from ditto.api_models.generator import GeneratorCompetitionSettings

        (member, owed), _fresh, opened = await self._shadow_boundary(
            session_maker, stale=2, members=(0,)
        )
        _candidates, rotation, catchup = await self._open(
            session_maker, opened, GeneratorCompetitionSettings()
        )
        assert rotation["queued"] == 3
        assert catchup["in_opening_cohort"] == [str(member)]
        assert catchup["agents"] == [str(owed)] and catchup["queued"] == 3
        assert {a for a, _ in await self._queued(session_maker, catch_up=True)} == {
            owed
        }
        assert {a for a, _ in await self._queued(session_maker, catch_up=False)} == {
            member
        }

    async def test_rollout_shadow_catchup_respects_the_cap(
        self, session_maker: async_sessionmaker[AsyncSession]
    ) -> None:
        from ditto.api_models.generator import GeneratorCompetitionSettings

        stale, _fresh, opened = await self._shadow_boundary(session_maker, stale=3)
        _candidates, _rotation, catchup = await self._open(
            session_maker,
            opened,
            GeneratorCompetitionSettings(
                season_catchup_max_agents=2, season_catchup_budget_usd=0.0
            ),
        )
        assert catchup["agents"] == [str(a) for a in stale[:2]]
        assert catchup["capped"] == [str(stale[2])]
        assert {a for a, _ in await self._queued(session_maker, catch_up=True)} == set(
            stale[:2]
        )

    async def test_spend_is_the_metered_grant_cost_split_opening_and_catchup(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from ditto.db.models import InferenceGrant
        from ditto.db.queries.audit import (
            EVENT_SCORE_RETEST_REQUESTED,
            append_audit_entry,
        )
        from ditto.db.queries.dueling_rotation_spend import (
            OpeningAndCatchup,
            rotation_spend_by_season,
            rotation_spend_since,
        )

        _install(app, session_maker)
        (late,), (fresh,), _closed, opened = await self._boundary(
            session_maker, monkeypatch, stale=1
        )
        now = datetime.now(UTC)

        def _grant(agent_id: UUID, validator: str, deadline: datetime, **cost: int):
            return InferenceGrant(
                grant_id=uuid4(),
                agent_id=agent_id,
                bench_version=16,
                validator_hotkey=validator,
                slot_id="slot-0",
                ticket_deadline=deadline,
                status="revoked",
                generation=1,
                allowed_models=["openai/gpt-oss-20b"],
                route_provider="openrouter",
                route_profile="openrouter-route-test-v1",
                request_budget=16384,
                token_budget=75_000_000,
                embedding_model="test-embedding",
                embedding_profile="openrouter-embedding-test-v1",
                embedding_provider="test-provider",
                embedding_dimensions=768,
                embedding_request_budget=1000,
                embedding_token_budget=1_000_000,
                expires_at=deadline,
                created_at=now,
                updated_at=now,
                **cost,
            )

        # Leases: opening (fresh) 2 priced; catch-up (late) 2 priced + 1 that
        # ended before fetching a grant; plus a decoy grant on a different
        # lease of the same ticket that must not be attributed.
        leases = [
            (fresh, "5CatV1", False, {"cost_microusd": 400_000}),
            (
                fresh,
                "5CatV2",
                False,
                {"cost_microusd": 30_000, "embedding_cost_microusd": 1_500},
            ),
            (late, "5CatV1", True, {"cost_microusd": 420_000}),
            (
                late,
                "5CatV2",
                True,
                {"cost_microusd": 10_000, "decision_cost_microusd": 2_000},
            ),
            (late, "5CatV3", True, None),
        ]
        async with session_maker() as session, session.begin():
            for minutes, (agent_id, validator, catch_up, cost) in enumerate(leases):
                deadline = now + timedelta(minutes=90 + minutes)
                await append_audit_entry(
                    session,
                    agent_id=agent_id,
                    validator_hotkey=validator,
                    event=EVENT_SCORE_RETEST_REQUESTED,
                    payload={
                        "basis": DUELING_ROTATION_RETEST_BASIS,
                        "bench_version": 16,
                        "dueling_season_id": str(opened),
                        "catch_up": catch_up,
                        "replacement_deadline": deadline.isoformat(),
                    },
                    recorded_at=now,
                )
                if cost is not None:
                    session.add(_grant(agent_id, validator, deadline, **cost))
            session.add(
                _grant(
                    late,
                    "5CatV3",
                    now - timedelta(days=2),
                    cost_microusd=9_000_000,
                )
            )

        async with session_maker() as session:
            by_season = await rotation_spend_by_season(session, [opened])
            day = await rotation_spend_since(session, now - timedelta(days=1))
        spend = by_season[opened]
        assert (spend.opening.runs, spend.opening.priced_runs) == (2, 2)
        assert spend.opening.cost_microusd == 431_500
        assert (spend.catchup.runs, spend.catchup.priced_runs) == (3, 2)
        assert spend.catchup.cost_microusd == 432_000
        assert spend.catchup.cost_usd == 0.432
        assert day.catchup.cost_microusd == 432_000
        async with session_maker() as session:
            later = await rotation_spend_since(session, now + timedelta(minutes=1))
        assert later == OpeningAndCatchup()

        async with session_maker() as session, session.begin():
            season = await session.get(DuelingSeason, opened)
            assert season is not None
            season.status = "open"
            season.opened_at = now
            season.anchor_block = 1
            season.anchor_block_hash = _BLOCK
            season.season_seed = season_seed(33, season.secret, _BLOCK)
        body = (
            await client.get(
                "/api/v1/admin/generator-competition/dueling/seasons", headers=_ADMIN
            )
        ).json()["rotation_spend"]
        assert body["last_24h_catchup"] == {
            "runs": 3,
            "priced_runs": 2,
            "cost_usd": 0.432,
        }
        assert body["last_24h_opening"]["cost_usd"] == 0.4315
        newest = body["seasons"][0]
        assert newest["season_index"] == 33
        assert newest["catchup"]["cost_usd"] == 0.432


def _uncommit(season: DuelingSeason) -> None:
    """Back to committed: no anchor or seed until it opens."""
    season.status = "committed"
    season.opened_at = None
    season.anchor_block = None
    season.anchor_block_hash = None
    season.season_seed = None


async def _open_round(maker: async_sessionmaker[AsyncSession], index: int) -> None:
    """An open generator round ``index`` with its open block: a season that
    opens mid-round anchors on it."""
    now = datetime.now(UTC)
    async with maker() as session, session.begin():
        session.add(
            GeneratorRound(
                round_index=index,
                status="running",
                epochs_per_round=_EPOCHS,
                first_epoch_index=index * _EPOCHS,
                secret=b"\x03" * 32,
                commitment="ef" * 32,
                committed_at=now,
                committed_epoch_index=index * _EPOCHS - 4,
                commitment_publication="disabled",
                open_epoch_index=index * _EPOCHS,
                open_block=1000 + index * _EPOCHS * 360,
                open_block_hash=_BLOCK,
                opened_at=now,
                seed="cd" * 32,
                lease_attempts=0,
            )
        )


class TestSeasonHandoff:
    """SN-476: a due season never closes into a version with no open season."""

    async def _season_11_open(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _install(app, session_maker)
        # Idle extension has its own test; every boundary here rotates.
        await _open_lane(
            client,
            epochs_per_round=_EPOCHS,
            dueling_enabled=True,
            skip_unchanged_rounds=False,
        )
        _active(monkeypatch, 16)
        await _generator(
            session_maker,
            hotkey=_DEFAULT_KEY,
            owner="public-default",
            salt="default",
            public_default=True,
        )
        miner = await _generator(
            session_maker, hotkey=_MINER_KEY, owner="coldkey:a", salt="a"
        )
        await _scored_round(session_maker, [(miner, 0.4, 0.1)])
        await _tick(session_maker, _ROUND * _EPOCHS + 1)
        assert await _pass_batteries(client) == 1
        await _tick(session_maker, 11 * _EPOCHS)
        seasons = {s.season_index: s for s in await _seasons(session_maker)}
        assert seasons[11].status == "open" and seasons[11].closes_at_round == 12
        # Season 12 committed during round 11; its batteries have not run.
        assert seasons[12].status == "committed"

    async def test_a_pending_battery_defers_the_close_then_hands_over_mid_round(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        await self._season_11_open(app, client, session_maker, monkeypatch)
        await _open_round(session_maker, 12)

        # The boundary arrives before season 12's default battery passed:
        # season 11 keeps serving instead of closing into nothing.
        notes = await _tick(session_maker, 12 * _EPOCHS)
        assert any("season 11 v16: close deferred" in n for n in notes), notes
        seasons = {s.season_index: s for s in await _seasons(session_maker)}
        assert seasons[11].status == "open"
        assert seasons[12].status == "committed"
        deferral = (seasons[11].detail or {})["close_deferral"]
        assert deferral["at_round"] == 12 and deferral["rounds"] == 1
        assert "public default generator" in deferral["reason"]
        async with session_maker() as session:
            live = await dueling_mod.open_season(session, 16)
        assert live is not None and live.season_index == 11
        # Season 12's anchor block exists: its on-chain commitment settles
        # now, so nothing published from here on counts as pre-anchor.
        assert "anchor_passed_at" in (seasons[12].detail or {})
        assert seasons[12].commitment_publication != "pending"
        # Its duel seeds stay public past the schedule: later uploads sit out.
        assert dueling_mod.season_first_extended_at(seasons[11]) is not None
        # A repeated tick at the same reason and round does not churn.
        await _tick(session_maker, 12 * _EPOCHS + 1)
        again = {s.season_index: s for s in await _seasons(session_maker)}
        assert (again[11].detail or {})["close_deferral"] == deferral

        # The battery lands mid-round: the next tick closes 11 and opens 12
        # on round 12's open block.
        assert await _pass_batteries(client) == 1
        notes = await _tick(session_maker, 12 * _EPOCHS + 2)
        seasons = {s.season_index: s for s in await _seasons(session_maker)}
        assert seasons[11].status == "closed"
        assert (seasons[11].detail or {})["close_reason"] == "season ended"
        assert seasons[12].status == "open", notes
        assert seasons[12].anchor_block == 1000 + 12 * _EPOCHS * 360
        assert seasons[12].closes_at_round == 13
        assert seasons[13].status == "committed"

    async def test_a_round_that_ends_unready_keeps_the_season_until_a_fresh_one(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        await self._season_11_open(app, client, session_maker, monkeypatch)
        await _tick(session_maker, 12 * _EPOCHS)

        # Round 13 starts with season 12 never ready: it voids, season 11
        # stays open, and a fresh season commits for round 14.
        notes = await _tick(session_maker, 13 * _EPOCHS)
        seasons = {s.season_index: s for s in await _seasons(session_maker)}
        assert seasons[11].status == "open", notes
        assert seasons[12].status == "void"
        assert seasons[14].status == "committed"
        assert (seasons[11].detail or {})["close_deferral"]["rounds"] == 2
        async with session_maker() as session:
            window = await dueling_season_window(session, 16)
        assert window is not None and window.current == seasons[11].id

        # Its battery passes, and round 14's boundary hands over.
        assert await _pass_batteries(client) >= 1
        notes = await _tick(session_maker, 14 * _EPOCHS)
        seasons = {s.season_index: s for s in await _seasons(session_maker)}
        assert seasons[11].status == "closed", notes
        assert seasons[14].status == "open"

    async def _season_11(
        self, maker: async_sessionmaker[AsyncSession]
    ) -> DuelingSeason:
        [season] = [s for s in await _seasons(maker) if s.season_index == 11]
        return season

    async def test_an_audited_rotation_still_closes_at_the_boundary(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        await self._season_11_open(app, client, session_maker, monkeypatch)
        async with session_maker() as session, session.begin():
            season = await session.get(
                DuelingSeason, (await self._season_11(session_maker)).id
            )
            assert season is not None
            season.rotation_requested_at = datetime.now(UTC)
            season.rotation_immediate = False
            season.rotation_reason = "rotate out a bad generator"
            season.rotation_actor = "backroom:test"
        # Season 12's battery is still pending, but the operator asked.
        await _tick(session_maker, 12 * _EPOCHS)
        closed = await self._season_11(session_maker)
        assert closed.status == "closed"
        assert (closed.detail or {})["close_reason"] == (
            "rotated: rotate out a bad generator"
        )
        assert "close_deferral" not in (closed.detail or {})

    async def test_a_deferral_past_the_cap_closes_loudly(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        await self._season_11_open(app, client, session_maker, monkeypatch)
        async with session_maker() as session, session.begin():
            season = await session.get(
                DuelingSeason, (await self._season_11(session_maker)).id
            )
            assert season is not None
            season.detail = {
                **(season.detail or {}),
                "close_deferral": {
                    "first_deferred_at": datetime.now(UTC).isoformat(),
                    "open": True,
                    "at_round": 11,
                    "rounds": dueling_mod.MAX_DEFERRED_ROUNDS,
                    "reason": "earlier",
                },
            }
        await _tick(session_maker, 12 * _EPOCHS)
        closed = await self._season_11(session_maker)
        assert closed.status == "closed"
        assert (closed.detail or {})["close_reason"].startswith(
            f"season ended (successor not ready after "
            f"{dueling_mod.MAX_DEFERRED_ROUNDS} deferred round(s)"
        )


class TestSeasonHandoffWithIdleExtension:
    async def test_an_idle_extension_ends_the_deferral_episode(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Defer, battery passes, idle-extend, defer again: the cap counts the
        second wait from one, so quiet periods never accumulate toward it."""
        _install(app, session_maker)
        await _open_lane(client, epochs_per_round=_EPOCHS, dueling_enabled=True)
        _active(monkeypatch, 16)
        cohort = [await _seed_agent(session_maker, 1)]

        async def _cohort(*_args: Any) -> tuple[list[UUID], str]:
            return list(cohort), "continual_cohort"

        async def _queue(*_args: Any, **_kwargs: Any) -> dict:
            return {"queued": 0}

        import ditto.db.queries.score_retests as retests_mod

        monkeypatch.setattr(dueling_mod, "_rotation_cohort", _cohort)
        monkeypatch.setattr(retests_mod, "queue_dueling_rotation_retests", _queue)
        await _generator(
            session_maker,
            hotkey=_DEFAULT_KEY,
            owner="public-default",
            salt="default",
            public_default=True,
        )
        miner = await _generator(
            session_maker, hotkey=_MINER_KEY, owner="coldkey:a", salt="a"
        )
        await _scored_round(session_maker, [(miner, 0.4, 0.1)])
        await _tick(session_maker, _ROUND * _EPOCHS + 1)
        assert await _pass_batteries(client) == 1
        await _tick(session_maker, 11 * _EPOCHS)
        await _open_round(session_maker, 12)

        # Round 12: season 12's battery is pending, so the close defers.
        await _tick(session_maker, 12 * _EPOCHS)
        seasons = {s.season_index: s for s in await _seasons(session_maker)}
        first = (seasons[11].detail or {})["close_deferral"]
        assert first["open"] is True and first["rounds"] == 1

        # Mid-round the battery passes on the same pins: idle, so season 11
        # extends instead of handing over, and the episode ends.
        assert await _pass_batteries(client) == 1
        notes = await _tick(session_maker, 12 * _EPOCHS + 1)
        assert any("season 11 v16: extended to round 13 (idle" in n for n in notes)
        seasons = {s.season_index: s for s in await _seasons(session_maker)}
        assert seasons[11].status == "open"
        assert (seasons[11].detail or {})["close_deferral"]["open"] is False

        # Round 13: the next successor's battery is pending again. A new
        # episode starts at one, not two.
        await _tick(session_maker, 13 * _EPOCHS)
        seasons = {s.season_index: s for s in await _seasons(session_maker)}
        second = (seasons[11].detail or {})["close_deferral"]
        assert seasons[11].status == "open"
        assert second["open"] is True and second["rounds"] == 1
        assert second["episodes"] == 2 and second["episode_start_round"] == 13
        assert second["first_deferred_at"] == first["first_deferred_at"]


class TestAthClearRetest:
    """SN-486: clearing an ATH hold re-scores an agent whose scores left (or
    are leaving) the season window while it was held; the hold must not
    expire it."""

    async def _held(
        self,
        maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
        *,
        scored_season: int,
    ) -> tuple[UUID, UUID]:
        """A held v16 agent with a 3/3 quorum in season ``scored_season`` of
        the 30/31/32 sequence (32 open). Returns it and the open season."""
        from ditto.db.models import AthReview

        _active(monkeypatch, 16)
        default = await _generator(
            maker,
            hotkey=_DEFAULT_KEY,
            owner="public-default",
            salt="default",
            public_default=True,
        )
        seasons = await _season_sequence(maker, default)
        agent_id = await _seed_agent(maker, 70)
        async with maker() as session, session.begin():
            agent = await session.get(Agent, agent_id)
            assert agent is not None
            agent.status = AgentStatus.ATH_PENDING_REVIEW
            agent.review_reason = "copy hold under review"
            now = datetime.now(UTC)
            for validator in _CATCHUP_VALIDATORS:
                session.add(
                    _v16_score(
                        agent_id,
                        validator,
                        seasons[scored_season - 30],
                        composite=0.824,
                    )
                )
                session.add(
                    ValidatorTicket(
                        agent_id=agent_id,
                        validator_hotkey=validator,
                        bench_version=16,
                        slot_id="slot-0",
                        status=TicketStatus.SCORED,
                        purpose=TicketPurpose.CANONICAL_QUORUM,
                        purpose_revision=1,
                        issued_at=now,
                        deadline=now + timedelta(minutes=90),
                        attempt_count=1,
                        manual_retry_grants=0,
                        infra_retry_grants=0,
                        dueling_season_id=seasons[scored_season - 30],
                        slice_sha256="ab" * 32,
                    )
                )
            session.add(
                AthReview(
                    review_id=uuid4(),
                    agent_id=agent_id,
                    status="pending",
                    opened_at=datetime.now(UTC),
                    original_reason="copy hold under review",
                    original_policy_version=8,
                    original_evidence={"previous_status": "scored"},
                    algorithm_provenance={"reference_provenance": "test"},
                )
            )
        return agent_id, seasons[2]

    async def _clear(
        self, maker: async_sessionmaker[AsyncSession], agent_id: UUID
    ) -> Any:
        from ditto.api_models.admin_copy_review import AdminCopyReviewResolveRequest
        from ditto.api_server.endpoints.admin_copy_review import resolve_copy_review

        async with maker() as session:
            return await resolve_copy_review(
                agent_id,
                AdminCopyReviewResolveRequest(
                    resolution="clear", reason="false-positive copy hold"
                ),
                None,
                session,
                x_admin_actor="backroom:test",
            )

    async def test_clear_of_an_expired_agent_queues_a_free_retest(
        self,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from ditto.db.models import ScoreAuditEntry
        from ditto.db.queries.audit import EVENT_SCORE_RETEST_QUEUED
        from ditto.db.queries.dueling_season_expiry import (
            season_coverage,
            season_retest_states,
        )

        # Scored in 30, cleared while 32 is open: expired on clear (marlowe).
        agent_id, open_id = await self._held(
            session_maker, monkeypatch, scored_season=30
        )
        response = await self._clear(session_maker, agent_id)
        assert response.agent_status == "scored"
        retest = response.season_retest
        assert retest is not None and retest.error is None
        assert retest.queued == 3 and retest.skipped is None
        assert retest.catch_up_source == "ath_clear"
        assert retest.dueling_season_id == open_id and retest.bench_version == 16
        async with session_maker() as session:
            entries = list(
                await session.scalars(
                    select(ScoreAuditEntry).where(
                        ScoreAuditEntry.agent_id == agent_id,
                        ScoreAuditEntry.event == EVENT_SCORE_RETEST_QUEUED,
                    )
                )
            )
            coverage = await season_coverage(
                session, bench_version=16, agent_ids=[agent_id]
            )
            states = await season_retest_states(session, coverage.values())
        assert {e.validator_hotkey for e in entries} == set(_CATCHUP_VALIDATORS)
        for entry in entries:
            assert entry.payload["basis"] == DUELING_ROTATION_RETEST_BASIS
            assert entry.payload["catch_up_source"] == "ath_clear"
            assert entry.payload["actor"] == "platform:ath-clear-retest"
            assert entry.payload["dueling_season_id"] == str(open_id)
            assert entry.payload["ath_review_id"]
        assert states[agent_id].state == "queued"
        assert states[agent_id].reason == "ath_clear"

        # It promotes like any rotation re-test.
        async with session_maker() as session, session.begin():
            ticket = await activate_next_score_retest(
                session,
                validator_hotkey=_CATCHUP_VALIDATORS[0],
                now=datetime.now(UTC),
                supports_version=lambda version: version == 16,
                required_basis=DUELING_ROTATION_RETEST_BASIS,
                allow_parallel_ordinary=True,
                allow_parallel_contract_retests=True,
            )
            assert ticket is not None and ticket.agent_id == agent_id

    async def test_caller_metadata_cannot_replace_the_idempotency_key(
        self,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from ditto.db.models import ScoreAuditEntry
        from ditto.db.queries.audit import EVENT_SCORE_RETEST_QUEUED
        from ditto.db.queries.score_retests import rotation_request_id

        agent_id, open_id = await self._held(
            session_maker, monkeypatch, scored_season=30
        )
        for _attempt in range(2):
            async with session_maker() as session, session.begin():
                await queue_dueling_rotation_retests(
                    session,
                    season_id=open_id,
                    bench_version=16,
                    cohort=[agent_id],
                    now=datetime.now(UTC),
                    catch_up=True,
                    catch_up_source="ath_clear",
                    extra_payload={"request_id": "spoofed", "actor": "spoofed"},
                )
        async with session_maker() as session:
            entries = list(
                await session.scalars(
                    select(ScoreAuditEntry).where(
                        ScoreAuditEntry.agent_id == agent_id,
                        ScoreAuditEntry.event == EVENT_SCORE_RETEST_QUEUED,
                    )
                )
            )
        # Queued once per validator, never re-queued on the second call.
        assert len(entries) == len(_CATCHUP_VALIDATORS)
        for entry in entries:
            assert entry.validator_hotkey is not None
            assert entry.payload["request_id"] == str(
                rotation_request_id(open_id, agent_id, entry.validator_hotkey)
            )
            assert entry.payload["actor"] == "platform:ath-clear-retest"

    async def test_clear_of_a_provisional_agent_also_queues(
        self,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # Scored in 31 (provisional): it would expire at the next boundary.
        agent_id, _open_id = await self._held(
            session_maker, monkeypatch, scored_season=31
        )
        response = await self._clear(session_maker, agent_id)
        assert response.season_retest is not None
        assert response.season_retest.queued == 3

    async def test_clear_with_a_current_quorum_queues_nothing(
        self,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        agent_id, _open_id = await self._held(
            session_maker, monkeypatch, scored_season=32
        )
        response = await self._clear(session_maker, agent_id)
        assert response.season_retest is not None
        assert response.season_retest.queued == 0
        assert (
            response.season_retest.skipped
            == "its quorum is already from the open season"
        )

    async def test_reject_queues_nothing_and_below_floor_versions_skip(
        self,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from ditto.api_models.admin_copy_review import AdminCopyReviewResolveRequest
        from ditto.api_server.endpoints.admin_copy_review import resolve_copy_review

        agent_id, _open_id = await self._held(
            session_maker, monkeypatch, scored_season=30
        )
        async with session_maker() as session:
            rejected = await resolve_copy_review(
                agent_id,
                AdminCopyReviewResolveRequest(
                    resolution="reject", reason="confirmed copied implementation"
                ),
                None,
                session,
                x_admin_actor="backroom:test",
            )
        assert rejected.season_retest is None

        _active(monkeypatch, 15)
        async with session_maker() as session, session.begin():
            outcome = await dueling_mod.queue_cleared_hold_retest(
                session, agent_id=agent_id, review_id=uuid4(), now=datetime.now(UTC)
            )
        assert outcome["queued"] == 0 and "skipped" in outcome


class TestDuelingWorkKindFilterAndSlicePrewarm:
    """Dedicated slice-worker kind filtering and proactive slice pre-warming."""

    async def test_dueling_work_kind_filters_without_mutating_heartbeat(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from ditto.api_server.generator_scorer_capability import live_scorer

        _install(app, session_maker)
        _active(monkeypatch, 16)
        await _open_lane(client, epochs_per_round=_EPOCHS, dueling_enabled=True)
        default = await _generator(
            session_maker,
            hotkey=_DEFAULT_KEY,
            owner="",
            salt="def-wk",
            public_default=True,
        )
        await _scored_round(session_maker, [(default, 0.5, 0.0)])
        await _tick(session_maker, _ROUND * _EPOCHS)

        # Committed season has a pending battery, no pending slices yet.
        slice_poll = await client.get(
            _WORK,
            headers=_SCORER,
            params={**_POLL, "scorer_id": "wk-scorer", "work_kind": "slice"},
        )
        assert slice_poll.status_code == 200, slice_poll.text
        assert slice_poll.json()["work"] is None

        # Heartbeat still records both kinds advertised by the scorer.
        async with session_maker() as session:
            cap = await live_scorer(session, now=datetime.now(UTC))
        assert cap is not None
        assert set(cap.dueling_work_kinds or ()) == {"battery", "slice"}

        # Requesting work_kind=battery leases the battery.
        battery_poll = await client.get(
            _WORK,
            headers=_SCORER,
            params={**_POLL, "scorer_id": "wk-scorer", "work_kind": "battery"},
        )
        assert battery_poll.status_code == 200, battery_poll.text
        work = battery_poll.json()["work"]
        assert work is not None and work["kind"] == "battery"

    async def test_prewarm_dueling_slices_enqueues_waiting_agents_idempotently(
        self,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        from ditto.api_models.agent_status import AgentStatus
        from ditto.api_models.screener import SCREENING_POLICY_VERSION
        from ditto.api_server.dueling_seasons import (
            MAX_PENDING_SLICES,
            prewarm_dueling_slices,
        )
        from ditto.api_server.onchain_seed import derive_validator_seed
        from ditto.db.models import Agent, BenchmarkDataset
        from ditto.tests.api_server.endpoints.test_validator import (
            _ACCEPTING_CAPACITY,
            _KEYPAIRS,
            _V7_STACK,
            _seed_validator_heartbeat,
        )
        from ditto.tests.api_server.endpoints.test_validator_dueling_fast_fail import (
            _v16_capabilities,
        )

        now = datetime.now(UTC)
        season_id = uuid4()
        agent_id = uuid4()
        caps = _v16_capabilities(now=now)
        for kp in _KEYPAIRS[:2]:
            await _seed_validator_heartbeat(
                session_maker,
                keypair=kp,
                protocol_version=30,
                capabilities=caps,
                stack=_V7_STACK,
                benchmark_capacity=_ACCEPTING_CAPACITY,
            )
        async with session_maker() as session, session.begin():
            session.add(
                DuelingSeason(
                    id=season_id,
                    bench_version=16,
                    season_index=40,
                    shadow=False,
                    status="open",
                    commitment="a" * 64,
                    secret=b"\x01" * 32,
                    anchor_block=200,
                    anchor_block_hash=_BLOCK,
                    season_seed="b" * 64,
                    columns=[{"column_id": "c0"}],
                    committed_at=now,
                    opened_at=now,
                    rounds_per_season=1,
                    closes_at_round=41,
                    settings_revision=1,
                    commitment_publication="disabled",
                )
            )
            session.add(
                Agent(
                    agent_id=agent_id,
                    miner_hotkey=_MINER_KEY,
                    name="prewarm-candidate",
                    sha256="c" * 64,
                    status=AgentStatus.EVALUATING,
                    created_at=now - timedelta(minutes=5),
                    screening_policy_version=SCREENING_POLICY_VERSION,
                    screened_image_sha256="1" * 64,
                    screened_image_size_bytes=1024,
                    screened_image_id="sha256:" + "1" * 64,
                    screened_image_ref="registry.example/ditto:v16",
                    screened_image_upload_id=uuid4(),
                    screened_image_verified_at=now - timedelta(minutes=4),
                    dataset_seed=42,
                    dataset_sha256="2" * 64,
                    dataset_run_size="full",
                    dataset_seed_block=1000,
                    dataset_seed_block_hash=_BLOCK,
                )
            )
            await session.flush()
            session.add(
                BenchmarkDataset(
                    agent_id=agent_id,
                    bench_version=16,
                    seed=42,
                    sha256="2" * 64,
                    run_size="full",
                    seed_block=1000,
                    seed_block_hash=_BLOCK,
                )
            )

        async with session_maker() as session, session.begin():
            queued_first = await prewarm_dueling_slices(session, now=now)
        assert queued_first == 2

        expected_seeds = {
            derive_validator_seed(_BLOCK, agent_id, kp.ss58_address)
            for kp in _KEYPAIRS[:2]
        }
        async with session_maker() as session:
            rows = list(
                await session.scalars(
                    select(DuelingSlicePreparation).where(
                        DuelingSlicePreparation.season_id == season_id
                    )
                )
            )
        assert {int(row.run_seed) for row in rows} == expected_seeds
        assert all(
            row.status == "pending" and row.requested_by == "prewarm" for row in rows
        )

        # Second pass is idempotent: zero duplicates inserted.
        async with session_maker() as session, session.begin():
            queued_second = await prewarm_dueling_slices(session, now=now)
        assert queued_second == 0

        # Backlog ceiling is respected: prewarm caps at half MAX_PENDING_SLICES
        # so on-demand validator leases always retain admission headroom.
        async with session_maker() as session, session.begin():
            for idx in range(MAX_PENDING_SLICES // 2):
                session.add(
                    DuelingSlicePreparation(
                        id=uuid4(),
                        season_id=season_id,
                        run_seed=900_000 + idx,
                        status="pending",
                        attempts=0,
                        requested_by="lease",
                        created_at=now,
                    )
                )
        async with session_maker() as session, session.begin():
            queued_capped = await prewarm_dueling_slices(session, now=now)
        assert queued_capped == 0

    async def test_prewarm_skips_already_leased_pairs_and_ensure_queues_and_promotes(
        self,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        from ditto.api_models.agent_status import AgentStatus
        from ditto.api_models.screener import SCREENING_POLICY_VERSION
        from ditto.api_models.ticket_status import TicketPurpose, TicketStatus
        from ditto.api_server.dueling_seasons import (
            ensure_dueling_slice_queued,
            prewarm_dueling_slices,
        )
        from ditto.api_server.onchain_seed import derive_validator_seed
        from ditto.db.models import Agent, BenchmarkDataset, ValidatorTicket
        from ditto.tests.api_server.endpoints.test_validator import (
            _ACCEPTING_CAPACITY,
            _KEYPAIRS,
            _V7_STACK,
            _seed_validator_heartbeat,
        )
        from ditto.tests.api_server.endpoints.test_validator_dueling_fast_fail import (
            _v16_capabilities,
        )

        now = datetime.now(UTC)
        season_id = uuid4()
        agent_id = uuid4()
        caps = _v16_capabilities(now=now)
        for kp in _KEYPAIRS[:2]:
            await _seed_validator_heartbeat(
                session_maker,
                keypair=kp,
                protocol_version=30,
                capabilities=caps,
                stack=_V7_STACK,
                benchmark_capacity=_ACCEPTING_CAPACITY,
            )
        leased_hotkey = _KEYPAIRS[0].ss58_address
        free_hotkey = _KEYPAIRS[1].ss58_address
        async with session_maker() as session, session.begin():
            session.add(
                DuelingSeason(
                    id=season_id,
                    bench_version=16,
                    season_index=41,
                    shadow=False,
                    status="open",
                    commitment="a" * 64,
                    secret=b"\x01" * 32,
                    anchor_block=200,
                    anchor_block_hash=_BLOCK,
                    season_seed="b" * 64,
                    columns=[{"column_id": "c0"}],
                    committed_at=now,
                    opened_at=now,
                    rounds_per_season=1,
                    closes_at_round=42,
                    settings_revision=1,
                    commitment_publication="disabled",
                )
            )
            session.add(
                Agent(
                    agent_id=agent_id,
                    miner_hotkey=_MINER_KEY,
                    name="prewarm-partial-lease",
                    sha256="c" * 64,
                    status=AgentStatus.EVALUATING,
                    created_at=now - timedelta(minutes=5),
                    screening_policy_version=SCREENING_POLICY_VERSION,
                    screened_image_sha256="1" * 64,
                    screened_image_size_bytes=1024,
                    screened_image_id="sha256:" + "1" * 64,
                    screened_image_ref="registry.example/ditto:v16",
                    screened_image_upload_id=uuid4(),
                    screened_image_verified_at=now - timedelta(minutes=4),
                    dataset_seed=42,
                    dataset_sha256="2" * 64,
                    dataset_run_size="full",
                    dataset_seed_block=1000,
                    dataset_seed_block_hash=_BLOCK,
                )
            )
            await session.flush()
            session.add(
                BenchmarkDataset(
                    agent_id=agent_id,
                    bench_version=16,
                    seed=42,
                    sha256="2" * 64,
                    run_size="full",
                    seed_block=1000,
                    seed_block_hash=_BLOCK,
                )
            )
            session.add(
                ValidatorTicket(
                    agent_id=agent_id,
                    validator_hotkey=leased_hotkey,
                    slot_id="slot-0",
                    status=TicketStatus.ISSUED,
                    purpose=TicketPurpose.CANONICAL_QUORUM,
                    purpose_revision=1,
                    issued_at=now - timedelta(minutes=2),
                    deadline=now + timedelta(hours=2),
                    bench_version=16,
                    attempt_count=1,
                )
            )

        # Prewarm queues only the free validator's seed, skipping the leased pair.
        async with session_maker() as session, session.begin():
            queued = await prewarm_dueling_slices(session, now=now)
        assert queued == 1
        free_seed = derive_validator_seed(_BLOCK, agent_id, free_hotkey)
        async with session_maker() as session:
            rows = list(
                await session.scalars(
                    select(DuelingSlicePreparation).where(
                        DuelingSlicePreparation.season_id == season_id
                    )
                )
            )
        assert len(rows) == 1
        assert int(rows[0].run_seed) == free_seed
        assert rows[0].requested_by == "prewarm"

        # ensure_dueling_slice_queued promotes the pending prewarm row to lease,
        # and queues an unreserved seed directly at lease_priority.
        promoted_status = await ensure_dueling_slice_queued(
            session_maker, bench_version=16, run_seed=free_seed, now=now
        )
        assert promoted_status == "promoted"
        new_seed = 777_888_999
        queued_status = await ensure_dueling_slice_queued(
            session_maker,
            bench_version=16,
            run_seed=new_seed,
            now=now,
            priority=True,
        )
        assert queued_status == "queued"
        async with session_maker() as session:
            promoted_row = await session.scalar(
                select(DuelingSlicePreparation).where(
                    DuelingSlicePreparation.season_id == season_id,
                    DuelingSlicePreparation.run_seed == free_seed,
                )
            )
            queued_row = await session.scalar(
                select(DuelingSlicePreparation).where(
                    DuelingSlicePreparation.season_id == season_id,
                    DuelingSlicePreparation.run_seed == new_seed,
                )
            )
        assert promoted_row is not None and promoted_row.requested_by == "lease"
        assert queued_row is not None and queued_row.requested_by == "lease_priority"

    async def test_closed_season_pending_slices_are_pruned_and_never_leased(
        self,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        from ditto.api_server.dueling_seasons import (
            _open_pending_slice_count,
            _prune_closed_season_pending_slices,
            lease_slice_work,
        )

        now = datetime.now(UTC)
        closed_id = uuid4()
        open_id = uuid4()
        default = await _generator(
            session_maker,
            hotkey=_DEFAULT_KEY,
            owner="",
            salt="def-closed-prune",
            public_default=True,
        )
        col = {
            "column_id": "c0",
            "submission_id": str(default.submission_id),
            "miner_hotkey": default.miner_hotkey,
            "owner_key": "",
            "source_sha256": default.source_sha256,
            "grading_bench_version": 16,
            "public_default": True,
        }
        fb = {
            "submission_id": str(default.submission_id),
            "miner_hotkey": default.miner_hotkey,
            "source_sha256": default.source_sha256,
        }
        async with session_maker() as session, session.begin():
            session.add_all(
                [
                    DuelingSeason(
                        id=closed_id,
                        bench_version=16,
                        season_index=50,
                        shadow=False,
                        status="closed",
                        commitment="a" * 64,
                        secret=b"\x01" * 32,
                        anchor_block=200,
                        anchor_block_hash=_BLOCK,
                        season_seed="b" * 64,
                        columns=[col],
                        detail={"fallback": fb},
                        committed_at=now - timedelta(hours=5),
                        opened_at=now - timedelta(hours=5),
                        closed_at=now - timedelta(hours=1),
                        rounds_per_season=1,
                        closes_at_round=51,
                        settings_revision=1,
                        commitment_publication="disabled",
                    ),
                    DuelingSeason(
                        id=open_id,
                        bench_version=16,
                        season_index=51,
                        shadow=False,
                        status="open",
                        commitment="c" * 64,
                        secret=b"\x02" * 32,
                        anchor_block=201,
                        anchor_block_hash=_BLOCK,
                        season_seed="d" * 64,
                        columns=[col],
                        detail={"fallback": fb},
                        committed_at=now - timedelta(hours=1),
                        opened_at=now - timedelta(hours=1),
                        rounds_per_season=1,
                        closes_at_round=52,
                        settings_revision=1,
                        commitment_publication="disabled",
                    ),
                    DuelingSlicePreparation(
                        id=uuid4(),
                        season_id=closed_id,
                        run_seed=111,
                        status="pending",
                        attempts=0,
                        requested_by="prewarm",
                        created_at=now - timedelta(hours=2),
                    ),
                    DuelingSlicePreparation(
                        id=uuid4(),
                        season_id=open_id,
                        run_seed=222,
                        status="pending",
                        attempts=0,
                        requested_by="lease",
                        created_at=now - timedelta(minutes=1),
                    ),
                ]
            )

        async with session_maker() as session, session.begin():
            assert await _open_pending_slice_count(session) == 1
            work = await lease_slice_work(session, now=now)
            assert work is not None
            assert work.season_id == open_id
            assert work.run_seed == 222
            pruned = await _prune_closed_season_pending_slices(session, now=now)
            assert pruned == 1

    async def test_lease_slice_work_prioritizes_live_leases_and_promotes_prewarm(
        self,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        """lease_slice_work must build rotation (lease_priority) and ordinary
        (lease) validator demand ahead of older speculative prewarm slices, and
        resolve_dueling_slice must promote pending prewarm rows on live demand.
        """
        from ditto.api_server.dueling_seasons import (
            _prune_closed_season_pending_slices,
            lease_slice_work,
        )

        now = datetime.now(UTC)
        season_id = uuid4()
        closed_id = uuid4()
        default = await _generator(
            session_maker,
            hotkey=_DEFAULT_KEY,
            owner="",
            salt="def-priority-order",
            public_default=True,
        )
        col = {
            "column_id": "c0",
            "submission_id": str(default.submission_id),
            "miner_hotkey": default.miner_hotkey,
            "owner_key": "",
            "source_sha256": default.source_sha256,
            "grading_bench_version": 16,
            "public_default": True,
        }
        fb = {
            "submission_id": str(default.submission_id),
            "miner_hotkey": default.miner_hotkey,
            "source_sha256": default.source_sha256,
        }
        async with session_maker() as session, session.begin():
            session.add_all(
                [
                    DuelingSeason(
                        id=closed_id,
                        bench_version=16,
                        season_index=59,
                        shadow=False,
                        status="closed",
                        commitment="a" * 64,
                        secret=b"\x01" * 32,
                        anchor_block=190,
                        anchor_block_hash=_BLOCK,
                        season_seed="b" * 64,
                        columns=[col],
                        detail={"fallback": fb},
                        committed_at=now - timedelta(hours=5),
                        opened_at=now - timedelta(hours=5),
                        closed_at=now - timedelta(hours=1),
                        rounds_per_season=1,
                        closes_at_round=60,
                        settings_revision=1,
                        commitment_publication="disabled",
                    ),
                    DuelingSeason(
                        id=season_id,
                        bench_version=16,
                        season_index=60,
                        shadow=False,
                        status="open",
                        commitment="c" * 64,
                        secret=b"\x02" * 32,
                        anchor_block=201,
                        anchor_block_hash=_BLOCK,
                        season_seed="d" * 64,
                        columns=[col],
                        detail={"fallback": fb},
                        committed_at=now - timedelta(hours=1),
                        opened_at=now - timedelta(hours=1),
                        rounds_per_season=1,
                        closes_at_round=61,
                        settings_revision=1,
                        commitment_publication="disabled",
                    ),
                    # Retried pending + expired leased on closed season must prune.
                    DuelingSlicePreparation(
                        id=uuid4(),
                        season_id=closed_id,
                        run_seed=10,
                        status="pending",
                        attempts=1,
                        requested_by="lease",
                        created_at=now - timedelta(hours=4),
                    ),
                    DuelingSlicePreparation(
                        id=uuid4(),
                        season_id=closed_id,
                        run_seed=11,
                        status="leased",
                        lease_id=uuid4(),
                        lease_expires_at=now - timedelta(minutes=5),
                        attempts=1,
                        requested_by="lease",
                        created_at=now - timedelta(hours=4),
                    ),
                    # Open season: oldest is prewarm, then lease, then
                    # lease_priority, newest becomes season_duel (preempts all).
                    DuelingSlicePreparation(
                        id=uuid4(),
                        season_id=season_id,
                        run_seed=100,
                        status="pending",
                        attempts=0,
                        requested_by="prewarm",
                        created_at=now - timedelta(minutes=30),
                    ),
                    DuelingSlicePreparation(
                        id=uuid4(),
                        season_id=season_id,
                        run_seed=200,
                        status="pending",
                        attempts=0,
                        requested_by="prewarm",
                        created_at=now - timedelta(minutes=20),
                    ),
                    DuelingSlicePreparation(
                        id=uuid4(),
                        season_id=season_id,
                        run_seed=300,
                        status="pending",
                        attempts=0,
                        requested_by="prewarm",
                        created_at=now - timedelta(minutes=10),
                    ),
                    DuelingSlicePreparation(
                        id=uuid4(),
                        season_id=season_id,
                        run_seed=400,
                        status="pending",
                        attempts=0,
                        requested_by=None,
                        created_at=now - timedelta(minutes=5),
                    ),
                ]
            )

        with pytest.raises(DuelingSliceUnavailable):
            await resolve_dueling_slice(
                session_maker,
                bench_version=16,
                run_seed=200,
                pinned_season_id=None,
                pinned_slice_sha256=None,
                now=now,
                priority=False,
            )
        with pytest.raises(DuelingSliceUnavailable):
            await resolve_dueling_slice(
                session_maker,
                bench_version=16,
                run_seed=300,
                pinned_season_id=None,
                pinned_slice_sha256=None,
                now=now,
                priority=True,
            )
        # Ordinary lease must never downgrade an already-promoted lease_priority row.
        with pytest.raises(DuelingSliceUnavailable):
            await resolve_dueling_slice(
                session_maker,
                bench_version=16,
                run_seed=300,
                pinned_season_id=None,
                pinned_slice_sha256=None,
                now=now,
                priority=False,
            )
        # Monotonic upgrade: NULL -> lease -> lease_priority -> season_duel,
        # and neither lease_priority nor lease may demote season_duel.
        with pytest.raises(DuelingSliceUnavailable):
            await resolve_dueling_slice(
                session_maker,
                bench_version=16,
                run_seed=400,
                pinned_season_id=None,
                pinned_slice_sha256=None,
                now=now,
                priority=False,
            )
        with pytest.raises(DuelingSliceUnavailable):
            await resolve_dueling_slice(
                session_maker,
                bench_version=16,
                run_seed=400,
                pinned_season_id=None,
                pinned_slice_sha256=None,
                now=now,
                priority=True,
            )
        with pytest.raises(DuelingSliceUnavailable):
            await resolve_dueling_slice(
                session_maker,
                bench_version=16,
                run_seed=400,
                pinned_season_id=None,
                pinned_slice_sha256=None,
                now=now,
                priority=True,
                season_duel=True,
            )
        with pytest.raises(DuelingSliceUnavailable):
            await resolve_dueling_slice(
                session_maker,
                bench_version=16,
                run_seed=400,
                pinned_season_id=None,
                pinned_slice_sha256=None,
                now=now,
                priority=True,
                season_duel=False,
            )
        with pytest.raises(DuelingSliceUnavailable):
            await resolve_dueling_slice(
                session_maker,
                bench_version=16,
                run_seed=400,
                pinned_season_id=None,
                pinned_slice_sha256=None,
                now=now,
                priority=False,
                season_duel=False,
            )

        async with session_maker() as session:
            requested_by_by_seed = {
                int(row.run_seed): row.requested_by
                for row in await session.scalars(
                    select(DuelingSlicePreparation).where(
                        DuelingSlicePreparation.season_id == season_id
                    )
                )
            }
        assert requested_by_by_seed == {
            100: "prewarm",
            200: "lease",
            300: "lease_priority",
            400: "season_duel",
        }

        async with session_maker() as session, session.begin():
            pruned = await _prune_closed_season_pending_slices(session, now=now)
            assert pruned == 2
            first = await lease_slice_work(session, now=now)
            second = await lease_slice_work(session, now=now)
            third = await lease_slice_work(session, now=now)
            fourth = await lease_slice_work(session, now=now)
            assert first is not None and first.run_seed == 400
            assert second is not None and second.run_seed == 300
            assert third is not None and third.run_seed == 200
            assert fourth is not None and fourth.run_seed == 100

    async def test_prewarm_dueling_slices_grace_guard_and_season_duel_promotion(
        self,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        """During ROTATION_ANCHOR_GRACE on a non-shadow season with
        rotation_seeds_active, prewarm_dueling_slices must NOT insert canonical
        rotation seeds (leaving headroom for ordinary EVALUATING agents). Once
        the anchor pins, shared duel seeds are inserted and promoted as
        ``season_duel``."""
        from ditto.api_models.continual_retest_settings import ContinualRetestSettings
        from ditto.api_models.screener import SCREENING_POLICY_VERSION
        from ditto.api_server.dueling_seasons import (
            PREWARM_DUELING_PENDING_CAP,
            prewarm_dueling_slices,
        )
        from ditto.api_server.onchain_seed import derive_validator_seed
        from ditto.api_server.rotation_duel_seeds import ROTATION_ANCHOR_GRACE
        from ditto.api_server.season_duel import season_duel_seeds
        from ditto.db.models import (
            BenchmarkDataset,
            ConfirmationSeedAnchor,
        )
        from ditto.db.queries.audit import (
            EVENT_SCORE_RETEST_QUEUED,
            append_audit_entry,
        )
        from ditto.db.queries.continual_retest_settings import (
            GLOBAL_SCOPE,
            insert_continual_retest_settings_revision,
        )
        from ditto.tests.api_server.endpoints.test_validator import (
            _ACCEPTING_CAPACITY,
            _KEYPAIRS,
            _V7_STACK,
            _seed_validator_heartbeat,
        )
        from ditto.tests.api_server.endpoints.test_validator_dueling_fast_fail import (
            _v16_capabilities,
        )

        now = datetime.now(UTC)
        opened_at = now - timedelta(minutes=5)
        season_id = uuid4()
        rot_agent_id = uuid4()
        eval_agent_id = uuid4()
        champion_id = rot_agent_id
        val_hotkey = _KEYPAIRS[0].ss58_address

        await _seed_validator_heartbeat(
            session_maker,
            keypair=_KEYPAIRS[0],
            protocol_version=35,
            capabilities=_v16_capabilities(now=now),
            stack=_V7_STACK,
            benchmark_capacity=_ACCEPTING_CAPACITY,
        )

        retest_cfg = ContinualRetestSettings(
            retest_mode="season_duel",
            season_duel_rotation_seeds=True,
            season_duel_seeds=3,
        )
        async with session_maker() as session, session.begin():
            await insert_continual_retest_settings_revision(
                session,
                parent_revision=0,
                scope=GLOBAL_SCOPE,
                settings=retest_cfg.model_dump(mode="json"),
                checksum="a" * 64,
                reason="enable season duel rotation seeds",
                actor="test",
            )
            session.add(
                DuelingSeason(
                    id=season_id,
                    bench_version=16,
                    season_index=70,
                    shadow=False,
                    status="open",
                    commitment="a" * 64,
                    secret=b"\x01" * 32,
                    anchor_block=200,
                    anchor_block_hash=_BLOCK,
                    season_seed="b" * 64,
                    columns=[{"column_id": "c0"}],
                    committed_at=opened_at - timedelta(hours=1),
                    opened_at=opened_at,
                    rounds_per_season=1,
                    closes_at_round=71,
                    settings_revision=1,
                    commitment_publication="disabled",
                )
            )
            for aid, name, status, hotkey in (
                (rot_agent_id, "rot-agent", AgentStatus.SCORED, _MINER_KEY),
                (eval_agent_id, "eval-agent", AgentStatus.EVALUATING, _WEAK_KEY),
            ):
                session.add(
                    Agent(
                        agent_id=aid,
                        miner_hotkey=hotkey,
                        name=name,
                        sha256="c" * 64,
                        status=status,
                        created_at=opened_at - timedelta(minutes=10),
                        screening_policy_version=SCREENING_POLICY_VERSION,
                        screened_image_sha256="1" * 64,
                        screened_image_size_bytes=1024,
                        screened_image_id="sha256:" + "1" * 64,
                        screened_image_ref="registry.example/ditto:v16",
                        screened_image_upload_id=uuid4(),
                        screened_image_verified_at=opened_at - timedelta(minutes=9),
                        dataset_seed=42,
                        dataset_sha256="2" * 64,
                        dataset_run_size="full",
                        dataset_seed_block=1000,
                        dataset_seed_block_hash=_BLOCK,
                    )
                )
                await session.flush()
                session.add(
                    BenchmarkDataset(
                        agent_id=aid,
                        bench_version=16,
                        seed=42,
                        sha256="2" * 64,
                        run_size="full",
                        seed_block=1000,
                        seed_block_hash=_BLOCK,
                    )
                )
            await append_audit_entry(
                session,
                agent_id=rot_agent_id,
                validator_hotkey=val_hotkey,
                event=EVENT_SCORE_RETEST_QUEUED,
                payload={
                    "request_id": str(uuid4()),
                    "basis": DUELING_ROTATION_RETEST_BASIS,
                    "bench_version": 16,
                    "run_id": "run-prev",
                    "dueling_season_id": str(season_id),
                    "actor": "platform:dueling-season",
                    "reason": "season open",
                },
                recorded_at=opened_at,
            )

        rot_canonical_seed = derive_validator_seed(_BLOCK, rot_agent_id, val_hotkey)
        eval_canonical_seed = derive_validator_seed(_BLOCK, eval_agent_id, val_hotkey)

        # 1. Within ROTATION_ANCHOR_GRACE with unpinned anchor: skip canonical
        # rotation seed, but still prewarm ordinary EVALUATING agent.
        async with session_maker() as session, session.begin():
            queued_grace = await prewarm_dueling_slices(session, now=now)
        assert queued_grace == 1
        async with session_maker() as session:
            rows = {
                int(row.run_seed): row.requested_by
                for row in await session.scalars(
                    select(DuelingSlicePreparation).where(
                        DuelingSlicePreparation.season_id == season_id
                    )
                )
            }
        assert rows == {eval_canonical_seed: "prewarm"}
        assert rot_canonical_seed not in rows

        # 2. Past ROTATION_ANCHOR_GRACE with still-unpinned anchor: canonical
        # rotation fallback seed IS prewarmed.
        async with session_maker() as session, session.begin():
            season_row = await session.get(DuelingSeason, season_id)
            assert season_row is not None
            season_row.opened_at = now - ROTATION_ANCHOR_GRACE - timedelta(seconds=1)
        async with session_maker() as session, session.begin():
            queued_post_grace = await prewarm_dueling_slices(session, now=now)
        assert queued_post_grace == 1
        async with session_maker() as session:
            rows_post = {
                int(row.run_seed): row.requested_by
                for row in await session.scalars(
                    select(DuelingSlicePreparation).where(
                        DuelingSlicePreparation.season_id == season_id
                    )
                )
            }
        assert rows_post[rot_canonical_seed] == "prewarm"

        # 3. Once the season anchor pins: prewarm inserts missing shared duel
        # seeds with requested_by="season_duel" AND promotes any pre-existing
        # pending shared duel seed row to "season_duel".
        anchor_hash = "0x" + "5e" * 32
        duel_seeds = [
            int(s)
            for s in season_duel_seeds(
                champion_id,
                version=16,
                count=3,
                block_hash=anchor_hash,
                allow_fresh_seeds=True,
            )
        ]
        async with session_maker() as session, session.begin():
            session.add(
                ConfirmationSeedAnchor(
                    champion_agent_id=champion_id,
                    bench_version=16,
                    season_key=season_id,
                    ready_block=190,
                    anchor_block=200,
                    anchor_block_hash=anchor_hash,
                    pinned_at=now,
                )
            )
            # Pre-seed duel_seeds[0] at a lower priority to verify promotion.
            session.add(
                DuelingSlicePreparation(
                    id=uuid4(),
                    season_id=season_id,
                    run_seed=duel_seeds[0],
                    status="pending",
                    attempts=0,
                    requested_by="lease_priority",
                    created_at=now - timedelta(minutes=1),
                )
            )

        async with session_maker() as session, session.begin():
            queued_pinned = await prewarm_dueling_slices(session, now=now)
        assert queued_pinned == 2
        async with session_maker() as session:
            duel_rows = {
                int(row.run_seed): row.requested_by
                for row in await session.scalars(
                    select(DuelingSlicePreparation).where(
                        DuelingSlicePreparation.season_id == season_id,
                        DuelingSlicePreparation.run_seed.in_(duel_seeds),
                    )
                )
            }
        assert duel_rows == dict.fromkeys(duel_seeds, "season_duel")

        # 4. Even when the prewarm pending cap is full, prewarm still promotes
        # an existing lower-priority pending duel seed without inserting more.
        async with session_maker() as session, session.begin():
            row0 = await session.scalar(
                select(DuelingSlicePreparation).where(
                    DuelingSlicePreparation.season_id == season_id,
                    DuelingSlicePreparation.run_seed == duel_seeds[0],
                )
            )
            assert row0 is not None
            row0.requested_by = "prewarm"
            for idx in range(PREWARM_DUELING_PENDING_CAP):
                session.add(
                    DuelingSlicePreparation(
                        id=uuid4(),
                        season_id=season_id,
                        run_seed=800_000 + idx,
                        status="pending",
                        attempts=0,
                        requested_by="lease",
                        created_at=now,
                    )
                )
        async with session_maker() as session, session.begin():
            queued_full = await prewarm_dueling_slices(session, now=now)
        assert queued_full == 0
        async with session_maker() as session:
            promoted_row0 = await session.scalar(
                select(DuelingSlicePreparation).where(
                    DuelingSlicePreparation.season_id == season_id,
                    DuelingSlicePreparation.run_seed == duel_seeds[0],
                )
            )
        assert promoted_row0 is not None and promoted_row0.requested_by == "season_duel"

    async def test_queue_stale_quorum_retests_refreshes_only_expired_season_scores(
        self,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        """Finalizing with 1 score from an expired season and 2 inside the
        active 2-season window must queue a free rotation re-test ONLY for the
        expired-season validator, while an agent with 3/3 in-window scores is
        skipped."""
        from ditto.api_server.dueling_seasons import queue_stale_quorum_retests
        from ditto.db.models import Score, ScoreAuditEntry
        from ditto.db.queries.audit import EVENT_SCORE_RETEST_QUEUED
        from ditto.db.queries.score_retests import (
            CATCH_UP_SOURCE_STALE_QUORUM,
            DUELING_ROTATION_RETEST_BASIS,
        )

        now = datetime.now(UTC)
        expired_id, prior_id, open_id = uuid4(), uuid4(), uuid4()
        default = await _generator(
            session_maker,
            hotkey=_DEFAULT_KEY,
            owner="",
            salt="def-stale-quorum",
            public_default=True,
        )
        col = {
            "column_id": "c0",
            "submission_id": str(default.submission_id),
            "miner_hotkey": default.miner_hotkey,
            "owner_key": "",
            "source_sha256": default.source_sha256,
            "grading_bench_version": 16,
            "public_default": True,
        }
        fb = {
            "submission_id": str(default.submission_id),
            "miner_hotkey": default.miner_hotkey,
            "source_sha256": default.source_sha256,
        }
        stale_agent = await _seed_agent(session_maker, 910)
        fresh_agent = await _seed_agent(session_maker, 911)
        async with session_maker() as session, session.begin():
            session.add_all(
                [
                    DuelingSeason(
                        id=expired_id,
                        bench_version=16,
                        season_index=70,
                        shadow=False,
                        status="closed",
                        commitment="a" * 64,
                        secret=b"\x01" * 32,
                        anchor_block=300,
                        anchor_block_hash=_BLOCK,
                        season_seed="b" * 64,
                        columns=[col],
                        detail={"fallback": fb},
                        committed_at=now - timedelta(hours=12),
                        opened_at=now - timedelta(hours=12),
                        closed_at=now - timedelta(hours=8),
                        rounds_per_season=1,
                        closes_at_round=71,
                        settings_revision=1,
                        commitment_publication="disabled",
                    ),
                    DuelingSeason(
                        id=prior_id,
                        bench_version=16,
                        season_index=71,
                        shadow=False,
                        status="closed",
                        commitment="c" * 64,
                        secret=b"\x02" * 32,
                        anchor_block=310,
                        anchor_block_hash=_BLOCK,
                        season_seed="d" * 64,
                        columns=[col],
                        detail={"fallback": fb},
                        committed_at=now - timedelta(hours=8),
                        opened_at=now - timedelta(hours=8),
                        closed_at=now - timedelta(hours=4),
                        rounds_per_season=1,
                        closes_at_round=72,
                        settings_revision=1,
                        commitment_publication="disabled",
                    ),
                    DuelingSeason(
                        id=open_id,
                        bench_version=16,
                        season_index=72,
                        shadow=False,
                        status="open",
                        commitment="e" * 64,
                        secret=b"\x03" * 32,
                        anchor_block=320,
                        anchor_block_hash=_BLOCK,
                        season_seed="f" * 64,
                        columns=[col],
                        detail={"fallback": fb},
                        committed_at=now - timedelta(hours=4),
                        opened_at=now - timedelta(hours=4),
                        rounds_per_season=1,
                        closes_at_round=73,
                        settings_revision=1,
                        commitment_publication="disabled",
                    ),
                ]
            )
            for idx, (hk, sid) in enumerate(
                [("5ValA", expired_id), ("5ValB", prior_id), ("5ValC", open_id)]
            ):
                session.add(
                    Score(
                        agent_id=stale_agent,
                        validator_hotkey=hk,
                        bench_version=16,
                        run_id=f"stale-{idx}",
                        composite=0.75,
                        memory_mean=0.75,
                        tool_mean=0.75,
                        median_ms=100,
                        n=100,
                        seed=1000 + idx,
                        signature="0x" + "00" * 64,
                        dueling_season_id=sid,
                        generated_at=now - timedelta(hours=1),
                    )
                )
            for idx, (hk, sid) in enumerate(
                [("5ValA", prior_id), ("5ValB", open_id), ("5ValC", open_id)]
            ):
                session.add(
                    Score(
                        agent_id=fresh_agent,
                        validator_hotkey=hk,
                        bench_version=16,
                        run_id=f"fresh-{idx}",
                        composite=0.72,
                        memory_mean=0.72,
                        tool_mean=0.72,
                        median_ms=100,
                        n=100,
                        seed=2000 + idx,
                        signature="0x" + "00" * 64,
                        dueling_season_id=sid,
                        generated_at=now - timedelta(hours=1),
                    )
                )

        async with session_maker() as session, session.begin():
            stale_rec = await queue_stale_quorum_retests(
                session, agent_id=stale_agent, bench_version=16, now=now
            )
            fresh_rec = await queue_stale_quorum_retests(
                session, agent_id=fresh_agent, bench_version=16, now=now
            )
            entries = list(
                await session.scalars(
                    select(ScoreAuditEntry).where(
                        ScoreAuditEntry.agent_id == stale_agent,
                        ScoreAuditEntry.event == EVENT_SCORE_RETEST_QUEUED,
                    )
                )
            )
        assert stale_rec["queued"] == 1
        assert stale_rec["already_current"] == 2
        assert stale_rec["catch_up_source"] == CATCH_UP_SOURCE_STALE_QUORUM
        assert fresh_rec["queued"] == 0
        assert (
            fresh_rec["skipped"] == "quorum is already inside the active season window"
        )
        assert len(entries) == 1
        assert entries[0].validator_hotkey == "5ValA"
        assert entries[0].payload["basis"] == DUELING_ROTATION_RETEST_BASIS
        assert entries[0].payload["catch_up_source"] == CATCH_UP_SOURCE_STALE_QUORUM

    async def test_popi_disable_dueling_seasons_freezes_season_and_suppresses_queueing(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """``popi_settings.disable_dueling_seasons=True`` must:

        1. Freeze automatic rotation of an already-open season past
           ``closes_at_round`` so fresh v16+ agents still get dueling slices.
        2. Void unsolicited committed successors and stop committing new ones.
        3. Still reveal already-closed seasons past their privacy window.
        4. Suppress ``queue_rotation_retests``, ``queue_catchup_retests``,
           ``queue_stale_quorum_retests``, and ``queue_cleared_hold_retest``.
        5. Still honor an explicit operator-requested rotation
           (``rotation_requested_at is not None``) without queueing rotation
           or catch-up retests, then freeze the replacement season.
        """
        from ditto.api_models.popi import (
            PopiSettingsUpdate,
            PopiSettingsValues,
            popi_settings_confirmation,
        )
        from ditto.api_server import popi as popi_lane
        from ditto.api_server.dueling_seasons import (
            CatchupCandidates,
            open_season,
            queue_catchup_retests,
            queue_cleared_hold_retest,
            queue_rotation_retests,
            queue_stale_quorum_retests,
        )
        from ditto.db.queries.audit import EVENT_SCORE_RETEST_QUEUED

        _install(app, session_maker)
        await _open_lane(
            client,
            dueling_enabled=True,
            rounds_per_season=1,
            privacy_window_rounds=2,
            epochs_per_round=_EPOCHS,
        )
        _active(monkeypatch, 16)
        default = await _generator(
            session_maker,
            hotkey=_DEFAULT_KEY,
            owner="",
            salt="def-popi-freeze",
            public_default=True,
        )
        miner = await _generator(
            session_maker, hotkey=_MINER_KEY, owner="owner-freeze", salt="miner-freeze"
        )
        await _scored_round(session_maker, [(miner, 0.80, 0.10)])

        now = datetime.now(UTC)
        # Seed: an already-closed season ready to reveal, an open season due at
        # round 12, and a committed successor for round 12.
        closed_id = uuid4()
        open_id = await _open_season(session_maker, default, season_index=11)
        committed_id = uuid4()
        async with session_maker() as session, session.begin():
            opened = await session.get(DuelingSeason, open_id)
            assert opened is not None
            opened.rounds_per_season = 1
            opened.closes_at_round = 12
            session.add(
                DuelingSeason(
                    id=closed_id,
                    bench_version=16,
                    season_index=10,
                    shadow=False,
                    status="closed",
                    commitment="1" * 64,
                    secret=b"\x01" * 32,
                    anchor_block=100,
                    anchor_block_hash=_BLOCK,
                    season_seed="2" * 64,
                    columns=opened.columns,
                    detail=opened.detail,
                    committed_at=now - timedelta(hours=12),
                    opened_at=now - timedelta(hours=12),
                    closed_at=now - timedelta(hours=6),
                    close_epoch_index=40,
                    reveal_at_epoch=42,
                    rounds_per_season=1,
                    closes_at_round=11,
                    settings_revision=1,
                    commitment_publication="disabled",
                )
            )
            session.add(
                DuelingSeason(
                    id=committed_id,
                    bench_version=16,
                    season_index=12,
                    shadow=False,
                    status="committed",
                    commitment="3" * 64,
                    secret=b"\x03" * 32,
                    committed_at=now - timedelta(hours=1),
                    rounds_per_season=1,
                    settings_revision=1,
                    commitment_publication="pending",
                    detail={"committed_epoch_index": 11 * _EPOCHS},
                )
            )
            # Enable PoPI hybrid + disable_dueling_seasons=True.
            await popi_lane.apply_settings(
                session,
                PopiSettingsUpdate(
                    expected_version=0,
                    settings=PopiSettingsValues(
                        mode="hybrid", disable_dueling_seasons=True
                    ),
                    reason="Freeze automatic dueling season rotations",
                    actor="ops@test",
                    confirmation=popi_settings_confirmation("hybrid"),
                ),
                now=now,
            )

        # Advance to round 12 (epoch 48) and round 13 (epoch 52), both past
        # closes_at_round=12.
        await _tick(session_maker, 12 * _EPOCHS)
        await _tick(session_maker, 13 * _EPOCHS)

        async with session_maker() as session:
            live = await open_season(session, 16)
            assert live is not None
            assert live.id == open_id
            assert live.status == "open"
            revealed = await session.get(DuelingSeason, closed_id)
            assert revealed is not None
            assert revealed.status == "revealed"
            voided = await session.get(DuelingSeason, committed_id)
            assert voided is not None
            assert voided.status == "void"
            assert voided.void_reason == "dueling seasons disabled by PoPI"
            # No new unsolicited committed season was created for round 13 or 14.
            committed_count = await session.scalar(
                select(func.count())
                .select_from(DuelingSeason)
                .where(DuelingSeason.status == "committed")
            )
            assert committed_count == 0

        # Fresh v16 scoring slice resolution still works against the frozen season.
        with pytest.raises(DuelingSliceUnavailable) as exc_info:
            await resolve_dueling_slice(
                session_maker,
                bench_version=16,
                run_seed=999_001,
                pinned_season_id=None,
                pinned_slice_sha256=None,
                now=now,
            )
        assert "dueling slice preparation pending" in str(exc_info.value)

        # Seed a scored agent with scores in the older closed season; verify ALL
        # four queueing helpers skip cleanly and write 0 queued retests.
        agent_id = await _seed_agent(session_maker, 955)
        async with session_maker() as session, session.begin():
            agent = await session.get(Agent, agent_id)
            assert agent is not None
            agent.status = AgentStatus.SCORED
            for idx, hk in enumerate(("5Val1", "5Val2", "5Val3")):
                session.add(
                    Score(
                        agent_id=agent_id,
                        validator_hotkey=hk,
                        bench_version=16,
                        run_id=f"freeze-run-{idx}",
                        composite=0.78,
                        memory_mean=0.78,
                        tool_mean=0.78,
                        median_ms=100,
                        n=100,
                        seed=7000 + idx,
                        signature="0x" + "00" * 64,
                        dueling_season_id=closed_id,
                        generated_at=now - timedelta(hours=8),
                    )
                )

        async with session_maker() as session, session.begin():
            season = await session.get(DuelingSeason, open_id)
            assert season is not None
            resolved = await load_settings(session)
            rot_rec = await queue_rotation_retests(session, season, now=now)
            catchup_rec = await queue_catchup_retests(
                session,
                season,
                candidates=CatchupCandidates(
                    closed_season_id=closed_id,
                    board=(agent_id,),
                    missing=(agent_id,),
                ),
                settings=resolved.settings,
                now=now,
            )
            stale_rec = await queue_stale_quorum_retests(
                session, agent_id=agent_id, bench_version=16, now=now
            )
            ath_rec = await queue_cleared_hold_retest(
                session, agent_id=agent_id, review_id=uuid4(), now=now
            )
            queued_rows = list(
                await session.scalars(
                    select(ScoreAuditEntry).where(
                        ScoreAuditEntry.event == EVENT_SCORE_RETEST_QUEUED
                    )
                )
            )
        assert rot_rec["queued"] == 0
        assert rot_rec["skipped"] == "dueling seasons disabled by PoPI"
        assert catchup_rec["skipped"] == "dueling seasons disabled by PoPI"
        assert stale_rec["queued"] == 0
        assert stale_rec["skipped"] == "dueling seasons disabled by PoPI"
        assert ath_rec["queued"] == 0
        assert ath_rec["skipped"] == "dueling seasons disabled by PoPI"
        assert queued_rows == []

        # Explicit operator rotation still closes the frozen season, commits and
        # opens its replacement (with 0 retests queued), then freezes the new one.
        async with session_maker() as session, session.begin():
            season = await session.get(DuelingSeason, open_id)
            assert season is not None
            season.rotation_requested_at = now
            season.rotation_immediate = False
            season.rotation_actor = "ops@test"
            season.rotation_reason = "explicit operator rotation test"

        # Round 13 tick closes season 11 (since closes_at_round=12 <= 13 and
        # rotation_requested_at is set) and commits replacement season 14.
        await _tick(session_maker, 13 * _EPOCHS)
        async with session_maker() as session:
            old_after_13 = await session.get(DuelingSeason, open_id)
            assert old_after_13 is not None and old_after_13.status == "closed"
            season14 = await session.scalar(
                select(DuelingSeason).where(
                    DuelingSeason.bench_version == 16,
                    DuelingSeason.season_index == 14,
                )
            )
            assert season14 is not None
            assert season14.status == "committed"

        # Mark season 14's batteries passed so it can open cleanly at round 14.
        async with session_maker() as session, session.begin():
            bats = list(
                await session.scalars(
                    select(DuelingSeasonBattery).where(
                        DuelingSeasonBattery.season_id == season14.id
                    )
                )
            )
            for b in bats:
                b.status = "passed"
                b.grading_bench_version = 15
                b.finished_at = now

        # Round 14 tick reveals season 11 and opens season 14 without queueing
        # any rotation/catchup retests, and does NOT commit season 15.
        await _tick(session_maker, 14 * _EPOCHS)
        async with session_maker() as session:
            old = await session.get(DuelingSeason, open_id)
            assert old is not None and old.status == "revealed"
            live = await open_season(session, 16)
            assert live is not None
            assert live.season_index == 14
            assert live.status == "open"
            assert (live.detail or {}).get("rotation", {}).get("queued") == 0
            assert (live.detail or {}).get("catchup", {}).get("skipped") == (
                "dueling seasons disabled by PoPI"
            )
            committed_after = await session.scalar(
                select(func.count())
                .select_from(DuelingSeason)
                .where(DuelingSeason.status == "committed")
            )
            assert committed_after == 0
            queued_rows = list(
                await session.scalars(
                    select(ScoreAuditEntry).where(
                        ScoreAuditEntry.event == EVENT_SCORE_RETEST_QUEUED
                    )
                )
            )
            assert queued_rows == []

        # Round 15 tick keeps the new replacement season 14 frozen too.
        await _tick(session_maker, 15 * _EPOCHS)
        async with session_maker() as session:
            live = await open_season(session, 16)
            assert live is not None and live.season_index == 14

    async def test_prewarm_dueling_slices_skips_queued_rotations_when_disabled(
        self,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        """When ``disable_dueling_seasons=True``, ``prewarm_dueling_slices``
        must skip queued ``dueling_season_rotation`` retest slices while still
        prewarming slices for waiting ``EVALUATING`` agents."""
        from ditto.api_models.popi import (
            PopiSettingsUpdate,
            PopiSettingsValues,
            popi_settings_confirmation,
        )
        from ditto.api_server import popi as popi_lane
        from ditto.api_server.dueling_seasons import prewarm_dueling_slices
        from ditto.api_server.onchain_seed import derive_validator_seed
        from ditto.db.models import BenchmarkDataset
        from ditto.db.queries.audit import (
            EVENT_SCORE_RETEST_QUEUED,
            append_audit_entry,
        )
        from ditto.tests.api_server.endpoints.test_validator import (
            _ACCEPTING_CAPACITY,
            _KEYPAIRS,
            _V7_STACK,
            _seed_validator_heartbeat,
        )
        from ditto.tests.api_server.endpoints.test_validator_dueling_fast_fail import (
            _v16_capabilities,
        )

        now = datetime.now(UTC)
        default = await _generator(
            session_maker,
            hotkey=_DEFAULT_KEY,
            owner="",
            salt="def-prewarm-popi",
            public_default=True,
        )
        season_id = await _open_season(session_maker, default, season_index=80)
        rot_agent = await _seed_agent(session_maker, 960)
        eval_agent = await _seed_agent(session_maker, 961)
        val_hk = _KEYPAIRS[0].ss58_address
        await _seed_validator_heartbeat(
            session_maker,
            keypair=_KEYPAIRS[0],
            protocol_version=35,
            capabilities=_v16_capabilities(now=now),
            stack=_V7_STACK,
            benchmark_capacity=_ACCEPTING_CAPACITY,
        )

        async with session_maker() as session, session.begin():
            await popi_lane.apply_settings(
                session,
                PopiSettingsUpdate(
                    expected_version=0,
                    settings=PopiSettingsValues(
                        mode="hybrid",
                        disable_dueling_seasons=True,
                        disable_continual_retests=True,
                    ),
                    reason="Skip rotation prewarm while keeping fresh agent prewarm",
                    actor="ops@test",
                    confirmation=popi_settings_confirmation("hybrid"),
                ),
                now=now,
            )
            rot_row = await session.get(Agent, rot_agent)
            eval_row = await session.get(Agent, eval_agent)
            assert rot_row is not None and eval_row is not None
            rot_row.status = AgentStatus.SCORED
            eval_row.status = AgentStatus.EVALUATING
            for row in (rot_row, eval_row):
                row.screened_image_sha256 = "1" * 64
                row.screened_image_size_bytes = 1024
                row.screened_image_id = "sha256:" + "1" * 64
                row.screened_image_ref = "registry.example/ditto:v16"
                row.screened_image_upload_id = uuid4()
                row.screened_image_verified_at = now - timedelta(minutes=5)
                row.dataset_seed_block_hash = _BLOCK
                session.add(
                    BenchmarkDataset(
                        agent_id=row.agent_id,
                        bench_version=16,
                        seed=42,
                        sha256="2" * 64,
                        run_size="full",
                        seed_block=100,
                        seed_block_hash=_BLOCK,
                    )
                )
            await append_audit_entry(
                session,
                agent_id=rot_agent,
                validator_hotkey=val_hk,
                event=EVENT_SCORE_RETEST_QUEUED,
                payload={
                    "request_id": str(uuid4()),
                    "basis": DUELING_ROTATION_RETEST_BASIS,
                    "bench_version": 16,
                    "run_id": "rot-prewarm-run",
                    "dueling_season_id": str(season_id),
                },
                recorded_at=now - timedelta(minutes=5),
            )

        async with session_maker() as session, session.begin():
            inserted = await prewarm_dueling_slices(session, now=now)
            rows = list(
                await session.scalars(
                    select(DuelingSlicePreparation).where(
                        DuelingSlicePreparation.season_id == season_id
                    )
                )
            )
        rot_seed = derive_validator_seed(_BLOCK, rot_agent, val_hk)
        eval_seed = derive_validator_seed(_BLOCK, eval_agent, val_hk)
        seeded = {row.run_seed for row in rows}
        assert inserted == 1
        assert eval_seed in seeded
        assert rot_seed not in seeded
