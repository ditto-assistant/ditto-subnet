"""The daily recheck: what it reads, what it reports and what it never does."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import func, select, text

from ditto.api_server import popi as lane
from ditto.api_server import popi_contribution_recheck as recheck
from ditto.db.models import (
    PopiContributionCheck,
    PopiContributionDecision,
    PopiReceipt,
    PopiReceiptAudit,
)
from ditto.tests.api_server.endpoints.test_bounty_claims import ALICE, BOB
from ditto.tests.api_server.endpoints.test_contributor_cla import (
    publish as publish_cla,
)
from ditto.tests.api_server.endpoints.test_popi_contribution_checks import (
    MERGE,
    Fixture,
    _commit,
    _ready,
    fx,
)
from ditto.tests.api_server.endpoints.test_popi_contribution_rewards import (
    _checked,
    _decide,
    _mint,
    _view,
)

__all__ = ["fx"]
HEALTH = "/api/v1/public/popi/contributions/health"


def _loop(fx: Fixture) -> recheck.ContributionRecheckLoop:
    state = fx.world.app.state
    return recheck.ContributionRecheckLoop(
        session_maker=fx.world.maker,
        github=state.github_link,
        chain=state.chain,
        netuid=118,
    )


async def _count(fx: Fixture, model: Any) -> int:
    async with fx.world.maker() as session:
        return await session.scalar(select(func.count()).select_from(model)) or 0


async def _decided(fx: Fixture) -> list[int]:
    return [
        await _count(fx, PopiReceiptAudit),
        await _count(fx, PopiContributionDecision),
    ]


async def _sweep(fx: Fixture, *, days: float = 1.01) -> int:
    return await _loop(fx).sweep(now=datetime.now(UTC) + timedelta(days=days))


async def _health(fx: Fixture) -> dict:
    async with fx.world.maker() as session:
        return (await recheck.health(session)).model_dump()


async def _minted(fx: Fixture) -> str:
    contribution = await _checked(fx)
    await _decide(fx, contribution, "propose_tier", "T1")
    await _decide(fx, contribution, "approve", "T1")
    assert (await _mint(fx, contribution)).status_code == 201
    return contribution


async def test_each_contribution_is_read_once_a_day(fx: Fixture) -> None:
    await _ready(fx)
    # Never checked, so it is due at once.
    assert await _loop(fx).sweep() == 1
    assert await _loop(fx).sweep() == 0
    assert await _sweep(fx) == 1
    assert await _count(fx, PopiContributionCheck) == 2


async def test_a_revert_is_reported_and_nothing_is_revoked(
    fx: Fixture, caplog: pytest.LogCaptureFixture
) -> None:
    contribution = await _minted(fx)
    assert (await _health(fx))["needs_attention"] == 0
    at = datetime.now(UTC)
    async with fx.world.maker() as session:
        before = await lane.build_weight_envelope(session, as_of=at)
    decided = await _decided(fx)
    fx.repo.later.insert(0, _commit("d" * 40, f"x\n\nThis reverts commit {MERGE}."))
    with caplog.at_level(logging.ERROR):
        assert await _sweep(fx) == 1
    assert "merged contributions need a person" in caplog.text

    view = await _view(fx, contribution)
    assert view["receipt_needs_review"] is True
    assert [note["code"] for note in view["attention"]] == ["reverted"]
    async with fx.world.maker() as session:
        receipt = await session.scalar(select(PopiReceipt))
        after = await lane.build_weight_envelope(session, as_of=at)
    assert receipt is not None and receipt.revoked_at is None and receipt.version == 1
    assert before is not None and after is not None
    assert after.model_dump_json() == before.model_dump_json()
    assert await _decided(fx) == decided


async def test_the_public_alert_counts_and_names_nobody(fx: Fixture) -> None:
    contribution = await _minted(fx)
    fx.repo.later.clear()
    await _sweep(fx)
    response = await fx.client.get(HEALTH)
    body = response.json()
    assert body["needs_attention"] == 1 and body["watched"] == 1
    assert len(body["digest"]) == 64
    for private in (contribution, ALICE.login, ALICE.hotkey.ss58_address, "reverted"):
        assert private not in response.text


async def test_a_moved_link_is_reported_on_a_receipt(fx: Fixture) -> None:
    contribution = await _minted(fx)
    async with fx.world.maker() as session, session.begin():
        await session.execute(text("UPDATE miner_github_links SET revoked_at = now()"))
    await _sweep(fx)
    codes = {n["code"] for n in (await _view(fx, contribution))["attention"]}
    assert codes == {"no_github_link"}

    await fx.world.link(replace(ALICE, hotkey=BOB.hotkey, coldkey=BOB.coldkey))
    await _sweep(fx, days=2.1)
    codes = {n["code"] for n in (await _view(fx, contribution))["attention"]}
    assert codes == {"link_moved"}


async def test_open_work_is_news_only_when_it_loses_something(fx: Fixture) -> None:
    fx.world.agreement = None
    await fx.world.link(ALICE, sign_cla=False)
    contribution = await fx.registered()
    await fx.check(contribution)
    # It never had an agreement: a blocker, and nothing to alert on.
    assert (await _health(fx))["needs_attention"] == 0

    fx.world.agreement = await publish_cla(fx.client)
    await fx.world.sign_cla(ALICE)
    await _sweep(fx)
    assert (await _view(fx, contribution))["latest_check"]["status"] == "ready"
    async with fx.world.maker() as session, session.begin():
        await session.execute(text("UPDATE miner_github_links SET revoked_at = now()"))
    await _sweep(fx, days=2.1)
    codes = {n["code"] for n in (await _view(fx, contribution))["attention"]}
    assert codes == {"no_github_link"}


async def test_settled_work_is_left_alone(fx: Fixture) -> None:
    contribution = await _checked(fx)
    fx.repo.later.insert(0, _commit("d" * 40, f"x\n\nThis reverts commit {MERGE}."))
    await fx.check(contribution)
    assert (await _health(fx))["needs_attention"] == 1
    assert (await _decide(fx, contribution, "reject", None)).status_code == 200
    health = await _health(fx)
    assert health["watched"] == health["needs_attention"] == 0
    assert (await _view(fx, contribution))["attention"] == []
    assert await _sweep(fx) == 0
    # A new proposal reopens it.
    assert (await _decide(fx, contribution, "propose_tier", "T1")).status_code == 200
    assert await _sweep(fx) == 1


async def test_a_revoked_receipt_is_settled(fx: Fixture) -> None:
    contribution = await _minted(fx)
    async with fx.world.maker() as session, session.begin():
        receipt = await session.scalar(select(PopiReceipt))
        assert receipt is not None
        receipt.revoked_at, receipt.revocation_reason = datetime.now(UTC), "Reverted."
    assert (await _health(fx))["watched"] == 0
    assert await _sweep(fx) == 0
    assert (await _view(fx, contribution))["receipt_needs_review"] is False


async def test_an_outage_records_nothing_and_becomes_overdue(fx: Fixture) -> None:
    await fx.check(await _ready(fx))
    fx.repo.down = True
    assert await _sweep(fx) == 0
    assert await _count(fx, PopiContributionCheck) == 1
    async with fx.world.maker() as session:
        soon = await recheck.health(
            session, now=datetime.now(UTC) + timedelta(hours=35)
        )
        late = await recheck.health(
            session, now=datetime.now(UTC) + timedelta(hours=37)
        )
    assert (soon.overdue_checks, soon.digest) == (0, None)
    assert late.overdue_checks == 1 and late.digest is not None


async def test_the_loop_starts_and_stops_cleanly(fx: Fixture) -> None:
    await _ready(fx)
    loop = _loop(fx)
    await loop.start()
    for _ in range(100):
        if await _count(fx, PopiContributionCheck):
            break
        await asyncio.sleep(0.05)
    await loop.aclose()
    assert await _count(fx, PopiContributionCheck) == 1
