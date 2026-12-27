"""Declining the reward for accepted PoPI work, and undoing it."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from dataclasses import replace
from typing import Any
from uuid import uuid4

import pytest
from fastapi import FastAPI
from httpx import AsyncClient, Response
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ditto.api_server import popi as lane
from ditto.api_server.dependencies import get_session
from ditto.api_server.popi_council import load_live_capabilities
from ditto.db.models import PopiSettings

ADMIN_TOKEN = "test-popi-admin-token-at-least-32-chars"
HEADERS = {"Authorization": f"Bearer {ADMIN_TOKEN}"}
ADMIN = "/api/v1/admin/popi"
PUBLIC = "/api/v1/public/popi"
OPERATOR = "op@heyditto.ai"
SUB = "sub-one"
ACUITY, LEDGER = "acuity", "ledger"
WHY = "The trial showed too little room for a clear gain. A new version is welcome."
PRIVATE = "Owner decided after the internal trial"


@pytest.fixture
def api(
    app: FastAPI,
    client: AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
) -> AsyncClient:
    app.state.config = replace(app.state.config, admin_api_token=ADMIN_TOKEN)
    app.state.session_maker = session_maker

    async def _session() -> AsyncIterator[AsyncSession]:
        async with session_maker() as session:
            yield session

    app.dependency_overrides[get_session] = _session
    return client


async def _post(api: AsyncClient, path: str, body: dict[str, Any]) -> Response:
    return await api.post(f"{ADMIN}/{path}", headers=HEADERS, json=body)


async def _get(api: AsyncClient, path: str) -> dict[str, Any]:
    resp = await api.get(f"{ADMIN}/{path}", headers=HEADERS)
    assert resp.status_code == 200, resp.text
    return resp.json()


async def _evaluate(
    api: AsyncClient, submission_id: str = SUB, status: str = "accepted", **extra: Any
) -> str:
    vote = {
        "verdict": "accept",
        "novelty": 4,
        "generalizability": 4,
        "product_fit": 4,
        "impact_tier": "T1",
        "rationale": "Links records by time.",
    }
    resp = await _post(
        api,
        "evaluations",
        {
            "track": "agent",
            "submission_id": submission_id,
            "miner_coldkey": "ck",
            "miner_hotkey": "hk",
            "source_sha256": "a" * 64,
            "stage1_gate_passed": True,
            "stage1_score": 0.8,
            "council_votes": [
                vote | {"model_family": "gemini", "model_id": "g"},
                vote | {"model_family": "openai", "model_id": "o"},
            ],
            "override_status": status,
            "override_tier": "T1" if status == "accepted" else None,
        }
        | extra,
    )
    assert resp.status_code == 201, resp.text
    return resp.json()["evaluation_id"]


async def _measure(api: AsyncClient, evaluation_id: str, slug: str) -> None:
    resp = await _post(
        api,
        "impact",
        {
            "evaluation_id": evaluation_id,
            "feature_slug": slug,
            "metric": "answer_correctness",
            "sample_size": 2000,
            "off_value": 0.70,
            "on_value": 0.74,
            "interval_low": 0.02,
            "interval_high": 0.06,
            "eval_set_commitment": "e" * 64,
            "code_revision": "c" * 40,
            "confirmation": f"RECORD POPI IMPACT {slug}",
        },
    )
    assert resp.status_code == 201, resp.text


async def _mint(api: AsyncClient, slug: str, submission_id: str = SUB) -> Response:
    return await _post(
        api,
        "receipts",
        {
            "track": "agent",
            "miner_coldkey": "ck",
            "miner_hotkey": "hk",
            "submission_id": submission_id,
            "source_sha256": "a" * 64,
            "feature_slug": slug,
            "feature_title": "Feature",
            "feature_summary": "Summary.",
            "impact_tier": "T1",
            "council_verdict": {"consensus": "human_override", "votes": []},
            "confirmation": f"MINT POPI RECEIPT {slug}",
        },
    )


async def _decide(
    api: AsyncClient, evaluation_id: str, action: str, slug: str | None = None, **x: Any
) -> Response:
    verb = "DECLINE POPI REWARD" if action == "decline" else "UNDO POPI DECLINE"
    body: dict[str, Any] = {
        "action": action,
        "reason": PRIVATE,
        "actor": OPERATOR,
        "confirmation": f"{verb} {evaluation_id}" + (f" {slug}" if slug else ""),
    }
    if slug:
        body["feature_slug"] = slug
    if action == "decline":
        body["public_reason"] = WHY
    return await _post(api, f"evaluations/{evaluation_id}/reward-decision", body | x)


async def _state(api: AsyncClient) -> tuple[int, int, set[str]]:
    status = await _get(api, "status")
    ready = await _get(api, "ready-to-reward")
    return (
        status["accepted_unminted_count"],
        status["accepted_declined_count"],
        {i["mint_request"]["feature_slug"] for i in ready["items"]},
    )


async def test_decline_and_undo_the_whole_submission(api: AsyncClient) -> None:
    ev = await _evaluate(api)
    await _measure(api, ev, ACUITY)
    assert await _state(api) == (1, 0, {ACUITY})
    before = (await _get(api, "evaluations"))["items"][0]

    declined = await _decide(api, ev, "decline")
    assert declined.status_code == 200, declined.text
    assert await _state(api) == (0, 1, set())
    refused = await _mint(api, ACUITY)
    assert refused.status_code == 409
    assert "undo the decline" in refused.text

    # The council's verdict, votes, score and gate slot are untouched.
    after = (await _get(api, "evaluations"))["items"][0]
    decided = {"not_rewarded", "reward_decisions"}
    assert {k: v for k, v in after.items() if k not in decided} == {
        k: v for k, v in before.items() if k not in decided
    }
    assert after["council_status"] == "accepted"

    undone = await _decide(api, ev, "undo")
    assert undone.status_code == 200, undone.text
    assert undone.json()["not_rewarded"] == []
    log = undone.json()["reward_decisions"]
    assert [(e["action"], e["operator"], e["reason"]) for e in log] == [
        ("decline", OPERATOR, PRIVATE),
        ("undo", OPERATOR, PRIVATE),
    ]
    assert await _state(api) == (1, 0, {ACUITY})
    assert (await _mint(api, ACUITY)).status_code == 201


async def test_declining_one_feature_leaves_the_paid_one_alone(
    api: AsyncClient,
) -> None:
    ev = await _evaluate(api)
    for slug in (ACUITY, LEDGER):
        await _measure(api, ev, slug)
    assert (await _mint(api, ACUITY)).status_code == 201
    receipt = (await _get(api, "receipts"))["items"][0]

    # The whole submission cannot be declined once part of it is paid.
    assert (await _decide(api, ev, "decline")).status_code == 409
    assert (await _decide(api, ev, "decline", ACUITY)).status_code == 409
    done = await _decide(api, ev, "decline", LEDGER)
    assert done.status_code == 200, done.text
    assert await _state(api) == (0, 0, set())
    assert (await _mint(api, LEDGER)).status_code == 409

    now = (await _get(api, "receipts"))["items"][0]
    moving = {"current_taper", "current_effective_credit"}
    assert {k: v for k, v in now.items() if k not in moving} == {
        k: v for k, v in receipt.items() if k not in moving
    }
    [shown] = (await api.get(f"{PUBLIC}/evaluations/{SUB}")).json()["items"]
    [decline] = shown["not_rewarded"]
    assert decline["label"] == "One feature not rewarded"
    assert decline["feature_slug"] is None


async def test_one_declined_feature_does_not_hide_the_other(api: AsyncClient) -> None:
    ev = await _evaluate(api)
    for slug in (ACUITY, LEDGER):
        await _measure(api, ev, slug)
    await _decide(api, ev, "decline", LEDGER)
    assert await _state(api) == (1, 0, {ACUITY})
    assert (await _mint(api, ACUITY)).status_code == 201


async def test_an_unrelated_feature_cannot_be_declined(api: AsyncClient) -> None:
    ev = await _evaluate(api)
    unmeasured = await _decide(api, ev, "decline", "typo")
    assert unmeasured.status_code == 409
    assert "decline the whole submission" in unmeasured.text
    for slug in (ACUITY, LEDGER):
        await _measure(api, ev, slug)
    assert (await _mint(api, ACUITY)).status_code == 201
    wrong = await _decide(api, ev, "decline", "typo")
    assert wrong.status_code == 409
    assert LEDGER in wrong.text
    [shown] = (await api.get(f"{PUBLIC}/evaluations/{SUB}")).json()["items"]
    assert shown["not_rewarded"] == []
    assert (await _decide(api, ev, "decline", LEDGER)).status_code == 200


async def test_the_unmeasured_rest_of_a_paid_submission_can_be_declined(
    api: AsyncClient,
) -> None:
    ev = await _evaluate(api)
    await _measure(api, ev, ACUITY)
    assert (await _mint(api, ACUITY)).status_code == 201
    done = await _decide(api, ev, "decline", LEDGER)
    assert done.status_code == 200, done.text
    assert (await _mint(api, LEDGER)).status_code == 409


async def test_the_miner_sees_the_public_reason_only(api: AsyncClient) -> None:
    ev = await _evaluate(api)
    await _decide(api, ev, "decline")
    resp = await api.get(f"{PUBLIC}/evaluations/{SUB}")
    [shown] = resp.json()["items"]
    [decline] = shown["not_rewarded"]
    assert (decline["label"], decline["public_reason"]) == ("Not rewarded", WHY)
    assert shown["council_status"] == "accepted"
    assert shown["reward_decisions"] == []
    assert PRIVATE not in resp.text
    assert OPERATOR not in resp.text


async def test_a_declined_feature_is_not_prior_art_for_the_next_version(
    api: AsyncClient, session_maker: async_sessionmaker[AsyncSession]
) -> None:
    ev = await _evaluate(api)
    await _measure(api, ev, ACUITY)

    async def catalog() -> list[str]:
        async with session_maker() as session:
            return [c.slug for c in await load_live_capabilities(session)]

    before = await catalog()
    await _decide(api, ev, "decline")
    assert await catalog() == before
    assert ACUITY not in before

    later = await _evaluate(api, "sub-two")
    await _measure(api, later, ACUITY)
    assert await _state(api) == (1, 1, {ACUITY})
    [shown] = (await api.get(f"{PUBLIC}/evaluations/sub-two")).json()["items"]
    assert shown["not_rewarded"] == []
    assert (await _mint(api, ACUITY, "sub-two")).status_code == 201


async def test_a_decline_changes_no_weight(
    api: AsyncClient, session_maker: async_sessionmaker[AsyncSession]
) -> None:
    async with session_maker() as session, session.begin():
        row = await session.get(PopiSettings, 1)
        if row is None:
            row = PopiSettings(id=1)
            session.add(row)
        row.mode = "enforce"
    ev = await _evaluate(api)

    async def weights() -> dict[str, float]:
        async with session_maker() as session:
            envelope = await lane.build_weight_envelope(session)
        assert envelope is not None
        return envelope.weights

    before = await weights()
    assert before["hk"] > 0  # the gate slice
    await _decide(api, ev, "decline")
    assert await weights() == before


async def test_a_decline_survives_a_new_evaluation_of_the_same_submission(
    api: AsyncClient, session_maker: async_sessionmaker[AsyncSession]
) -> None:
    ev = await _evaluate(api)
    await _decide(api, ev, "decline")
    async with session_maker() as session, session.begin():
        await session.execute(
            text(
                "UPDATE popi_evaluations SET superseded_at = now(), "
                "superseded_by = 'op', superseded_reason = 'evaluated again'"
            )
        )
    again = await _evaluate(api)
    await _measure(api, again, ACUITY)
    assert await _state(api) == (0, 1, set())
    assert (await _mint(api, ACUITY)).status_code == 409
    assert (await _decide(api, again, "undo")).status_code == 200
    assert (await _mint(api, ACUITY)).status_code == 201


async def test_decisions_are_guarded(api: AsyncClient) -> None:
    ev = await _evaluate(api)
    rejected = await _evaluate(api, "sub-rejected", "rejected")
    cases: list[tuple[int, str, str, str | None, dict[str, Any]]] = [
        (400, ev, "decline", None, {"confirmation": "DECLINE POPI REWARD"}),
        (400, ev, "decline", LEDGER, {"confirmation": f"DECLINE POPI REWARD {ev}"}),
        (422, ev, "decline", None, {"public_reason": None}),
        (422, ev, "decline", None, {"public_reason": f"Ask {OPERATOR} about it"}),
        (422, ev, "decline", None, {"reason": "short"}),
        (409, ev, "undo", None, {}),
        (409, rejected, "decline", None, {}),
        (404, str(uuid4()), "decline", None, {}),
    ]
    for expected, target, action, slug, extra in cases:
        resp = await _decide(api, target, action, slug, **extra)
        assert resp.status_code == expected, (action, extra, resp.text)
    assert (await _decide(api, ev, "decline")).status_code == 200
    assert (await _decide(api, ev, "decline")).status_code == 409
    assert (await _decide(api, ev, "decline", LEDGER)).status_code == 409
    assert (await _decide(api, ev, "undo", LEDGER)).status_code == 409


async def test_a_mint_and_a_decline_cannot_both_win(api: AsyncClient) -> None:
    ev = await _evaluate(api)
    await _measure(api, ev, ACUITY)
    results = await asyncio.gather(_mint(api, ACUITY), _decide(api, ev, "decline"))
    codes = [r.status_code for r in results]
    assert codes in ([201, 409], [409, 200])


async def test_an_unpatched_security_decline_is_withheld(api: AsyncClient) -> None:
    ev = await _evaluate(api, track="mac_runner_security")
    assert (await _decide(api, ev, "decline")).status_code == 200
    resp = await api.get(f"{PUBLIC}/evaluations/{SUB}")
    assert WHY not in resp.text
    assert resp.json()["items"][0]["not_rewarded"][0]["label"] == "Not rewarded"


async def test_the_log_is_append_only(
    api: AsyncClient, session_maker: async_sessionmaker[AsyncSession]
) -> None:
    await _decide(api, await _evaluate(api), "decline")
    for statement in (
        "UPDATE popi_reward_decisions SET reason = 'rewritten history'",
        "DELETE FROM popi_reward_decisions",
        "TRUNCATE popi_reward_decisions",
    ):
        async with session_maker() as session:
            with pytest.raises(DBAPIError, match="append-only"):
                await session.execute(text(statement))
