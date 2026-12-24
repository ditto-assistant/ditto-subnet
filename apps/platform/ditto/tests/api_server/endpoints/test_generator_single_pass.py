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
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ditto.api_models.generator import GeneratorCompetitionSettings
from ditto.api_models.generator_round_validator import (
    BUILTIN_ORACLE_VERSION,
    GeneratorRoundCaseResult,
    GeneratorRoundScoreRequest,
)
from ditto.api_models.generator_rounds import oracle_ruling_confirmation
from ditto.api_models.popi import (
    PopiSettingsUpdate,
    PopiSettingsValues,
    popi_settings_confirmation,
)
from ditto.api_models.private_dataset import PrivateDatasetRequest
from ditto.api_server import popi as popi_lane
from ditto.api_server.endpoints import validator_generator_round as lane_mod
from ditto.api_server.generator_frontier import SUSPICIOUS_ORACLE_CASES
from ditto.api_server.generator_rounds import GeneratorRoundLoop
from ditto.api_server.generator_single_pass import (
    MAX_RUNS_PER_AGENT,
    SINGLE_PASS_TTL,
    Pass,
    dataset_families,
    live_families,
    measured_pass,
    next_step,
)
from ditto.db.builtin_oracle import BUILTIN_ORACLE_AGENT_ID
from ditto.db.models import (
    DuelingSlicePreparation,
    GeneratorOperatorAction,
    GeneratorPrescreen,
    GeneratorPrescreenAttempt,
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
    _SETTINGS_URL,
    _VALIDATOR,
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
        # The close-call tests set a margin; the others score once.
        "single_pass_close_margin": 0.0,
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
        single_pass_close_margin=0.0,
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
        single_pass_close_margin=0.0,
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


def _pass(
    unsolved: int,
    *,
    credit: float = 0.0,
    answers: dict[str, bool] | None = None,
    owner: str = "coldkey:gen",
    weight: float = 1.0,
    oracle: UUID = BUILTIN_ORACLE_AGENT_ID,
) -> Pass:
    """A ten-case pass on a panel of three, ``unsolved`` cases of it unsolved."""
    cases = [
        {
            "case_id": f"c0/k{i}",
            "fingerprint": f"f{i}",
            "status": "unsolved" if i < unsolved else "discriminating",
            "mean_score": 0.0,
            "champion_failed": True,
            "credit": 0.0 if i < unsolved else credit,
        }
        for i in range(10)
    ]
    raw = sum(c["credit"] for c in cases)  # type: ignore[misc]
    submission = uuid4()
    batch = GeneratorPrescreen(
        prescreen_index=1,
        columns=[
            {"column_id": "c0", "submission_id": str(submission), "owner_key": owner}
        ],
        panel=[{"owner_key": f"coldkey:{i}"} for i in range(3)],
        score={
            "columns": [
                {
                    "column_id": "c0",
                    "pack": {
                        "status": "scored",
                        "score": raw / 15 * (1 - unsolved / 10) ** 2,
                        "raw_credit": raw,
                        "duplicate": 0,
                        "unsolved_rate": unsolved / 10,
                        "cases": cases,
                    },
                }
            ]
        },
        oracle=(
            {"c0": {"oracle": str(oracle), "answers": answers}}
            if answers is not None
            else None
        ),
    )
    policy = GeneratorCompetitionSettings(panel_size=3, cases_per_seed=10)
    return measured_pass(batch, submission, policy, frontier_weight=weight)


def test_a_pass_is_bounded_by_what_the_oracle_has_not_answered() -> None:
    raw = _pass(8, credit=0.5)
    assert raw.score == pytest.approx(1 / 15 * 0.04)
    assert raw.ceiling == pytest.approx((1 + 8 * 1.5) / 15)
    # Three attested, one failed for good, four never answered.
    part = _pass(
        8,
        credit=0.5,
        answers={"c0/k0": True, "c0/k1": True, "c0/k2": True, "c0/k3": False},
    )
    assert part.score == pytest.approx((1 + 3 * 1.5) / 15 * 0.5**2)
    assert part.ceiling == pytest.approx((1 + 7 * 1.5) / 15 * 0.9**2)
    assert (len(part.attested), len(part.failed), len(part.unanswered)) == (3, 1, 4)
    # With frontier credit off nothing is credited, yet the gap still shows.
    off = _pass(8, credit=0.5, answers={"c0/k0": True}, weight=0.0)
    assert off.score == raw.score and off.ceiling > 0.15


def test_only_the_current_oracle_can_decide_a_pass() -> None:
    """Whatever another oracle said, passes included, is asked again."""
    raw = _pass(8, credit=0.5)
    for solved in (True, False):
        answers = {f"c0/k{i}": solved for i in range(8)}
        retired = _pass(8, credit=0.5, answers=answers, oracle=uuid4())
        assert (retired.score, retired.ceiling) == (raw.score, raw.ceiling)
        assert len(retired.unanswered) == 8
        assert next_step([retired], floor=0.15, margin=0) == "oracle"


def test_an_oracle_that_solved_none_of_many_cases_fails_nothing() -> None:
    def failed(n: int, **answers: bool) -> Pass:
        return _pass(9, answers={**{f"c0/k{i}": False for i in range(n)}, **answers})

    many = failed(SUSPICIOUS_ORACLE_CASES)
    assert many.unbelieved and many.ceiling == _pass(9).ceiling
    assert next_step([many], floor=0.15, margin=0) == "oracle"
    # Fewer cases, or one solved, is an ordinary answer.
    assert not failed(SUSPICIOUS_ORACLE_CASES - 1).unbelieved
    assert not failed(SUSPICIOUS_ORACLE_CASES, **{"c0/k8": True}).unbelieved


@pytest.mark.parametrize(
    ("passes", "step"),
    [
        # Clear of the floor on either side, ceiling included.
        ([(0, 0.5)], "final"),
        ([(0, 0.05)], "final"),
        # Within the margin, above and below.
        ([(0, 0.18)], "second_pass"),
        ([(0, 0.12)], "second_pass"),
        # Two passes decide, however close.
        ([(0, 0.18), (0, 0.16)], "final"),
        # Unsolved cases could lift it over the floor, alone or in a mean.
        ([(8, 0.0)], "oracle"),
        ([(8, 0.0), (0, 0.0)], "oracle"),
        # It passes without them: no oracle spend.
        ([(1, 0.8)], "final"),
    ],
)
def test_what_a_measured_generator_still_needs(
    passes: list[tuple[int, float]], step: str
) -> None:
    measured = [_pass(n, credit=credit * 1.5) for n, credit in passes]
    assert next_step(measured, floor=0.15, margin=0.05) == step


def test_a_pass_four_agents_measured_is_run_again() -> None:
    short = _pass(0, credit=0.75, owner="coldkey:1")
    assert (short.seats, short.seats_needed) == (2, 3)
    assert next_step([short], floor=0.15, margin=0.05) == "rerun"


# --- the checks, end to end --------------------------------------------------


async def _oracle(
    app: FastAPI,
    client: httpx.AsyncClient,
    maker: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
    **overrides: Any,
) -> None:
    """The lane with a frontier oracle that every validator can run."""
    monkeypatch.setattr(lane_mod, "oracle_capable", lambda _heartbeat: True)
    await _setup(
        app, client, maker, monkeypatch, frontier_oracle="builtin", **overrides
    )


def _hard(work: dict[str, Any], unsolved: int, *, column: int = 0) -> dict[str, Any]:
    """The overrides for a pack whose first ``unsolved`` cases nobody solved
    and whose others earned nothing."""
    refs = work["matrix"]["columns"][column]["cases"]
    return {
        "score": 0.0,
        "raw_credit": 0.0,
        "discriminating": 0,
        "trivial": len(refs) - unsolved,
        "unsolved": unsolved,
        "unsolved_rate": unsolved / len(refs),
        "cases": [
            {
                "case_id": ref["case_id"],
                "fingerprint": ref["fingerprint"],
                "status": "unsolved" if i < unsolved else "trivial",
                "panel_size": 3,
                "solvers": 0 if i < unsolved else 3,
                "solver_owners": 0 if i < unsolved else 3,
                "mean_score": 0.0 if i < unsolved else 1.0,
                "champion_failed": i < unsolved,
                "credit": 0.0,
            }
            for i, ref in enumerate(refs)
        ],
    }


async def _run_batch(client: httpx.AsyncClient, unsolved: int | None = None) -> None:
    """Generate, run and score the open batch."""
    case_ids = await _generate(client)
    for _ in range(3):
        await _run_next(client, case_ids)
    work = await _lease(client)
    assert work is not None and work["kind"] == "score"
    body = _matrix_score(work)
    if unsolved is not None:
        body["score"]["columns"][0]["pack"].update(_hard(work, unsolved))
    resp = await client.post(
        "/api/v1/generator-scorer/round-score", headers=_SCORER, json=body
    )
    assert resp.status_code == 200, resp.text


async def _answer(
    client: httpx.AsyncClient, job: dict[str, Any], passing: int, *, fault: int = 0
) -> httpx.Response:
    """The oracle passes the first ``passing`` cases it was asked, faults the
    next ``fault`` and fails the rest."""
    asked = job["oracle_case_ids"]
    body = GeneratorRoundScoreRequest(
        validator_hotkey=_VALIDATOR.ss58_address,
        round_index=job["round_index"],
        ticket_deadline=datetime.fromisoformat(job["deadline"]),
        dataset_sha256=job["dataset_sha256"],
        run_id="oracle-run",
        results=[
            GeneratorRoundCaseResult(
                case_id=case_id,
                score=1.0 if i < passing else 0.0,
                fault=passing <= i < passing + fault,
            )
            for i, case_id in enumerate(asked)
        ],
    )
    body.signature = _VALIDATOR.sign(body.signing_message(UUID(job["agent_id"]))).hex()
    return await client.post(
        f"/api/v1/validator/agent/{job['agent_id']}/generator-round-score",
        json=body.model_dump(mode="json"),
    )


async def _status(client: httpx.AsyncClient) -> dict[str, Any]:
    resp = await client.get(_URL, headers=_ADMIN)
    assert resp.status_code == 200, resp.text
    return resp.json()


async def _dataset(client: httpx.AsyncClient, job: dict[str, Any]) -> int:
    request = PrivateDatasetRequest(
        validator_hotkey=_VALIDATOR.ss58_address,
        deadline=datetime.fromisoformat(job["deadline"]),
        dataset_sha256=job["dataset_sha256"],
        nonce=uuid4(),
        requested_at=datetime.now(UTC),
        signature="00" * 64,
    )
    request.signature = _VALIDATOR.sign(
        request.signing_message(UUID(job["agent_id"]))
    ).hex()
    resp = await client.post(
        f"/api/v1/validator/agent/{job['agent_id']}/private-dataset",
        json=request.model_dump(mode="json"),
    )
    return resp.status_code


async def _legacy(maker: async_sessionmaker[AsyncSession]) -> None:
    """Make every recorded score look like one from before the checks."""
    async with maker() as session, session.begin():
        await session.execute(
            update(GeneratorSubmission).values(
                single_pass_final_at=None, single_pass_first_index=None
            )
        )


async def test_the_oracle_decides_a_hard_generator_before_it_is_scored(
    app: FastAPI,
    client: httpx.AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Sixteen cases nobody solved score zero, and the ceiling is 1. The
    oracle attests twelve, so the generator passes: 0.75 of full credit on 0.75
    of the pack solvable."""
    await _oracle(app, client, session_maker, monkeypatch)
    ids = await _generators(session_maker, "hard", "plain")
    await _tick(app, session_maker)
    await _run_batch(client, unsolved=_CASES)
    assert (await _sub(session_maker, ids["plain"])).round_score is not None
    row = await _sub(session_maker, ids["hard"])
    assert row.round_score is None and row.single_pass_final_at is None
    [check] = [
        c
        for c in (await _status(client))["checks"]
        if c["submission_id"] == str(ids["hard"])
    ]
    assert check["step"] == "oracle" and check["ceiling"] == pytest.approx(1.0)
    assert check["passes"][0]["unanswered"] == _CASES

    job = (await _job(client)).json()
    assert job["agent_id"] == str(BUILTIN_ORACLE_AGENT_ID)
    assert job["builtin_oracle_version"] == BUILTIN_ORACLE_VERSION
    assert job["dataset_mode"] == "generator-frontier-oracle-v1"
    assert sorted(job["oracle_case_ids"]) == sorted(f"c0/k{i}" for i in range(_CASES))
    assert (await _job(client)).status_code == 204, "one run at a time"
    assert await _dataset(client, job) == 200
    assert (await _answer(client, job, passing=12)).json()["accepted"] is True
    assert await _dataset(client, job) == 409
    await _tick(app, session_maker)
    row = await _sub(session_maker, ids["hard"])
    assert row.round_score == pytest.approx(0.75**3)
    [batch] = await _batches(session_maker)
    [column, _] = (await _detail(client, batch))["columns"]
    assert column["score"] == pytest.approx(0.75**3)
    assert (await _job(client)).status_code == 204
    # The receipt says which oracle answered.
    [run] = (batch.oracle or {})["c0"]["runs"]
    assert run["agent_id"] == str(BUILTIN_ORACLE_AGENT_ID)


async def test_an_oracle_that_fails_or_faults_never_fails_the_generator(
    app: FastAPI,
    client: httpx.AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A failed run, an all-faulted one and a partly faulted one leave it
    waiting, even out of runs. Only answered cases can fail it."""
    await _oracle(
        app, client, session_maker, monkeypatch, single_pass_oracle_max_attempts=2
    )
    ids = await _generators(session_maker, "hard")
    await _tick(app, session_maker)
    await _run_batch(client, unsolved=_CASES)
    job = (await _job(client)).json()
    assert (await _answer(client, job, passing=0, fault=_CASES)).status_code == 422
    with monkeypatch.context() as blind:
        # Its model calls failed upstream, so its zeros are not answers.
        refusal = AsyncMock(return_value="oracle inference failed upstream")
        blind.setattr(lane_mod, "oracle_lease_inference_refusal", refusal)
        assert (await _answer(client, job, passing=0)).status_code == 422
    failed = await client.post(
        f"/api/v1/validator/agent/{job['agent_id']}/generator-round-fail",
        json=_signed_fail(job),
    )
    assert failed.status_code == 200, failed.text
    assert (await _job(client)).status_code == 204, "it backs off first"

    await _past_backoff(session_maker)
    job = (await _job(client)).json()
    # Four cases answered and failed, twelve faulted: it could still pass.
    assert (await _answer(client, job, passing=0, fault=12)).status_code == 200
    await _past_backoff(session_maker)
    await _tick(app, session_maker)
    row = await _sub(session_maker, ids["hard"])
    assert row.round_score is None and row.single_pass_final_at is None
    assert row.single_pass_attempts == 0
    assert (await _job(client)).status_code == 204
    [measured] = (await _status(client))["checks"][0]["passes"]
    assert measured["oracle_held"] == "single_pass_oracle_max_attempts is used up"
    assert (measured["oracle_runs"], measured["unanswered"]) == (2, 12)

    # With frontier credit off no answer could lift it: that is the hold.
    current = (await client.get(_SETTINGS_URL, headers=_ADMIN)).json()["effective"]
    await _apply_settings(client, **{**current["settings"], "frontier_weight": 0.0})
    [measured] = (await _status(client))["checks"][0]["passes"]
    assert measured["oracle_held"] == "frontier_weight is 0"

    # Raising the setting resumes with only the unanswered cases.
    await _apply_settings(
        client,
        **{
            **current["settings"],
            "single_pass_oracle_max_attempts": 3,
        },
    )
    job = (await _job(client)).json()
    assert len(job["oracle_case_ids"]) == 12
    assert (await _answer(client, job, passing=1)).status_code == 200
    await _tick(app, session_maker)
    # One solved, fifteen unsolved: a fail its own answers earned.
    assert (await _sub(session_maker, ids["hard"])).round_score == pytest.approx(
        (1 / 16) ** 3
    )


async def _past_backoff(maker: async_sessionmaker[AsyncSession]) -> None:
    async with maker() as session, session.begin():
        await session.execute(
            update(GeneratorPrescreenAttempt)
            .where(GeneratorPrescreenAttempt.column_id.is_not(None))
            .values(finished_at=datetime.now(UTC) - timedelta(days=1))
        )


async def _rule(
    client: httpx.AsyncClient, batch: int, ruling: str, *, confirmation: str = ""
) -> httpx.Response:
    return await client.post(
        f"{_URL}/{batch}/columns/c0/oracle-ruling",
        headers=_ADMIN,
        json={
            "ruling": ruling,
            "reason": "read the sampled questions",
            "actor": "backroom:test",
            "confirmation": confirmation
            or oracle_ruling_confirmation(batch, "c0", ruling),
        },
    )


async def test_an_oracle_that_solves_nothing_waits_for_an_operator(
    app: FastAPI,
    client: httpx.AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Every model call worked and every answer was wrong: nothing tells a
    broken pack from a broken oracle, so only a person can fail it."""
    await _oracle(app, client, session_maker, monkeypatch)
    ids = await _generators(session_maker, "hard")
    await _tick(app, session_maker)
    await _run_batch(client, unsolved=_CASES)
    [batch] = await _batches(session_maker)
    index = batch.prescreen_index
    assert (await _rule(client, index, "accept")).status_code == 409, "no answers"
    job = (await _job(client)).json()
    assert (await _rule(client, index, "rerun")).status_code == 409
    assert (await _answer(client, job, passing=0)).status_code == 200
    await _past_backoff(session_maker)

    async def waiting() -> dict[str, Any]:
        await _tick(app, session_maker)
        assert (await _sub(session_maker, ids["hard"])).round_score is None
        [measured] = (await _status(client))["checks"][0]["passes"]
        return measured

    measured = await waiting()
    assert measured["oracle_unbelieved"] is True
    assert measured["oracle"] == f"builtin-v{BUILTIN_ORACLE_VERSION}"
    assert (measured["failed"], measured["unanswered"]) == (_CASES, 0)
    assert "solved none of 16 cases" in measured["oracle_held"]
    assert (await _job(client)).status_code == 204

    # Asked again from scratch; the first answers are kept, and do not count.
    assert (await _rule(client, index, "rerun", confirmation="x")).status_code == 409
    assert (await _rule(client, index, "rerun")).status_code == 200
    measured = await waiting()
    assert (measured["oracle"], measured["unanswered"]) == (None, _CASES)
    assert measured["retired_oracles"] == [f"builtin-v{BUILTIN_ORACLE_VERSION}"]
    job = (await _job(client)).json()
    assert job["case_count"] == _CASES
    assert (await _answer(client, job, passing=0)).status_code == 200
    assert (await waiting())["oracle_unbelieved"] is True

    assert (await _rule(client, index, "accept")).status_code == 200
    await _tick(app, session_maker)
    row = await _sub(session_maker, ids["hard"])
    assert row.round_score == 0.0 and row.single_pass_attempts == 0
    async with session_maker() as session:
        actions = await session.scalars(
            select(GeneratorOperatorAction.action).order_by(GeneratorOperatorAction.id)
        )
        assert [a for a in actions if a.startswith("single_pass_oracle")] == [
            "single_pass_oracle_rerun",
            "single_pass_oracle_accept",
        ]


@pytest.mark.parametrize("solved", [False, True])
async def test_answers_from_an_uploaded_oracle_are_asked_again(
    solved: bool,
    app: FastAPI,
    client: httpx.AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The shadow trial recorded answers by a miner's agent, some of them on
    generators that then read final. Fail or pass, they reopen by themselves,
    cost no attempt, and shadow still writes no ``round_score``."""
    await _oracle(app, client, session_maker, monkeypatch, single_pass_mode="shadow")
    ids = await _generators(session_maker, "hard")
    await _tick(app, session_maker)
    await _run_batch(client, unsolved=_CASES)
    uploaded = await _seed_agent(session_maker, 40)
    now = datetime.now(UTC)
    cases = [f"c0/k{i}" for i in range(_CASES)]
    async with session_maker() as session, session.begin():
        batch = await session.scalar(select(GeneratorPrescreen))
        row = await session.get(GeneratorSubmission, ids["hard"])
        assert batch is not None and row is not None
        # Exactly what the previous release stored.
        batch.oracle = {
            "c0": {
                "asked": cases,
                "answers": dict.fromkeys(cases, solved),
                "runs": [{"agent_id": str(uploaded), "run_id": "r", "results": []}],
            }
        }
        row.single_pass_score = 1.0 if solved else 0.0
        row.single_pass_final_at = now
        for i in range(4):  # it had used up every oracle run
            session.add(
                GeneratorPrescreenAttempt(
                    prescreen_index=batch.prescreen_index,
                    agent_id=uploaded,
                    validator_hotkey=_VALIDATOR.ss58_address,
                    ticket_deadline=now - timedelta(minutes=i),
                    slot_id="slot-0",
                    status="completed",
                    issued_at=now - timedelta(hours=1),
                    finished_at=now,
                    column_id="c0",
                )
            )
    status = await _status(client)
    assert (status["frontier_oracle"], status["oracle_validators"]) == ("builtin", 0)
    # With no capable validator it waits, however long.
    monkeypatch.setattr(lane_mod, "oracle_capable", lambda _heartbeat: False)
    await _tick(app, session_maker)
    assert (await _job(client)).status_code == 204
    [check] = (await _status(client))["checks"]
    assert check["step"] == "oracle"
    [measured] = check["passes"]
    assert measured["retired_oracles"] == [f"uploaded agent {uploaded}"]
    assert (measured["oracle"], measured["oracle_runs"]) == (None, 0)
    assert measured["attested"] == 0 and measured["oracle_held"] is None
    assert (await _sub(session_maker, ids["hard"])).single_pass_final_at is None

    monkeypatch.setattr(lane_mod, "oracle_capable", lambda _heartbeat: True)
    job = (await _job(client)).json()
    assert job["agent_id"] == str(BUILTIN_ORACLE_AGENT_ID)
    assert sorted(job["oracle_case_ids"]) == sorted(cases)
    assert (await _answer(client, job, passing=12)).status_code == 200
    await _tick(app, session_maker)
    row = await _sub(session_maker, ids["hard"])
    assert row.single_pass_score == pytest.approx(0.75**3)
    assert row.single_pass_final_at is not None
    assert row.round_score is None and row.single_pass_attempts == 0
    # The old receipts are kept apart from the ones that count.
    [batch] = await _batches(session_maker)
    record = (batch.oracle or {})["c0"]
    assert record["retired"][0]["runs"][0]["agent_id"] == str(uploaded)
    assert [run["agent_id"] for run in record["runs"]] == [str(BUILTIN_ORACLE_AGENT_ID)]


async def test_an_uploaded_oracles_open_lease_cannot_answer_any_more(
    app: FastAPI,
    client: httpx.AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A lease the previous release issued may still be running at deploy."""
    await _oracle(app, client, session_maker, monkeypatch)
    await _generators(session_maker, "hard")
    await _tick(app, session_maker)
    await _run_batch(client, unsolved=_CASES)
    with monkeypatch.context() as before:
        uploaded = await _seed_agent(session_maker, 40)
        before.setattr(lane_mod, "BUILTIN_ORACLE_AGENT_ID", uploaded)
        job = (await _job(client)).json()
        assert job["agent_id"] == str(uploaded)
    assert (await _answer(client, job, passing=12)).status_code == 409


async def test_a_case_cap_leaves_an_undecided_generator_waiting(
    app: FastAPI,
    client: httpx.AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _oracle(
        app, client, session_maker, monkeypatch, single_pass_oracle_max_cases=4
    )
    ids = await _generators(session_maker, "hard")
    await _tick(app, session_maker)
    await _run_batch(client, unsolved=_CASES)
    job = (await _job(client)).json()
    assert job["case_count"] == 4
    await _answer(client, job, passing=0)
    await _tick(app, session_maker)
    assert (await _sub(session_maker, ids["hard"])).round_score is None
    [measured] = (await _status(client))["checks"][0]["passes"]
    assert measured["oracle_held"] == "single_pass_oracle_max_cases is used up"


async def test_a_close_call_is_scored_twice_and_averaged_once(
    app: FastAPI,
    client: httpx.AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """0.1 is a close call. A void second batch costs nothing; the next one
    also scores 0.1, and there is no third."""
    await _setup(
        app,
        client,
        session_maker,
        monkeypatch,
        single_pass_mode="shadow",
        single_pass_close_margin=0.06,
    )
    ids = await _generators(session_maker, "close", "clear")
    await _tick(app, session_maker)
    case_ids = await _generate(client)
    for _ in range(3):
        await _run_next(client, case_ids)
    work = await _lease(client)
    assert work is not None
    body = _matrix_score(work)
    body["score"]["columns"][1]["pack"]["score"] = 0.4
    await client.post(
        "/api/v1/generator-scorer/round-score", headers=_SCORER, json=body
    )
    assert (await _sub(session_maker, ids["clear"])).single_pass_final_at is not None
    [first] = await _batches(session_maker)
    row = await _sub(session_maker, ids["close"])
    assert row.single_pass_final_at is None
    assert row.single_pass_first_index == first.prescreen_index
    [waiting] = (await _status(client))["waiting"]
    assert waiting["second_pass"] is True and waiting["attempts"] == 0

    now = datetime.now(UTC)
    await _tick(app, session_maker, now)
    await _tick(app, session_maker, now + SINGLE_PASS_TTL + timedelta(minutes=1))
    row = await _sub(session_maker, ids["close"])
    assert row.single_pass_first_index == first.prescreen_index
    await _tick(app, session_maker, now + 2 * SINGLE_PASS_TTL)
    *_, second = await _batches(session_maker)
    assert second.status == "generating" and second.seed != first.seed
    await _run_batch(client)
    row = await _sub(session_maker, ids["close"])
    assert row.single_pass_final_at is not None and row.round_score is None
    assert row.single_pass_score == pytest.approx(0.1)
    count = len(await _batches(session_maker))
    await _tick(app, session_maker)
    assert len(await _batches(session_maker)) == count


async def test_a_panel_owner_is_scored_alone_by_a_full_panel_of_others(
    app: FastAPI,
    client: httpx.AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Its seat goes to the next ranked owner, and the others keep the usual
    panel. A replacement seat never goes to an owner in the batch either."""
    agents = await _setup(app, client, session_maker, monkeypatch, agents=6)
    ids = await _generators(session_maker, "a", "holder", "c")
    async with session_maker() as session, session.begin():
        for name, owner in (("holder", "coldkey:1"), ("c", "coldkey:3")):
            row = await session.get(GeneratorSubmission, ids[name])
            assert row is not None
            row.owner_key = owner
    assert [w["panel_owner"] for w in (await _status(client))["waiting"]] == [
        False,
        True,
        False,
    ]
    await _tick(app, session_maker)
    [batch] = await _batches(session_maker)
    assert [c["submission_id"] for c in batch.columns] == [str(ids["a"]), str(ids["c"])]
    assert [p["agent_id"] for p in batch.panel] == [str(a) for a in agents[:3]]
    case_ids = await _generate(client)
    await _ban_agent(session_maker, agents[0])
    ran = {await _run_next(client, case_ids) for _ in range(3)}
    assert ran == {str(agents[1]), str(agents[2]), str(agents[4])}
    await _score(client)

    await _tick(app, session_maker)
    *_, alone = await _batches(session_maker)
    assert [c["submission_id"] for c in alone.columns] == [str(ids["holder"])]
    assert [p["agent_id"] for p in alone.panel] == [str(agents[i]) for i in (2, 3, 4)]
    [column] = (await _detail(client, alone))["columns"]
    assert column["independent_agents"] == 3


async def test_a_panel_owner_waits_for_a_spare_agent_without_blocking_others(
    app: FastAPI,
    client: httpx.AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _setup(app, client, session_maker, monkeypatch, agents=3)
    ids = await _generators(session_maker, "holder", "b")
    async with session_maker() as session, session.begin():
        row = await session.get(GeneratorSubmission, ids["holder"])
        assert row is not None
        row.owner_key = "coldkey:1"
    await _tick(app, session_maker)
    [batch] = await _batches(session_maker)
    assert [c["submission_id"] for c in batch.columns] == [str(ids["b"])]


async def test_scores_from_before_the_checks_are_checked_before_enforce(
    app: FastAPI,
    client: httpx.AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A stored shadow score that stands is applied without another run. One
    measured beside its owner's own agent is measured again first, and its set
    aside pass claims none of its cases."""
    await _setup(app, client, session_maker, monkeypatch, single_pass_mode="shadow")
    ids = await _generators(session_maker, "stands", "holder")
    await _tick(app, session_maker)
    case_ids = await _generate(client)
    for _ in range(3):
        await _run_next(client, case_ids)
    work = await _score(client)
    async with session_maker() as session, session.begin():
        row = await session.get(GeneratorSubmission, ids["holder"])
        batch = await session.scalar(select(GeneratorPrescreen))
        assert row is not None and batch is not None
        row.owner_key = "coldkey:1"
        batch.columns = [
            batch.columns[0],
            {**batch.columns[1], "owner_key": "coldkey:1"},
        ]
    await _legacy(session_maker)
    await _enforce(client)
    await _tick(app, session_maker)
    assert (await _sub(session_maker, ids["stands"])).round_score == pytest.approx(0.1)
    holder = await _sub(session_maker, ids["holder"])
    assert holder.round_score is None and holder.single_pass_score is None
    assert holder.single_pass_attempts == 0
    first, again = await _batches(session_maker)
    assert [c["submission_id"] for c in again.columns] == [str(ids["holder"])]
    refs = [column["cases"][0]["fingerprint"] for column in work["matrix"]["columns"]]
    async with session_maker() as session:
        assert await claimed_fingerprints(session, fingerprints=refs) == [refs[0]]


async def test_a_moved_floor_checks_unapplied_scores_again(
    app: FastAPI,
    client: httpx.AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A score that was final for one margin is not applied under another."""
    await _setup(app, client, session_maker, monkeypatch, single_pass_mode="shadow")
    ids = await _generators(session_maker, "a")
    await _tick(app, session_maker)
    await _run_batch(client)
    assert (await _sub(session_maker, ids["a"])).single_pass_final_at is not None
    await _apply_settings(
        client,
        mode="off",
        validator_rounds_enabled=True,
        single_pass_mode="enforce",
        single_pass_close_margin=0.06,
        cases_per_seed=_CASES,
    )
    await _tick(app, session_maker)
    row = await _sub(session_maker, ids["a"])
    assert row.round_score is None and row.single_pass_first_index is not None
