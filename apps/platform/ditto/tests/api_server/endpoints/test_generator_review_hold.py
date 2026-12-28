"""An operator's review hold on a generator: no places, no pay, no verdict."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import bittensor
import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ditto.api_models.generator import (
    CLEAR_COPY_HOLD_CONFIRMATION,
    REVIEW_HOLD_CONFIRMATION,
    REVIEW_HOLD_NOTICE,
)
from ditto.api_server.dueling_seasons import freeze_columns, season_candidates
from ditto.api_server.generator_competition import load_settings
from ditto.api_server.generator_rounds import (
    build_round_ledger,
    select_round_columns,
)
from ditto.db.models import (
    DuelingSeason,
    DuelingSeasonBattery,
    GeneratorOperatorAction,
    GeneratorSubmission,
)
from ditto.tests.api_server.endpoints.test_generator_rounds import (
    _ADMIN,
    _advance,
    _apply_settings,
    _install,
    _patch_lane,
    _patch_panel,
    _qualify_all,
    _register_default,
    _run_and_score_round,
    _seed_agent,
    _seed_generator,
    round_capable_fleet,  # noqa: F401 - autouse: a validator can run the round
)

_URL = "/api/v1/admin/generator-competition/submissions"
_REASON = "private operator reasoning"


async def _act(
    client: httpx.AsyncClient,
    submission_id: UUID,
    path: str,
    confirmation: str,
    *,
    reason: str = _REASON,
    status: int = 200,
) -> dict[str, Any]:
    resp = await client.post(
        f"{_URL}/{submission_id}/{path}",
        headers=_ADMIN,
        json={
            "expected_status": "active",
            "reason": reason,
            "actor": "backroom:test",
            "confirmation": confirmation,
        },
    )
    assert resp.status_code == status, resp.text
    return resp.json()


async def _hold(client: httpx.AsyncClient, submission_id: UUID, **kw: Any) -> dict:
    return await _act(
        client, submission_id, "review-hold", REVIEW_HOLD_CONFIRMATION, **kw
    )


async def _clear(client: httpx.AsyncClient, submission_id: UUID, **kw: Any) -> dict:
    return await _act(
        client, submission_id, "clear-copy-hold", CLEAR_COPY_HOLD_CONFIRMATION, **kw
    )


async def _queue(
    maker: async_sessionmaker[AsyncSession],
) -> tuple[list[UUID], set[str]]:
    async with maker() as session:
        selection = await select_round_columns(
            session, (await load_settings(session)).settings
        )
    return (
        [entry.row.submission_id for entry in selection.queue],
        {column["submission_id"] for column in selection.columns},
    )


async def test_a_held_generator_keeps_its_place_and_others_only_move_up(
    app: FastAPI,
    client: httpx.AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    _install(app, session_maker)
    await _apply_settings(client, validator_rounds_enabled=True, counted_columns=1)
    ids = [
        await _seed_generator(
            session_maker, hotkey=f"5GenHold{i}", owner=f"coldkey:h{i}", salt=f"h{i}"
        )
        for i in range(5)
    ]
    start = datetime.now(UTC) - timedelta(hours=2)
    async with session_maker() as session, session.begin():
        for position, submission_id in enumerate(ids):
            row = await session.get(GeneratorSubmission, submission_id)
            assert row is not None
            row.qualified_at = start + timedelta(minutes=position)
            row.module = f"example.com/gen{position}"
            row.round_score = 0.3 if position == 1 else None
            row.round_scored_index = 7 if position == 1 else None
    before, _ = await _queue(session_maker)
    held = before[1]

    body = await _hold(client, held)
    assert body["summary"]["review_held"] is True
    assert body["summary"]["copy_held"] is False
    assert body["summary"]["status"] == "active"
    queue, seated = await _queue(session_maker)
    assert queue == [entry for entry in before if entry != held]
    assert str(held) not in seated

    # The miner reads a neutral notice; the operator's reason is audit only.
    public = await client.get(f"/api/v1/generator/submissions/{held}")
    assert public.status_code == 200 and _REASON not in public.text
    assert public.json()["submission"]["status_reason"] == REVIEW_HOLD_NOTICE
    assert "not a rejection" in REVIEW_HOLD_NOTICE and "Discord" in REVIEW_HOLD_NOTICE
    assert "copy" not in REVIEW_HOLD_NOTICE.lower()

    cleared = await _clear(client, held)
    assert cleared["summary"]["review_held"] is False
    assert cleared["summary"]["status_reason"] is None
    # A review says nothing about copying, so the copy check still applies.
    assert cleared["copy_hold_cleared_at"] is None
    assert (await _queue(session_maker))[0] == before

    async with session_maker() as session:
        actions = (
            await session.scalars(
                select(GeneratorOperatorAction)
                .where(GeneratorOperatorAction.subject == str(held))
                .order_by(GeneratorOperatorAction.created_at)
            )
        ).all()
    assert [(a.action, a.reason, a.actor) for a in actions] == [
        ("hold_for_review", _REASON, "backroom:test"),
        ("clear_copy_hold", _REASON, "backroom:test"),
    ]


async def test_a_hold_needs_an_operator_a_reason_and_an_active_miner_generator(
    app: FastAPI,
    client: httpx.AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    _install(app, session_maker)
    await _apply_settings(client)
    default = UUID(await _register_default(client))
    miner = await _seed_generator(
        session_maker, hotkey="5GenHoldA", owner="coldkey:ha", salt="ha"
    )
    anonymous = await client.post(f"{_URL}/{miner}/review-hold", json={})
    assert anonymous.status_code in (401, 403)
    await _hold(client, miner, reason="   short ", status=422)
    await _act(client, miner, "review-hold", "HOLD", status=409)
    await _hold(client, default, status=409)
    await _clear(client, miner, status=409)
    await _hold(client, miner)
    await _hold(client, miner, status=409)


async def test_a_held_generator_is_not_paid_and_fills_no_dueling_column(
    app: FastAPI,
    client: httpx.AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install(app, session_maker)
    app.state.generator_round_loop = None
    await _apply_settings(client, mode="enforce", validator_rounds_enabled=True)
    _patch_panel(monkeypatch, [await _seed_agent(session_maker, r) for r in range(3)])
    _patch_lane(monkeypatch)
    default = UUID(await _register_default(client))
    hotkey = bittensor.Keypair.create_from_uri("//ReviewHold").ss58_address
    miner = await _seed_generator(
        session_maker, hotkey=hotkey, owner="coldkey:hb", salt="hb"
    )
    await _qualify_all(session_maker)
    await _advance(session_maker, 3)
    await _advance(session_maker, 4)
    await _run_and_score_round(client)

    season = DuelingSeason(id=UUID(int=1), bench_version=16, season_index=1)

    async def state() -> tuple[list[bool], list[UUID], set[str]]:
        now = datetime.now(UTC)
        async with session_maker() as session:
            resolved = await load_settings(session)
            ledger = await build_round_ledger(session, resolved=resolved, now=now)
            candidates, _ = await season_candidates(session, resolved=resolved, now=now)
            rows = {
                row.submission_id: row
                for row in await session.scalars(select(GeneratorSubmission))
            }
            passed = [
                DuelingSeasonBattery(
                    season_id=season.id,
                    submission_id=submission_id,
                    source_sha256=rows[submission_id].source_sha256,
                    tree_sha256=rows[submission_id].tree_sha256,
                    rank=rank,
                    status="passed",
                    grading_bench_version=16,
                )
                for submission_id, rank in ((miner, 0), (default, -1))
            ]
            real = session.scalars

            async def scalars(statement: Any, *args: Any, **kw: Any) -> Any:
                if "dueling_season_batteries" in str(statement):
                    return passed
                return await real(statement, *args, **kw)

            monkeypatch.setattr(session, "scalars", scalars)
            columns, _ = await freeze_columns(session, season)
        return (
            [entry.weight_eligible for entry in ledger.entries],
            [c.submission.submission_id for c in candidates],
            {column["submission_id"] for column in columns},
        )

    eligible, candidates, columns = await state()
    assert eligible == [True] and candidates == [miner]
    assert columns == {str(miner), str(default)}

    # Held after its battery passed: still no column in the season that opens.
    await _hold(client, miner)
    eligible, candidates, columns = await state()
    assert eligible == [False] and candidates == []
    assert columns == {str(default)}

    await _clear(client, miner)
    eligible, candidates, columns = await state()
    assert eligible == [True] and candidates == [miner]
    assert columns == {str(miner), str(default)}
