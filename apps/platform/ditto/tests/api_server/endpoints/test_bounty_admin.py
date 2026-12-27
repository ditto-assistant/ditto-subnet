"""Operator reads: the private bounty audit, review and settlement queues (P5).

Public views hide operators; these admin reads must show every control, actor
and reason so Backroom can run and audit the workflow without the UI.
"""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest
from sqlalchemy import event

from ditto.tests.api_server.endpoints.test_bounties import publish as publish_bounty
from ditto.tests.api_server.endpoints.test_bounty_claims import (
    _ADMIN_TOKEN,
    _HEADERS,
    ALICE,
    BOB,
    CAROL,
    CLAIMS,
    DAVE,
    ISSUE,
    REPO,
    World,
)
from ditto.tests.api_server.endpoints.test_bounty_reviews import (
    ADMIN,
    appeal,
    claimed,
    events,
    review,
    submit,
    travel,
    withdraw,
)
from ditto.tests.api_server.endpoints.test_bounty_settlement import (
    accepted,
    approve,
    award,
    dispatch,
    obligation,
    policy,
)

pytestmark = pytest.mark.asyncio


@pytest.fixture
async def world(app, client, session_maker):
    return World(app, client, session_maker)


async def operator(world) -> dict:
    bounty_id = world.detail["summary"]["bounty_id"]
    read = await world.client.get(f"{ADMIN}/{bounty_id}", headers=_HEADERS)
    assert read.status_code == 200, read.text
    return read.json()


async def reopen(world, claim: dict) -> None:
    reopened = await world.client.post(
        f"{ADMIN}/slots/{claim['slot_id']}/reopen",
        headers=_HEADERS,
        json={
            "reason": "fixture reopen for history",
            "confirmation": f"REOPEN BOUNTY SLOT {REPO}#{ISSUE} ROUND 1 SLOT "
            f"{claim['position']}",
        },
    )
    assert reopened.status_code == 200, reopened.text


async def statements_of_operator_view(world, engine) -> tuple[int, dict]:
    statements: list[str] = []

    def count(_conn, _cursor, statement, *_args) -> None:
        statements.append(statement)

    event.listen(engine.sync_engine, "before_cursor_execute", count)
    try:
        view = await operator(world)
    finally:
        event.remove(engine.sync_engine, "before_cursor_execute", count)
    return len(statements), view


async def test_the_operator_view_reads_history_in_a_fixed_number_of_statements(
    world, engine
):
    await world.start(ALICE, BOB, CAROL, DAVE)
    # Every kind of record a claim view reads: payments, a submission and its
    # review, an appeal, a paid refund and an award, and a reopened claim.
    won = await accepted(world, ALICE)
    lost = (await submit(world, BOB, await claimed(world, BOB))).json()
    await review(world, lost, "reject")
    rejection = next(e for e in await events(world) if e["kind"] == "rejected")
    await appeal(world, BOB, lost, rejection["event_id"], "Fixture private statement.")
    await policy(world)
    granted = (await award(world, won, 40_000_000_000)).json()
    refund = obligation(granted, "fee_refund")
    await approve(world, refund)
    await dispatch(world, refund)
    left = await claimed(world, CAROL)
    assert (await withdraw(world, CAROL, left)).status_code == 200
    await reopen(world, left)
    before, view = await statements_of_operator_view(world, engine)
    assert len(view["claims"]) == 3
    # Lapsed and reopened slots keep adding claims to the bounty's history.
    for who in (DAVE, CAROL, DAVE):
        again = await claimed(world, who)
        assert (await withdraw(world, who, again)).status_code == 200
        await reopen(world, again)
    after, view = await statements_of_operator_view(world, engine)
    assert len(view["claims"]) == 6
    assert after == before


async def test_slot_actions_audit_what_they_changed(world):
    await world.start(ALICE, BOB)
    left = await claimed(world, ALICE)
    assert (await withdraw(world, ALICE, left)).status_code == 200
    reopened = await world.client.post(
        f"{ADMIN}/slots/{left['slot_id']}/reopen",
        headers=_HEADERS,
        json={
            "reason": "fixture reopen for audit",
            "confirmation": f"REOPEN BOUNTY SLOT {REPO}#{ISSUE} ROUND 1 SLOT 1",
        },
    )
    assert reopened.status_code == 200, reopened.text
    working = await claimed(world, BOB)
    cancelled = await world.client.post(
        f"{ADMIN}/slots/{working['slot_id']}/cancel",
        headers=_HEADERS,
        json={
            "kind": "system_fault",
            "reason": "fixture cancel for audit",
            "confirmation": f"CANCEL BOUNTY SLOT {REPO}#{ISSUE} ROUND 1 SLOT "
            f"{working['position']}",
        },
    )
    assert cancelled.status_code == 200, cancelled.text
    audit = {
        e["kind"]: (e["detail"], e["claim_id"])
        for e in (await operator(world))["audit"]
        if e["kind"] in ("slot_reopened", "slot_cancelled")
    }
    assert audit == {
        "slot_reopened": ("round 1 slot 1, was withdrawn", left["claim_id"]),
        "slot_cancelled": (
            f"round 1 slot {working['position']}, was claimed (system_fault)",
            working["claim_id"],
        ),
    }


async def test_the_review_queue_lists_overdue_first(world, monkeypatch):
    await world.start(ALICE, BOB, CAROL)
    first = (await submit(world, ALICE, await claimed(world, ALICE))).json()
    travel(monkeypatch, timedelta(days=1))
    second = (await submit(world, BOB, await claimed(world, BOB))).json()
    travel(monkeypatch, timedelta(days=7, hours=12))
    queue = (await world.client.get(f"{ADMIN}/queue/reviews", headers=_HEADERS)).json()
    assert [item["claim_id"] for item in queue["items"]] == [
        first["claim_id"],
        second["claim_id"],
    ]
    assert [item["overdue"] for item in queue["items"]] == [True, False]
    assert queue["items"][0]["reviewer_actor"] == "reviewer-private@example.com"
    assert queue["items"][0]["submission"]["head_sha"] == "ab" * 20
    # Each item carries its own claim's latest submission and claimed terms.
    assert [item["submission"]["submission_id"] for item in queue["items"]] == [
        first["submissions"][-1]["submission_id"],
        second["submissions"][-1]["submission_id"],
    ]
    assert {item["title"] for item in queue["items"]} == {
        world.detail["summary"]["title"]
    }
    overdue = (
        await world.client.get(
            f"{ADMIN}/queue/reviews", headers=_HEADERS, params={"overdue_only": True}
        )
    ).json()
    assert [item["claim_id"] for item in overdue["items"]] == [first["claim_id"]]


async def test_the_appeal_queue_lists_pending_appeals_longest_waiting_first(
    world, monkeypatch
):
    await world.start(ALICE, BOB, CAROL)
    alice = (await submit(world, ALICE, await claimed(world, ALICE))).json()
    bob = await claimed(world, BOB)
    carol = (await submit(world, CAROL, await claimed(world, CAROL))).json()
    await review(world, alice, "reject")
    await review(world, carol, "reject")
    trail = await events(world)

    def subject(kind: str, claim: dict) -> dict:
        return next(
            e for e in trail if e["kind"] == kind and e["claim_id"] == claim["claim_id"]
        )

    # Filed in neither claim nor event order: Carol, then Bob, then Alice.
    travel(monkeypatch, timedelta(hours=1))
    lost = subject("rejected", carol)
    filed = await appeal(world, CAROL, carol, lost["event_id"], "Carol's statement.")
    assert filed.status_code == 200, filed.text
    travel(monkeypatch, timedelta(days=6))
    assert (await submit(world, BOB, bob)).status_code == 409  # records the miss
    trail = await events(world)
    missed = subject("deadline_missed", bob)
    outage = await appeal(world, BOB, bob, missed["event_id"], "Outage.")
    assert outage.status_code == 200, outage.text
    travel(monkeypatch, timedelta(days=6, hours=1))
    assert (
        await appeal(
            world, ALICE, alice, subject("rejected", alice)["event_id"], "Mine."
        )
    ).status_code == 200
    # Bob's appeal is decided and leaves the queue.
    [bobs] = (await world.client.get(f"{CLAIMS}/{bob['claim_id']}")).json()["appeals"]
    denied = await world.client.post(
        f"{ADMIN}/appeals/{bobs['appeal_id']}/decision",
        headers=_HEADERS,
        json={
            "upheld": False,
            "reason": "fixture appeal review",
            "confirmation": f"DENY BOUNTY APPEAL {bobs['appeal_id']}",
        },
    )
    assert denied.status_code == 200, denied.text

    queue = await world.client.get(f"{ADMIN}/queue/appeals", headers=_HEADERS)
    assert queue.status_code == 200, queue.text
    assert queue.headers["cache-control"] == "no-store"
    items = queue.json()["items"]
    assert queue.json()["total"] == 2
    assert [item["claim_id"] for item in items] == [
        carol["claim_id"],
        alice["claim_id"],
    ]
    first = items[0]
    assert first["appeal_id"] == filed.json()["appeals"][0]["appeal_id"]
    assert (first["repo"], first["issue"], first["title"]) == (
        REPO,
        ISSUE,
        world.detail["summary"]["title"],
    )
    assert (first["slot_id"], first["round"], first["position"]) == (
        carol["slot_id"],
        1,
        carol["position"],
    )
    assert (first["hotkey"], first["github_login"]) == (
        CAROL.hotkey.ss58_address,
        CAROL.login,
    )
    assert (
        first["subject_event_id"],
        first["subject_kind"],
        first["subject_recorded_at"],
    ) == (lost["event_id"], "rejected", lost["recorded_at"])
    # Operators read the private statement, as the operator view shows it.
    assert first["statement"] == "Carol's statement."
    filed_at = [datetime.fromisoformat(item["filed_at"]) for item in items]
    assert filed_at == sorted(filed_at)
    assert all(item["appeal_id"] != bobs["appeal_id"] for item in items)


# A fixed id: parametrized ids must match across test workers.


async def test_the_operator_view_is_found_by_issue_and_never_cached(world):
    await world.start(ALICE)
    lookup = f"{ADMIN}?repo={REPO}&issue={ISSUE + 1}"
    missing = await world.client.get(lookup, headers=_ADMIN_TOKEN)
    assert missing.status_code == 404
    published = await publish_bounty(world.client, issue=ISSUE + 1)
    assert published.status_code == 200, published.text
    found = await world.client.get(lookup, headers=_ADMIN_TOKEN)
    assert found.status_code == 200, found.text
    # Unlike the public board, the read-back of a publication is never cached.
    assert found.headers["cache-control"] == "no-store"
    bounty_id = found.json()["detail"]["summary"]["bounty_id"]
    assert found.json()["detail"]["summary"]["issue"] == ISSUE + 1
    by_id = await world.client.get(f"{ADMIN}/{bounty_id}", headers=_ADMIN_TOKEN)
    assert found.json() == by_id.json()
