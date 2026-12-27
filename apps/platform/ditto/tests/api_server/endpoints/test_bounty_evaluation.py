"""Bounty evaluation records: estimates, actuals and pilot decisions (#2944).

Operators record them through the admin API with typed confirmations. Each
write names the record it supersedes, the history stays, the operator view
shows every record with its operator, and the report shows only current
values and the current decision, never who recorded them.
"""

from __future__ import annotations

import json

import pytest

from ditto.tests.api_server.endpoints.test_bounty_claims import (
    _ADMIN_TOKEN,
    _HEADERS,
    ALICE,
    ISSUE,
    REPO,
    World,
)
from ditto.tests.api_server.endpoints.test_bounty_reviews import ADMIN

pytestmark = pytest.mark.asyncio
OTHER = {**_ADMIN_TOKEN, "X-Admin-Actor": "evaluator-two@example.com"}


@pytest.fixture
async def world(app, client, session_maker):
    world = World(app, client, session_maker)
    await world.start(ALICE)
    return world


def bounty_of(world) -> str:
    return world.detail["summary"]["bounty_id"]


async def entry(world, *, headers=_HEADERS, bounty=None, **over):
    body = {
        "kind": "estimate",
        "metric": "build_hours",
        "value": 40,
        "expected_entry_id": 0,
        "note": "fixture: from the issue's scope",
        "reason": "fixture estimate before the pilot",
        **over,
    }
    body.setdefault(
        "confirmation",
        f"RECORD BOUNTY {body['kind'].upper()} {body['metric'].upper()} {REPO}#{ISSUE}",
    )
    return await world.client.post(
        f"{ADMIN}/{bounty or bounty_of(world)}/evaluation/entries",
        headers=headers,
        json=body,
    )


async def decision(world, *, headers=_HEADERS, **over):
    body = {
        "decision": "expand",
        "integration_status": "integrated",
        "expected_decision_id": 0,
        "reasons": "fixture: cheaper than an internal build",
        **over,
    }
    body.setdefault(
        "confirmation",
        f"DECIDE BOUNTY EVALUATION {REPO}#{ISSUE} {body['decision'].upper()}",
    )
    return await world.client.post(
        f"{ADMIN}/{bounty_of(world)}/evaluation/decisions",
        headers=headers,
        json=body,
    )


async def operator(world) -> dict:
    read = await world.client.get(f"{ADMIN}/{bounty_of(world)}", headers=_HEADERS)
    assert read.status_code == 200, read.text
    return read.json()


async def test_an_entry_supersedes_only_the_entry_it_names(world):
    first = (await entry(world)).json()
    second = await entry(world, value=45, expected_entry_id=first["entry_id"])
    assert second.status_code == 200, second.text
    # An exact retry returns the entry it made, and records nothing more.
    again = await entry(world, value=45, expected_entry_id=first["entry_id"])
    assert again.status_code == 200 and again.json() == second.json()
    # Any other write naming a superseded entry is refused, as is a stale 0.
    for stale in (
        {"value": 50, "expected_entry_id": first["entry_id"]},
        {"value": 45, "expected_entry_id": first["entry_id"], "headers": OTHER},
        {"value": 50, "expected_entry_id": 0},
    ):
        refused = await entry(world, **stale)
        assert refused.status_code == 409, refused.text
        assert f"current entry is {second.json()['entry_id']}" in refused.text
    # Another metric has its own history.
    other = await entry(world, metric="operator_hours", value=3)
    assert other.status_code == 200, other.text
    entries = (await operator(world))["evaluation"]["entries"]
    assert len(entries) == 3


async def test_the_report_names_no_one_and_no_private_note(world):
    assert (await entry(world, kind="actual", headers=OTHER)).status_code == 200
    assert (await decision(world, headers=OTHER)).status_code == 200
    view = await operator(world)
    published = json.dumps(view["report"])
    assert "evaluator-two@example.com" in json.dumps(view["evaluation"])
    for private in (
        "evaluator-two@example.com",
        "fixture: from the issue's scope",
        "fixture estimate before the pilot",
    ):
        assert private not in published
    # The decision's reasons are part of the evaluation.
    assert "fixture: cheaper than an internal build" in published
    public = (
        await world.client.get(f"/api/v1/public/bounties/{bounty_of(world)}")
    ).text
    assert "evaluator-two@example.com" not in public
    assert "fixture: cheaper than an internal build" not in public


@pytest.mark.parametrize(
    "over,status,message",
    [
        ({"confirmation": "DECIDE"}, 409, f"DECIDE BOUNTY EVALUATION {REPO}#{ISSUE}"),
    ],
)
async def test_refused_decisions_record_nothing(world, over, status, message):
    refused = await decision(world, **over)
    assert refused.status_code == status, refused.text
    assert message in refused.json()["message"]
    assert (await operator(world))["evaluation"]["decisions"] == []
