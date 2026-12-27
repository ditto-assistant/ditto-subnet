"""The approver rule, minting and the unpaid preview for merged contributions."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from sqlalchemy import func, select, update

from ditto.api_models.popi_contributions import PREVIEW_LABEL, REGISTRATION_NOTICE
from ditto.api_server import popi as lane
from ditto.db.models import PopiCapability, PopiReceipt, PopiSettings
from ditto.tests.api_server.endpoints.test_bounty_claims import ALICE, BOB
from ditto.tests.api_server.endpoints.test_popi_contribution_checks import (
    ADMIN,
    HEADERS,
    MERGE,
    NOW_SHA,
    Fixture,
    _commit,
    _ready,
    fx,
)

__all__ = ["fx"]

OWNER, SECOND = HEADERS["X-Admin-Actor"], "second@example.com"
PREVIEW = "/api/v1/public/popi/contributions/preview"


async def _policy(fx: Fixture, **over: Any) -> None:
    policy = {
        "owner_confirmed": True,
        "operators": [
            {"actor": OWNER, "github_user_id": 9001},
            {"actor": SECOND, "github_user_id": 9002},
        ],
        **over,
    }
    async with fx.world.maker() as session, session.begin():
        await session.execute(
            update(PopiSettings).values(contribution_policy=policy, mode="hybrid")
        )


async def _view(fx: Fixture, contribution: str) -> dict:
    items = (await fx.client.get(ADMIN, headers=HEADERS)).json()["items"]
    return next(item for item in items if item["contribution_id"] == contribution)


async def _decide(
    fx: Fixture, contribution: str, kind: str, tier: str | None, **over: Any
) -> httpx.Response:
    actor = over.pop("actor", OWNER)
    latest = (await _view(fx, contribution))["latest_check"]
    return await fx.client.post(
        f"{ADMIN}/{contribution}/decisions",
        headers={**HEADERS, "X-Admin-Actor": actor},
        json={
            "kind": kind,
            "tier": tier,
            "check_id": latest["check_id"],
            "reason": "Fits the published task",
            **over,
        },
    )


async def _mint(fx: Fixture, contribution: str, tier: str = "T1") -> httpx.Response:
    return await fx.client.post(
        f"{ADMIN}/{contribution}/mint",
        headers=HEADERS,
        json={"tier": tier, "confirmation": "MINT CONTRIBUTION RECEIPT fix-one"},
    )


async def _checked(fx: Fixture, **policy: Any) -> str:
    contribution = await _ready(fx)
    await _policy(fx, **policy)
    await fx.check(contribution)
    return contribution


async def test_ditto_and_one_person_can_mint_and_payouts_do_not_move(
    fx: Fixture,
) -> None:
    contribution = await _checked(fx)
    at = datetime.now(UTC)
    async with fx.world.maker() as session:
        before = await lane.build_weight_envelope(session, as_of=at)
        capabilities = await session.scalar(
            select(func.count()).select_from(PopiCapability)
        )
    assert (await _mint(fx, contribution)).status_code == 409

    proposed = await _decide(fx, contribution, "propose_tier", "T1")
    assert proposed.status_code == 200, proposed.text
    assert proposed.json()["approval"]["human_approvals_required"] == 1
    assert proposed.json()["approval"]["approved"] is False
    approved = await _decide(fx, contribution, "approve", "T1")
    assert approved.json()["approval"]["approved"] is True

    minted = await _mint(fx, contribution)
    assert minted.status_code == 201, minted.text
    assert minted.json()["receipt_id"]
    assert (await _mint(fx, contribution)).status_code == 409
    assert (await _decide(fx, contribution, "reject", None)).status_code == 409

    async with fx.world.maker() as session:
        receipt = await session.scalar(select(PopiReceipt))
        assert receipt is not None
        assert receipt.miner_hotkey == ALICE.hotkey.ss58_address
        assert receipt.miner_coldkey == ALICE.coldkey.ss58_address
        assert receipt.contributor_github_user_id == ALICE.user_id
        assert receipt.shipped_at is None
        assert receipt.taper_started_at == receipt.created_at
        after = await lane.build_weight_envelope(session, as_of=at)
        # A merged fix is not a product capability for the council to cite.
        assert capabilities == await session.scalar(
            select(func.count()).select_from(PopiCapability)
        )
    assert before is not None and after is not None
    assert after.model_dump_json() == before.model_dump_json()

    row = (await fx.client.get("/api/v1/public/popi/receipts")).json()["items"][0]
    assert (row["track"], row["state"]) == ("merged_contribution", "merged")
    log = await fx.client.get("/api/v1/public/popi/receipt-audit")
    assert log.status_code == 200, log.text
    (entry,) = log.json()["items"]
    assert entry["action"] == "mint" and "one person" in entry["reason"]
    assert "Fits the published task" not in log.text and OWNER not in log.text


async def test_minting_waits_for_the_owner(fx: Fixture) -> None:
    contribution = await _checked(fx, owner_confirmed=False)
    await _decide(fx, contribution, "propose_tier", "T1")
    await _decide(fx, contribution, "approve", "T1")
    refused = await _mint(fx, contribution)
    assert refused.status_code == 409 and "owner confirms" in refused.text


@pytest.mark.parametrize("case", ["no_ditto_review", "above_task", "T3"])
async def test_two_people_are_needed(fx: Fixture, case: str) -> None:
    if case == "no_ditto_review":
        fx.repo.reviews = []
    # The task was published with a T2 maximum.
    tier = "T1" if case == "no_ditto_review" else "T3"
    contribution = await _checked(fx)
    await _decide(fx, contribution, "propose_tier", tier)
    for _ in range(2):
        once = await _decide(fx, contribution, "approve", tier)
        assert once.json()["approval"]["human_approvals"] == 1
        assert once.json()["approval"]["approved"] is False
    assert (await _mint(fx, contribution, tier)).status_code == 409
    twice = await _decide(fx, contribution, "approve", tier, actor=SECOND)
    assert twice.json()["approval"]["approved"] is True
    assert (await _mint(fx, contribution, tier)).status_code == 201


async def test_nobody_decides_on_their_own_work(fx: Fixture) -> None:
    contribution = await _checked(fx)

    async def refused(**policy: Any) -> None:
        await _policy(fx, **policy)
        for kind, tier in (("propose_tier", "T1"), ("approve", "T1"), ("reject", None)):
            response = await _decide(fx, contribution, kind, tier)
            assert response.status_code == 403, response.text

    def operator(account: int) -> list[dict]:
        return [{"actor": OWNER, "github_user_id": account}]

    await refused(operators=[])
    await refused(operators=operator(ALICE.user_id))
    # A co-author.
    fx.repo.commits.append(_commit("e" * 40, "more", author=9001))
    await fx.check(contribution)
    await refused()
    fx.repo.commits.pop()
    await fx.check(contribution)
    # An operator who has linked another hotkey of the paid coldkey.
    await fx.world.link(replace(BOB, coldkey=ALICE.coldkey))
    await refused(operators=operator(BOB.user_id))


async def test_new_facts_void_an_approval_but_time_does_not(fx: Fixture) -> None:
    contribution = await _checked(fx)
    await _decide(fx, contribution, "propose_tier", "T1")
    await _decide(fx, contribution, "approve", "T1")
    await fx.check(contribution)
    assert (await _view(fx, contribution))["approval"]["approved"] is True

    fx.repo.trees[NOW_SHA] = {}
    await fx.check(contribution)
    assert (await _view(fx, contribution))["approval"]["approved"] is False
    assert (await _decide(fx, contribution, "approve", "T1")).status_code == 200
    # Another proposal voids it again, and so does a rejection.
    await _decide(fx, contribution, "propose_tier", "T2")
    assert (await _view(fx, contribution))["approval"]["human_approvals"] == 0
    assert (await _decide(fx, contribution, "approve", "T1")).status_code == 409
    await _decide(fx, contribution, "reject", None)
    assert (await _decide(fx, contribution, "approve", "T2")).status_code == 409


async def test_a_revert_found_while_minting_stops_it(fx: Fixture) -> None:
    contribution = await _checked(fx)
    await _decide(fx, contribution, "propose_tier", "T1")
    await _decide(fx, contribution, "approve", "T1")
    fx.repo.later.insert(0, _commit("d" * 40, f"x\n\nThis reverts commit {MERGE}."))
    refused = await _mint(fx, contribution)
    assert refused.status_code == 409 and "reverted" in refused.text


async def test_a_revert_after_minting_asks_for_review(fx: Fixture) -> None:
    contribution = await _checked(fx)
    await _decide(fx, contribution, "propose_tier", "T1")
    await _decide(fx, contribution, "approve", "T1")
    assert (await _mint(fx, contribution)).status_code == 201
    assert (await _view(fx, contribution))["receipt_needs_review"] is False
    fx.repo.later.insert(0, _commit("d" * 40, f"x\n\nThis reverts commit {MERGE}."))
    await fx.check(contribution)
    assert (await _view(fx, contribution))["receipt_needs_review"] is True


async def test_waiting_work_can_have_a_tier_but_no_approval(fx: Fixture) -> None:
    fx.repo.merged = datetime.now(UTC) - timedelta(days=1)
    contribution = await _checked(fx)
    assert (await _decide(fx, contribution, "propose_tier", "T1")).status_code == 200
    assert (await _decide(fx, contribution, "approve", "T1")).status_code == 409


def _vote(family: str, tier: str | None) -> dict:
    return {
        "model_family": family,
        "model_id": f"{family}-1",
        "verdict": "accept" if tier else "reject",
        "novelty": 3,
        "generalizability": 3,
        "product_fit": 3,
        "impact_tier": tier,
        "rationale": "Meets the acceptance evidence.",
    }


async def test_council_votes_must_support_the_tier(fx: Fixture) -> None:
    contribution = await _checked(fx)
    votes = [_vote("a", "T1"), _vote("b", "T2")]
    # The council's consensus is the lower tier.
    for tier, council, status in (
        ("T2", votes, 422),
        ("T1", [_vote("a", "T1"), _vote("b", None)], 422),
        ("T1", [_vote("a", "T1"), _vote("a", "T1")], 422),
        ("T1", votes, 200),
    ):
        response = await _decide(
            fx, contribution, "propose_tier", tier, council_votes=council
        )
        assert response.status_code == status, response.text
    decision = (await _view(fx, contribution))["decisions"][-1]
    assert decision["source"] == "council" and len(decision["council_votes"]) == 2


async def test_preview_shows_blocked_work_and_never_says_paid(fx: Fixture) -> None:
    fx.world.agreement = None
    await fx.world.link(ALICE, sign_cla=False)
    contribution = await fx.registered()
    await _policy(fx, owner_confirmed=False)
    await fx.check(contribution)
    empty = (await fx.client.get(PREVIEW)).json()
    assert empty["entries"] == [] and empty["awaiting_tier"] == 1

    await _decide(fx, contribution, "propose_tier", "T2")
    preview = (await fx.client.get(PREVIEW)).json()
    assert preview["label"] == PREVIEW_LABEL
    assert preview["registration_notice"] == REGISTRATION_NOTICE
    assert preview["paid_share_bps"] == 0 and preview["preview_share_bps"] == 500
    assert preview["agreement_published"] is False
    (entry,) = preview["entries"]
    assert entry["status"] == "blocked" and entry["tier_basis"] == "proposed"
    assert entry["blockers"][0]["code"] == "cla_not_published"
    assert entry["hotkey_registered"] is False
    assert entry["would_have_received_share"] == pytest.approx(
        0.05 * entry["counted_credit"] / 4.0
    )
    text = str(preview).lower()
    assert "earned" not in text
    assert OWNER not in text


async def test_preview_leaves_out_staff_and_reverted_work(fx: Fixture) -> None:
    contribution = await _checked(fx)
    await _decide(fx, contribution, "propose_tier", "T1")
    assert len((await fx.client.get(PREVIEW)).json()["entries"]) == 1
    private = await fx.client.get(f"{ADMIN}/preview", headers=HEADERS)
    assert len(private.json()["entries"]) == 1
    assert private.headers["cache-control"] == "no-store"
    fx.repo.association = "MEMBER"
    await fx.check(contribution)
    assert (await fx.client.get(PREVIEW)).json()["entries"] == []


def test_links_join_people_for_the_cap() -> None:
    # Account 1 is paid at ck-1, account 2 at ck-2. Only a link joins them.
    held = [("ck-1", 1), ("ck-2", 2)]
    apart = lane.ContributorPeople(held)
    joined = lane.ContributorPeople([*held, ("ck-2", 1)])
    for people, total in ((apart, 16.0), (joined, 12.0)):
        capped = lane.cap_credits(
            [(people.of_coldkey(coldkey), 8.0) for coldkey, _ in held], cap=12.0
        )
        assert sum(capped) == pytest.approx(total)
