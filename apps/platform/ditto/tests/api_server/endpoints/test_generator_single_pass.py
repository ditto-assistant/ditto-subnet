"""The single-pass generator scorer: queue order, scale, retries, evidence.

It shares the pre-screen lane's leases and protocol, whose own tests cover
them; these cover what a single pass does differently.
"""

from __future__ import annotations

import base64
import hashlib
import json
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ditto.api_models.popi import (
    PopiSettingsUpdate,
    PopiSettingsValues,
    popi_settings_confirmation,
)
from ditto.api_server import popi as popi_lane
from ditto.api_server.generator_rounds import GeneratorRoundLoop
from ditto.api_server.generator_single_pass import (
    MAX_RUNS_PER_AGENT,
    SINGLE_PASS_TTL,
    dataset_families,
    frontier_ceiling,
    live_families,
)
from ditto.db.models import (
    DuelingSlicePreparation,
    GeneratorPrescreen,
    GeneratorRound,
    GeneratorSubmission,
    GeneratorSubmissionPayment,
)
from ditto.db.queries.generator import claimed_fingerprints
from ditto.tests.api_server.endpoints.test_generator_competition import (
    _ADMIN,
    _SCORER,
)
from ditto.tests.api_server.endpoints.test_generator_prescreens import (
    _batches,
    _job,
    _lease,
    _run_next,
)
from ditto.tests.api_server.endpoints.test_generator_rounds import (  # noqa: F401
    _apply_settings,
    _ban_agent,
    _generation,
    _install,
    _matrix_score,
    _patch_lane,
    _patch_panel,
    _seed_agent,
    _seed_generator,
    _signed_fail,
    _signed_score,
    round_capable_fleet,
)
from ditto.tests.api_server.test_dueling_seasons import (
    _DEFAULT_KEY,
    _POLL,
    _WORK,
    _active,
    _generator,
    _open_season,
    _slice_bytes,
    _slice_post,
)

_URL = "/api/v1/admin/generator-competition/single-pass"
_CASES = 16


async def _setup(
    app: FastAPI,
    client: httpx.AsyncClient,
    maker: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
    *,
    agents: int = 4,
    gate: bool = True,
    **overrides: Any,
) -> list[UUID]:
    """A panel of three, and spare ranked agents. ``mode`` is off unless a
    test sets it: the lane must not depend on it."""
    chain = _install(app, maker)
    chain.get_finalized_block_hash = AsyncMock(return_value="0x" + "7c" * 32)
    _patch_lane(monkeypatch)
    settings = {
        "mode": "off",
        "validator_rounds_enabled": True,
        "single_pass_mode": "enforce",
        "single_pass_columns": 2,
        "cases_per_seed": _CASES,
        **overrides,
    }
    await _apply_settings(client, **settings)
    async with maker() as session, session.begin():
        await popi_lane.apply_settings(
            session,
            PopiSettingsUpdate(
                expected_version=0,
                settings=PopiSettingsValues(
                    mode="enforce", single_pass_generator_gate=gate
                ),
                reason="single-pass scorer tests",
                actor="test@heyditto.ai",
                confirmation=popi_settings_confirmation("enforce"),
            ),
        )
    ids = [await _seed_agent(maker, rank) for rank in range(agents)]
    _patch_panel(monkeypatch, ids)
    return ids


async def _generators(
    maker: async_sessionmaker[AsyncSession], *names: str, unpaid: str = ""
) -> dict[str, UUID]:
    """Paid generators, oldest first, except the one named ``unpaid``."""
    out: dict[str, UUID] = {}
    now = datetime.now(UTC)
    for index, name in enumerate(names):
        out[name] = await _seed_generator(
            maker, hotkey=f"5Pass-{name}", owner=f"coldkey:gen-{name}", salt=name
        )
        async with maker() as session, session.begin():
            row = await session.get(GeneratorSubmission, out[name])
            assert row is not None
            row.submitted_at = now - timedelta(days=len(names) - index)
            if name != unpaid:
                session.add(
                    GeneratorSubmissionPayment(
                        block_hash="0x" + hashlib.sha256(name.encode()).hexdigest(),
                        extrinsic_index=1,
                        submission_id=row.submission_id,
                        miner_hotkey=row.miner_hotkey,
                        miner_coldkey="5Coldkey",
                        amount_rao=1,
                        dest_address="5Dest",
                        timestamp=now,
                    )
                )
    return out


async def _tick(
    app: FastAPI,
    maker: async_sessionmaker[AsyncSession],
    now: datetime | None = None,
) -> None:
    """One tick of the real round driver, with the competition off."""
    loop = GeneratorRoundLoop(app_state=app.state, session_maker=maker)
    await loop.tick(now=now)


async def _sub(
    maker: async_sessionmaker[AsyncSession], submission_id: UUID
) -> GeneratorSubmission:
    async with maker() as session:
        row = await session.get(GeneratorSubmission, submission_id)
        assert row is not None
        return row


async def _generate(
    client: httpx.AsyncClient, *, failing: frozenset[str] = frozenset()
) -> list[str]:
    """Generate the open batch's packs, labelled; the round case ids."""
    work = await _lease(client)
    assert work is not None and work["kind"] == "generate"
    body = _generation(work, failing=failing)
    good = [c["column_id"] for c in work["columns"] if c["column_id"] not in failing]
    raw = json.dumps(
        {
            "columns": [
                {
                    "column_id": cid,
                    "pack": {
                        "cases": [
                            {
                                "id": f"k{i}",
                                "question_type": "swap" if i % 4 else "Twin",
                            }
                            for i in range(work["cases_per_column"])
                        ]
                    },
                }
                for cid in good
            ]
        }
    ).encode()
    if good:
        body["dataset_base64"] = base64.b64encode(raw).decode()
        body["dataset_sha256"] = hashlib.sha256(raw).hexdigest()
    resp = await client.post(
        "/api/v1/generator-scorer/round-results", headers=_SCORER, json=body
    )
    assert resp.status_code == 200, resp.text
    return [f"{cid}/k{i}" for cid in good for i in range(work["cases_per_column"])]


async def _detail(
    client: httpx.AsyncClient, batch: GeneratorPrescreen
) -> dict[str, Any]:
    resp = await client.get(f"{_URL}/{batch.prescreen_index}", headers=_ADMIN)
    assert resp.status_code == 200, resp.text
    return resp.json()


async def _score(client: httpx.AsyncClient, **pack: Any) -> dict[str, Any]:
    """Score the batch; ``pack`` overrides the first column's pack."""
    work = await _lease(client)
    assert work is not None and work["kind"] == "score"
    body = _matrix_score(work)
    body["score"]["columns"][0]["pack"].update(pack)
    resp = await client.post(
        "/api/v1/generator-scorer/round-score", headers=_SCORER, json=body
    )
    assert resp.status_code == 200, resp.text
    return work


async def test_the_waiting_generators_are_scored_once_paid_and_oldest_first(
    app: FastAPI,
    client: httpx.AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """End to end under mode=off: two paid generators, then the unpaid one,
    although it is the oldest, each on the round panel and params."""
    agents = await _setup(app, client, session_maker, monkeypatch)
    ids = await _generators(session_maker, "free", "old", "new", unpaid="free")
    before = (await client.get(_URL, headers=_ADMIN)).json()
    assert before["blockers"] == []
    assert [w["submission_id"] for w in before["waiting"]] == [
        str(ids[name]) for name in ("old", "new", "free")
    ]

    await _tick(app, session_maker)
    [batch] = await _batches(session_maker)
    assert batch.kind == "single_pass" and batch.cases_per_column == _CASES
    assert [c["submission_id"] for c in batch.columns] == [
        str(ids["old"]),
        str(ids["new"]),
    ]
    assert [p["agent_id"] for p in batch.panel] == [str(a) for a in agents[:3]]
    case_ids = await _generate(client)
    detail = (
        await client.get(f"{_URL}/{batch.prescreen_index}", headers=_ADMIN)
    ).json()
    assert detail["seed"] is None, "the seed is shown only once it is used up"
    for _ in range(3):
        await _run_next(client, case_ids)
    work = await _score(client)
    assert work["params"]["target_cases"] == _CASES
    assert work["params"]["min_panel"] == 3

    for name, score in (("old", 0.1), ("new", 0.2)):
        row = await _sub(session_maker, ids[name])
        assert row.round_score == pytest.approx(score)
        assert row.round_scored_index is None
        assert row.single_pass_index == batch.prescreen_index
    detail = (
        await client.get(f"{_URL}/{batch.prescreen_index}", headers=_ADMIN)
    ).json()
    assert detail["seed"] == batch.seed
    assert len(detail["results"]) == 3 and len(detail["attempts"]) == 3
    assert [c["score"] for c in detail["columns"]] == pytest.approx([0.1, 0.2])
    assert [(f["family"], f["cases"]) for f in detail["columns"][0]["families"]] == [
        ("swap", 12),
        ("twin", 4),
    ]

    await _tick(app, session_maker)
    _, second = await _batches(session_maker)
    assert [c["submission_id"] for c in second.columns] == [str(ids["free"])]

    # Later packs cannot earn credit again for the cases this pass credited.
    fingerprint = work["matrix"]["columns"][0]["cases"][0]["fingerprint"]
    async with session_maker() as session:
        assert await claimed_fingerprints(
            session, fingerprints=[fingerprint, "00" * 32]
        ) == [fingerprint]


@pytest.mark.parametrize(
    ("gate", "overrides", "blocker"),
    [
        (False, {}, "single_pass_generator_gate is false"),
        (True, {"single_pass_mode": "off"}, "single_pass_mode is off"),
        (True, {"validator_rounds_enabled": False}, "validator_rounds_enabled"),
        (True, {"panel_size": 5}, "only 4 of 5 panel agents"),
    ],
)
async def test_nothing_opens_while_blocked_and_the_status_says_why(
    app: FastAPI,
    client: httpx.AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
    gate: bool,
    overrides: dict[str, Any],
    blocker: str,
) -> None:
    await _setup(app, client, session_maker, monkeypatch, gate=gate, **overrides)
    await _generators(session_maker, "a")
    await _tick(app, session_maker)
    assert await _batches(session_maker) == []
    status = (await client.get(_URL, headers=_ADMIN)).json()
    assert any(blocker in reason for reason in status["blockers"]), status["blockers"]
    assert (await client.get(_URL)).status_code == 401


async def test_shadow_scores_are_kept_apart_and_enforce_applies_them(
    app: FastAPI,
    client: httpx.AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Switching to enforce applies shadow's scores without a second run, but
    never to a generator held as a copy meanwhile."""
    await _setup(app, client, session_maker, monkeypatch, single_pass_mode="shadow")
    ids = await _generators(session_maker, "a", "held")
    await _tick(app, session_maker)
    case_ids = await _generate(client)
    for _ in range(3):
        await _run_next(client, case_ids)
    await _score(client)
    await _tick(app, session_maker)
    row = await _sub(session_maker, ids["a"])
    assert row.round_score is None and row.single_pass_score == pytest.approx(0.1)

    async with session_maker() as session, session.begin():
        held = await session.get(GeneratorSubmission, ids["held"])
        assert held is not None
        held.copy_held_at = datetime.now(UTC)
    await _apply_settings(
        client,
        mode="off",
        validator_rounds_enabled=True,
        single_pass_mode="enforce",
        cases_per_seed=_CASES,
    )
    await _tick(app, session_maker)
    assert (await _sub(session_maker, ids["a"])).round_score == pytest.approx(0.1)
    assert (await _sub(session_maker, ids["held"])).round_score is None
    assert len(await _batches(session_maker)) == 1
    status = (await client.get(_URL, headers=_ADMIN)).json()
    assert (status["recorded"], status["unapplied"]) == (2, 1)


async def test_an_unmeasured_pack_is_retried_alone_and_never_scored_zero(
    app: FastAPI,
    client: httpx.AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _setup(app, client, session_maker, monkeypatch, single_pass_max_attempts=2)
    ids = await _generators(session_maker, "a", "b", "c")
    await _tick(app, session_maker)
    case_ids = await _generate(client)
    for _ in range(3):
        await _run_next(client, case_ids)
    work = await _score(client, status="insufficient_panel", score=0.0)
    # An unmeasured pack earned nothing, so it claims nothing from its retry.
    refs = [column["cases"][0]["fingerprint"] for column in work["matrix"]["columns"]]
    async with session_maker() as session:
        assert await claimed_fingerprints(session, fingerprints=refs) == [refs[1]]
    row = await _sub(session_maker, ids["a"])
    assert row.round_score is None and row.single_pass_score is None
    assert row.single_pass_index is None and row.single_pass_attempts == 1
    assert (await _sub(session_maker, ids["b"])).round_score == pytest.approx(0.2)

    # It waits out its backoff while the next generator runs, then runs alone.
    now = datetime.now(UTC)
    await _tick(app, session_maker, now)
    batches = await _batches(session_maker)
    assert [c["submission_id"] for c in batches[-1].columns] == [str(ids["c"])]
    await _tick(app, session_maker, now + SINGLE_PASS_TTL + timedelta(minutes=1))
    batches = await _batches(session_maker)
    assert batches[1].status == "void"
    assert [c["submission_id"] for c in batches[-1].columns] == [str(ids["a"])]

    # Out of attempts, it waits for an operator instead of spending more.
    await _tick(app, session_maker, now + 3 * SINGLE_PASS_TTL)
    waiting = (await client.get(_URL, headers=_ADMIN)).json()["waiting"]
    entry = next(w for w in waiting if w["submission_id"] == str(ids["a"]))
    assert entry["exhausted"] is True and entry["attempts"] == 2


async def test_a_generator_failing_on_its_seed_is_rejected_as_in_a_round(
    app: FastAPI,
    client: httpx.AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _setup(app, client, session_maker, monkeypatch)
    ids = await _generators(session_maker, "bad", "good")
    await _tick(app, session_maker)
    await _generate(client, failing=frozenset({"c0"}))
    bad = await _sub(session_maker, ids["bad"])
    assert bad.status == "rejected"
    assert (bad.status_reason or "").startswith("single_pass_generation_failed")
    assert (await _sub(session_maker, ids["good"])).status == "active"


async def _enforce(client: httpx.AsyncClient) -> None:
    await _apply_settings(
        client,
        mode="off",
        validator_rounds_enabled=True,
        single_pass_mode="enforce",
        single_pass_columns=2,
        cases_per_seed=_CASES,
    )


async def test_switching_to_enforce_mid_batch_rejects_nobody(
    app: FastAPI,
    client: httpx.AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A batch opened in shadow keeps shadow's policy: its failed generator is
    not rejected, and gets one enforced pass on a fresh seed."""
    await _setup(app, client, session_maker, monkeypatch, single_pass_mode="shadow")
    ids = await _generators(session_maker, "bad", "good")
    await _tick(app, session_maker)
    await _enforce(client)
    case_ids = await _generate(client, failing=frozenset({"c0"}))
    assert (await _sub(session_maker, ids["bad"])).status == "active"
    for _ in range(3):
        await _run_next(client, case_ids)
    await _score(client)
    assert (await _sub(session_maker, ids["good"])).round_score == pytest.approx(0.1)
    bad = await _sub(session_maker, ids["bad"])
    assert bad.status == "active" and bad.round_score is None

    await _tick(app, session_maker)
    first, second = await _batches(session_maker)
    assert [c["submission_id"] for c in second.columns] == [str(ids["bad"])]
    assert second.seed != first.seed
    case_ids = await _generate(client)
    for _ in range(3):
        await _run_next(client, case_ids)
    await _score(client)
    assert (await _sub(session_maker, ids["bad"])).round_score == pytest.approx(0.1)


async def test_a_shadow_failure_waits_for_enforce_then_is_retried_with_a_reason(
    app: FastAPI,
    client: httpx.AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Shadow records no zero and does not rerun the failure over and over; the
    status lists it. Enforce runs it once more, and only that failure rejects
    it, saying why."""
    await _setup(app, client, session_maker, monkeypatch, single_pass_mode="shadow")
    ids = await _generators(session_maker, "bad")
    await _tick(app, session_maker)
    await _generate(client, failing=frozenset({"c0"}))
    await _tick(app, session_maker)
    [batch] = await _batches(session_maker)
    row = await _sub(session_maker, ids["bad"])
    assert row.status == "active"
    assert row.round_score is None and row.single_pass_score is None
    status = (await client.get(_URL, headers=_ADMIN)).json()
    assert status["failed_in_shadow"] == [str(ids["bad"])]
    [column] = (await _detail(client, batch))["columns"]
    assert column["status"] == "generation_failed" and column["score"] is None
    assert column["generation_error"]

    await _enforce(client)
    await _tick(app, session_maker)
    assert (await client.get(_URL, headers=_ADMIN)).json()["failed_in_shadow"] == []
    assert len(await _batches(session_maker)) == 2
    await _generate(client, failing=frozenset({"c0"}))
    row = await _sub(session_maker, ids["bad"])
    assert row.status == "rejected" and row.round_score is None
    assert (row.status_reason or "").startswith("single_pass_generation_failed")
    await _tick(app, session_maker)
    assert len(await _batches(session_maker)) == 2


async def test_a_lost_panel_seat_goes_to_the_next_ranked_owner(
    app: FastAPI,
    client: httpx.AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A banned agent and one whose runs keep failing are both replaced, so
    the pack is never scored on a short panel."""
    agents = await _setup(app, client, session_maker, monkeypatch, agents=5)
    await _generators(session_maker, "a")
    await _tick(app, session_maker)
    case_ids = await _generate(client)
    for _ in range(MAX_RUNS_PER_AGENT):
        job = (await _job(client)).json()
        assert job["agent_id"] == str(agents[0])
        failed = await client.post(
            f"/api/v1/validator/agent/{job['agent_id']}/generator-round-fail",
            json=_signed_fail(job),
        )
        assert failed.status_code == 200, failed.text
    await _ban_agent(session_maker, agents[1])
    ran = {await _run_next(client, case_ids) for _ in range(3)}
    assert ran == {str(agent) for agent in agents[2:]}
    work = await _score(client)
    assert {a["agent_id"] for a in work["matrix"]["agents"]} == ran
    # The champion lost its seat: nobody inherits the title.
    assert not any(a["champion"] for a in work["matrix"]["agents"])


async def test_a_short_panel_waits_and_a_run_that_mostly_faulted_reruns(
    app: FastAPI,
    client: httpx.AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    agents = await _setup(app, client, session_maker, monkeypatch, agents=3)
    ids = await _generators(session_maker, "a")
    await _tick(app, session_maker)
    case_ids = await _generate(client)
    job = (await _job(client)).json()
    body = _signed_score(job, case_ids, 1.0, fault=True)
    resp = await client.post(
        f"/api/v1/validator/agent/{job['agent_id']}/generator-round-score", json=body
    )
    assert resp.status_code == 200, resp.text
    # Refused, not a duplicate: nothing was stored and the agent runs again.
    assert resp.json()["accepted"] is False
    assert resp.json()["duplicate"] is False
    [batch] = await _batches(session_maker)
    [attempt] = (await _detail(client, batch))["attempts"]
    assert attempt["status"] == "failed"
    assert attempt["detail"] == f"answered only 0 of {_CASES} cases"
    assert await _run_next(client, case_ids) == job["agent_id"]
    await _run_next(client, case_ids)

    await _ban_agent(session_maker, agents[2])
    await _tick(app, session_maker)
    [batch] = await _batches(session_maker)
    assert batch.status == "running", "two agents are not the round's panel"
    await _tick(
        app, session_maker, datetime.now(UTC) + SINGLE_PASS_TTL + timedelta(minutes=1)
    )
    row = await _sub(session_maker, ids["a"])
    assert row.round_score is None and row.single_pass_attempts == 1


async def test_a_short_panel_with_no_runs_left_is_void_at_once(
    app: FastAPI,
    client: httpx.AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Every agent used up its runs and nobody can take a seat. No run can
    finish the batch, so it must not block the next one until it expires."""
    await _setup(app, client, session_maker, monkeypatch, agents=3)
    ids = await _generators(session_maker, "a", "b", "c")
    await _tick(app, session_maker)
    await _generate(client)
    for _ in range(3 * MAX_RUNS_PER_AGENT):
        [batch] = await _batches(session_maker)
        assert batch.status == "running"
        job = (await _job(client)).json()
        failed = await client.post(
            f"/api/v1/validator/agent/{job['agent_id']}/generator-round-fail",
            json=_signed_fail(job),
        )
        assert failed.status_code == 200, failed.text

    await _tick(app, session_maker)
    first, second = await _batches(session_maker)
    assert first.status == "void"
    assert first.void_reason == "infra: too many panel runs failed"
    assert [c["submission_id"] for c in second.columns] == [str(ids["c"])]
    row = await _sub(session_maker, ids["a"])
    assert row.round_score is None and row.single_pass_attempts == 1


@pytest.mark.parametrize(
    ("single_pass_mode", "uploads_paused"), [("shadow", False), ("enforce", True)]
)
async def test_runs_beside_dueling_slices_with_the_competition_on(
    app: FastAPI,
    client: httpx.AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
    single_pass_mode: str,
    uploads_paused: bool,
) -> None:
    """Under mode=enforce with rounds paused, slices lease and complete while a
    batch is generating and while its panel runs, and no round opens. Shadow
    writes no round_score. Closing uploads changes none of it, and enforce
    then scores the generators already uploaded."""
    await _setup(
        app,
        client,
        session_maker,
        monkeypatch,
        mode="enforce",
        single_pass_mode=single_pass_mode,
        dueling_enabled=True,
        uploads_paused=uploads_paused,
    )
    terms = (await client.get("/api/v1/generator/upload-terms")).json()
    assert terms["accepting"] is not uploads_paused
    _active(monkeypatch, 16)
    default = await _generator(
        session_maker,
        hotkey=_DEFAULT_KEY,
        owner="public-default",
        salt="default",
        public_default=True,
    )
    season_id = await _open_season(session_maker, default)
    ids = await _generators(session_maker, "a", "b")
    await _tick(app, session_maker)

    async def slice_while(status: str, run_seed: int) -> None:
        [batch] = await _batches(session_maker)
        assert batch.status == status
        async with session_maker() as session, session.begin():
            session.add(
                DuelingSlicePreparation(
                    id=uuid4(),
                    season_id=season_id,
                    run_seed=run_seed,
                    status="pending",
                    attempts=0,
                )
            )
        poll = {**_POLL, "work_kind": "slice"}
        leased = await client.get(_WORK, headers=_SCORER, params=poll)
        work = leased.json()["work"]
        assert work["kind"] == "slice" and work["run_seed"] == run_seed
        posted = await client.post(
            "/api/v1/generator-scorer/dueling-slice",
            headers=_SCORER,
            json=_slice_post(work, _slice_bytes(work)),
        )
        assert posted.status_code == 200, posted.text
        assert posted.json()["status"] == "ready"

    await slice_while("generating", 11)
    case_ids = await _generate(client)
    await _run_next(client, case_ids)
    await slice_while("running", 12)
    for _ in range(2):
        await _run_next(client, case_ids)
    await _score(client)
    await _tick(app, session_maker)

    for name, score in (("a", 0.1), ("b", 0.2)):
        row = await _sub(session_maker, ids[name])
        assert row.single_pass_score == pytest.approx(score)
        assert row.round_scored_index is None
        assert row.round_score == (
            pytest.approx(score) if single_pass_mode == "enforce" else None
        )
    [batch] = await _batches(session_maker)
    assert batch.status == "scored"
    async with session_maker() as session:
        assert (
            await session.scalar(select(func.count()).select_from(GeneratorRound)) == 0
        )


def test_families_come_from_the_emitted_cases() -> None:
    dataset = {
        "columns": [
            {
                "column_id": "c0",
                "pack": {
                    "cases": [
                        {"id": "a", "question_type": "Rota Pair\n<b>"},
                        {"id": "b", "question_type": "rota pair <b>"},
                        {"id": "c"},
                    ]
                },
            }
        ]
    }
    labels = dataset_families(json.dumps(dataset).encode())["c0"]
    assert labels == {"c0/a": "rota-pair-b", "c0/b": "rota-pair-b", "c0/c": "unlabeled"}
    verdicts = [
        {"case_id": "c0/a", "status": "discriminating", "credit": 0.5},
        {"case_id": "c0/b", "status": "unsolved", "credit": 0.0},
    ]
    rota, unlabeled = live_families(labels, verdicts)
    assert (rota["cases"], rota["discriminating"], rota["unsolved"]) == (2, 1, 1)
    assert rota["credit"] == 0.5 and unlabeled["cases"] == 1
    assert dataset_families(b"not json") == {}


def test_the_frontier_ceiling_credits_every_unsolved_case() -> None:
    def case(name: str, status: str, mean: float, credit: float) -> dict[str, Any]:
        return {
            "case_id": name,
            "fingerprint": name,
            "status": status,
            "mean_score": mean,
            "champion_failed": status == "unsolved",
            "credit": credit,
        }

    pack = {
        "status": "scored",
        "score": 0.5 / (1.5 * 2) * 0.25,
        "raw_credit": 0.5,
        "duplicate": 0,
        "unsolved_rate": 0.5,
        "cases": [
            case("a", "discriminating", 0.5, 0.5),
            case("b", "unsolved", 0.0, 0.0),
        ],
    }
    params = {"champion_bonus": 0.5, "target_cases": 2}
    assert frontier_ceiling(pack, params) == pytest.approx((0.5 + 1.5) / 3)
    assert pack["score"] == pytest.approx(0.0416667, abs=1e-6)
