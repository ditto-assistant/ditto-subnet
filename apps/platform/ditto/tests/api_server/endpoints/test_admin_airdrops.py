"""Contract tests for Backroom airdrop runs (SN-490).

Every execution here goes through a simulated or test-only executor. Nothing
in this module, or in the shipped runtime, can move funds or credits.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from dataclasses import dataclass, field, replace
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ditto.api_models.airdrop import AIRDROP_MAX_RECIPIENTS, AIRDROP_MAX_TOTAL
from ditto.api_server.airdrop import AirdropSettlement, default_executors
from ditto.api_server.dependencies import get_session
from ditto.db.models import (
    AdminActivity,
    AirdropRecipient,
    AirdropRun,
    MinerDittoLink,
)

pytestmark = pytest.mark.asyncio

_ADMIN_TOKEN = "test-admin-token-at-least-32-characters"
_ACTOR = "operator@omniaura.ai"
_HEADERS = {"Authorization": f"Bearer {_ADMIN_TOKEN}", "X-Admin-Actor": _ACTOR}
_ALICE = "5GrwvaEF5zXb26Fz9rcQpDWS57CtERHpNehXCPcNoHGKutQY"
_BOB = "5FHneW46xGXgs5mUiveU4sbTyGBzmstUspZC92UhjJM694ty"
_CHARLIE = "5FLSigC9HGRKVhB9FiEo4Y3koPsNmBmLJbpXg2mp1hXcS59Y"
_DAVE = "5DAAnrj7VHTznn2AWBemMuyBwZWs6FNFjdyVXUeYum3PTXFy"
_ALPHA = 10**9


@dataclass
class _CountingExecutor:
    """Test executor: records every settle call and returns scripted outcomes."""

    name: str = "counting"
    live: bool = False
    calls: list[str] = field(default_factory=list)
    outcomes: dict[str, AirdropSettlement] = field(default_factory=dict)
    raises: set[str] = field(default_factory=set)
    delay: float = 0.0

    async def settle(self, *, run_id, asset, recipient_key, payee, amount):
        del run_id, asset, amount
        self.calls.append(payee)
        if self.delay:
            await asyncio.sleep(self.delay)
        if payee in self.raises:
            raise TimeoutError("broadcast outcome unknown")
        return self.outcomes.get(
            payee, AirdropSettlement("settled", receipt=f"test:{recipient_key[:8]}")
        )


@dataclass
class _Funding:
    name: str = "test-funding"
    balance: int | None = 0

    async def available(self, asset):
        del asset
        return self.balance


def _install(
    app: FastAPI,
    maker: async_sessionmaker[AsyncSession],
    *,
    executors: dict[tuple[str, str], Any] | None = None,
    funding: dict[str, Any] | None = None,
) -> None:
    app.state.config = replace(app.state.config, admin_api_token=_ADMIN_TOKEN)
    app.state.session_maker = maker
    if executors is not None:
        app.state.airdrop_executors = executors
    if funding is not None:
        app.state.airdrop_funding = funding

    async def _session() -> AsyncIterator[AsyncSession]:
        async with maker() as session:
            yield session

    app.dependency_overrides[get_session] = _session


def _request(
    *,
    key: str = "airdrop-test-0001",
    asset: str = "alpha",
    mode: str = "rehearsal",
    recipients: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    return {
        "asset": asset,
        "mode": mode,
        "idempotency_key": key,
        "reason": "thank early SN118 miners",
        "recipients": recipients
        if recipients is not None
        else [
            {"kind": "wallet", "address": _ALICE, "amount": _ALPHA},
            {"kind": "wallet", "address": _BOB, "amount": _ALPHA // 2},
        ],
    }


async def _preview(client: httpx.AsyncClient, body: dict[str, Any]) -> dict[str, Any]:
    response = await client.post(
        "/api/v1/admin/airdrops/preview", headers=_HEADERS, json=body
    )
    assert response.status_code == 200, response.text
    return response.json()


async def _execute(
    client: httpx.AsyncClient, body: dict[str, Any], preview: dict[str, Any]
) -> httpx.Response:
    return await client.post(
        "/api/v1/admin/airdrops/execute",
        headers=_HEADERS,
        json={
            **body,
            "dry_run": False,
            "confirmation_digest": preview["confirmation_digest"],
            "confirmation": preview["confirmation"],
        },
    )


async def _run(client: httpx.AsyncClient, body: dict[str, Any]) -> httpx.Response:
    """Preview, then execute exactly what the preview showed."""
    return await _execute(client, body, await _preview(client, body))


async def _count(maker: async_sessionmaker[AsyncSession], model: type) -> int:
    async with maker() as session:
        return int(await session.scalar(select(func.count()).select_from(model)) or 0)


async def test_execute_defaults_to_dry_run(
    app: FastAPI,
    client: httpx.AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    _install(app, session_maker)

    response = await client.post(
        "/api/v1/admin/airdrops/execute", headers=_HEADERS, json=_request()
    )

    assert response.status_code == 200, response.text
    assert response.json()["dry_run"] is True
    assert response.json()["run"] is None
    assert response.json()["preview"]["ready"] is True
    assert await _count(session_maker, AirdropRun) == 0


async def test_rehearsal_settles_audits_and_retry_never_pays_twice(
    app: FastAPI,
    client: httpx.AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    executor = _CountingExecutor()
    _install(app, session_maker, executors={("alpha", "rehearsal"): executor})
    body = _request()
    preview = await _preview(client, body)

    first = await _execute(client, body, preview)

    assert first.status_code == 200, first.text
    run = first.json()["run"]
    assert first.json()["dry_run"] is False
    assert run["status"] == "settled"
    assert run["resumed"] is False
    assert run["mode"] == "rehearsal"
    assert run["actor"] == _ACTOR
    assert run["settled_amount"] == _ALPHA + _ALPHA // 2
    assert run["counts"] == {"settled": 2}
    assert run["completed_at"] is not None
    assert [row["status"] for row in run["recipients"]] == ["settled", "settled"]
    assert all(row["receipt"].startswith("test:") for row in run["recipients"])
    assert executor.calls == [_ALICE, _BOB]

    retry = await _execute(client, body, preview)

    assert retry.status_code == 200, retry.text
    assert retry.json()["run"]["run_id"] == run["run_id"]
    assert retry.json()["run"]["resumed"] is True
    assert executor.calls == [_ALICE, _BOB]
    assert await _count(session_maker, AirdropRun) == 1
    assert await _count(session_maker, AirdropRecipient) == 2

    async with session_maker() as session:
        audited = (
            await session.scalars(
                select(AdminActivity).where(
                    AdminActivity.action == "/api/v1/admin/airdrops/execute"
                )
            )
        ).all()
    assert [row.actor for row in audited] == [_ACTOR, _ACTOR]
    # Recipients and amounts never reach the public audit projection.
    assert all(row.details == {} for row in audited)

    report = await client.get(
        f"/api/v1/admin/airdrops/{run['run_id']}", headers=_HEADERS
    )
    assert report.status_code == 200
    assert report.json()["recipients"] == run["recipients"]


async def test_concurrent_executes_of_one_key_send_each_recipient_once(
    app: FastAPI,
    client: httpx.AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    executor = _CountingExecutor(delay=0.05)
    _install(app, session_maker, executors={("alpha", "rehearsal"): executor})
    body = _request()
    preview = await _preview(client, body)

    responses = await asyncio.gather(
        *(_execute(client, body, preview) for _ in range(3))
    )

    assert all(response.status_code == 200 for response in responses)
    assert len({response.json()["run"]["run_id"] for response in responses}) == 1
    assert sorted(executor.calls) == sorted([_ALICE, _BOB])
    assert await _count(session_maker, AirdropRun) == 1


async def test_digest_phrase_and_actor_are_required(
    app: FastAPI,
    client: httpx.AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    _install(app, session_maker)
    body = _request()
    preview = await _preview(client, body)

    stale = await client.post(
        "/api/v1/admin/airdrops/execute",
        headers=_HEADERS,
        json={
            **body,
            "dry_run": False,
            "confirmation_digest": "0" * 64,
            "confirmation": preview["confirmation"],
        },
    )
    wrong_phrase = await client.post(
        "/api/v1/admin/airdrops/execute",
        headers=_HEADERS,
        json={
            **body,
            "dry_run": False,
            "confirmation_digest": preview["confirmation_digest"],
            "confirmation": "AIRDROP EVERYTHING",
        },
    )
    no_actor = await client.post(
        "/api/v1/admin/airdrops/execute",
        headers={"Authorization": _HEADERS["Authorization"]},
        json={
            **body,
            "dry_run": False,
            "confirmation_digest": preview["confirmation_digest"],
            "confirmation": preview["confirmation"],
        },
    )

    assert stale.status_code == 409
    assert wrong_phrase.status_code == 422
    assert preview["confirmation"] in wrong_phrase.text
    assert no_actor.status_code == 422
    assert await _count(session_maker, AirdropRun) == 0


async def test_refused_rows_block_execution(
    app: FastAPI,
    client: httpx.AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    _install(app, session_maker)
    body = _request(
        recipients=[
            {"kind": "wallet", "address": _ALICE, "amount": 1},
            {"kind": "wallet", "address": _ALICE, "amount": 2},
            {"kind": "wallet", "address": "not-an-address", "amount": 3},
            {"kind": "account", "address": _BOB, "amount": 4},
        ]
    )

    preview = await _preview(client, body)

    assert [row["refused"] for row in preview["recipients"]] == [
        None,
        "duplicate recipient; combine the amounts into one row",
        "not a valid SS58 address",
        "alpha pays wallet recipients only",
    ]
    assert preview["recipient_count"] == 1
    assert preview["refused_count"] == 3
    assert preview["total_amount"] == 1
    assert preview["ready"] is False
    assert (await _execute(client, body, preview)).status_code == 409
    assert await _count(session_maker, AirdropRun) == 0


async def test_live_mode_is_refused_without_a_live_executor(
    app: FastAPI,
    client: httpx.AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    # A rehearsal executor registered under "live" must not be accepted either.
    _install(
        app,
        session_maker,
        executors={**default_executors(), ("alpha", "live"): _CountingExecutor()},
    )
    body = _request(mode="live")

    preview = await _preview(client, body)

    assert preview["executor"] is None
    assert preview["confirmation"] == "AIRDROP 1.5 ALPHA TO 2 RECIPIENTS"
    assert any("no live executor" in b for b in preview["blockers"])
    assert (await _execute(client, body, preview)).status_code == 409
    listing = await client.get("/api/v1/admin/airdrops", headers=_HEADERS)
    assert {
        row["asset"]: row["live_executor"] for row in listing.json()["policy"]["assets"]
    } == {
        "alpha": None,
        "ditto_credits": None,
    }
    assert await _count(session_maker, AirdropRun) == 0


async def test_live_runs_require_a_sufficient_funding_balance(
    app: FastAPI,
    client: httpx.AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    live = _CountingExecutor(name="test-live", live=True)
    funding = _Funding(balance=_ALPHA)
    _install(
        app,
        session_maker,
        executors={("alpha", "live"): live},
        funding={"alpha": funding},
    )
    body = _request(mode="live")

    short = await _preview(client, body)

    assert short["balance"] == {
        "status": "insufficient",
        "source": "test-funding",
        "available": _ALPHA,
        "required": _ALPHA + _ALPHA // 2,
        "detail": f"test-funding is short by {_ALPHA // 2}.",
    }
    assert "live funding balance is insufficient" in short["blockers"]
    assert (await _execute(client, body, short)).status_code == 409

    funding.balance = 2 * _ALPHA
    enough = await _preview(client, body)
    executed = await _execute(client, body, enough)

    assert executed.status_code == 200, executed.text
    assert executed.json()["run"]["mode"] == "live"
    assert executed.json()["run"]["executor"] == "test-live"
    assert live.calls == [_ALICE, _BOB]


async def test_failed_and_uncertain_rows_are_reported_and_never_resent(
    app: FastAPI,
    client: httpx.AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    executor = _CountingExecutor(
        outcomes={_BOB: AirdropSettlement("failed", error="destination refused")},
        raises={_CHARLIE},
    )
    _install(app, session_maker, executors={("alpha", "rehearsal"): executor})
    body = _request(
        recipients=[
            {"kind": "wallet", "address": _ALICE, "amount": 1},
            {"kind": "wallet", "address": _BOB, "amount": 2},
            {"kind": "wallet", "address": _CHARLIE, "amount": 3},
        ]
    )
    preview = await _preview(client, body)

    first = (await _execute(client, body, preview)).json()["run"]
    retry = (await _execute(client, body, preview)).json()["run"]

    assert first["status"] == "needs_attention"
    assert first["counts"] == {"failed": 1, "settled": 1, "uncertain": 1}
    assert [row["status"] for row in first["recipients"]] == [
        "settled",
        "failed",
        "uncertain",
    ]
    assert first["recipients"][1]["error"] == "destination refused"
    assert "broadcast outcome unknown" in first["recipients"][2]["error"]
    assert first["settled_amount"] == 1
    assert retry["resumed"] is True
    assert executor.calls == [_ALICE, _BOB, _CHARLIE]


async def test_ditto_credit_accounts_resolve_through_verified_links(
    app: FastAPI,
    client: httpx.AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    _install(app, session_maker)
    async with session_maker() as session, session.begin():
        session.add_all(
            [
                MinerDittoLink(
                    miner_hotkey=_ALICE, ditto_user_id="ditto-user-1", linked_via="cli"
                ),
                MinerDittoLink(
                    miner_hotkey=_BOB, ditto_user_id="ditto-user-1", linked_via="cli"
                ),
                MinerDittoLink(
                    miner_hotkey=_CHARLIE,
                    ditto_user_id="ditto-user-2",
                    linked_via="dashboard",
                ),
            ]
        )
    async with session_maker() as session, session.begin():
        await session.execute(
            text(
                "UPDATE miner_ditto_links SET revoked_at = now() "
                "WHERE miner_hotkey = :h"
            ),
            {"h": _CHARLIE},
        )
    body = _request(
        asset="ditto_credits",
        recipients=[
            {"kind": "account", "address": _ALICE, "amount": 5 * 10**9},
            {"kind": "account", "address": _BOB, "amount": 5 * 10**9},
            {"kind": "account", "address": _CHARLIE, "amount": 5 * 10**9},
            {"kind": "account", "address": _DAVE, "amount": 5 * 10**9},
            {"kind": "wallet", "address": _DAVE, "amount": 5 * 10**9},
        ],
    )

    preview = await _preview(client, body)

    assert preview["unit"] == "credit"
    assert [(row["payee"], row["refused"]) for row in preview["recipients"]] == [
        ("ditto-user-1", None),
        (None, "another row already pays this Ditto account"),
        (None, "hotkey has no active Sign in with Ditto link"),
        (None, "hotkey has no active Sign in with Ditto link"),
        (None, "ditto_credits pays account recipients only"),
    ]
    assert preview["ready"] is False

    single = _request(
        asset="ditto_credits",
        recipients=[{"kind": "account", "address": _ALICE, "amount": 5 * 10**9}],
    )
    ready = await _preview(client, single)
    assert (
        ready["confirmation"]
        == "AIRDROP 5000000000 DITTO CREDITS TO 1 RECIPIENT AS REHEARSAL"
    )
    executed = await _execute(client, single, ready)
    assert executed.status_code == 200, executed.text
    assert executed.json()["run"]["recipients"][0]["payee"] == "ditto-user-1"
    assert executed.json()["run"]["recipients"][0]["receipt"].startswith("rehearsal:")


async def test_list_filters_runs_and_reports_policy(
    app: FastAPI,
    client: httpx.AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    _install(app, session_maker)
    for key in ("airdrop-test-0001", "airdrop-test-0002"):
        body = _request(key=key)
        assert (await _run(client, body)).status_code == 200

    listing = await client.get("/api/v1/admin/airdrops", headers=_HEADERS)
    filtered = await client.get(
        "/api/v1/admin/airdrops",
        headers=_HEADERS,
        params={"idempotency_key": "airdrop-test-0001"},
    )

    assert listing.status_code == 200
    assert listing.headers["cache-control"] == "no-store"
    assert [run["idempotency_key"] for run in listing.json()["runs"]] == [
        "airdrop-test-0002",
        "airdrop-test-0001",
    ]
    assert listing.json()["policy"]["max_recipients"] == AIRDROP_MAX_RECIPIENTS
    assert {
        row["asset"]: (row["rehearsal_executor"], row["max_total_amount"])
        for row in listing.json()["policy"]["assets"]
    } == {
        "alpha": ("simulated", AIRDROP_MAX_TOTAL["alpha"]),
        "ditto_credits": ("simulated", AIRDROP_MAX_TOTAL["ditto_credits"]),
    }
    assert [run["idempotency_key"] for run in filtered.json()["runs"]] == [
        "airdrop-test-0001"
    ]
    missing = await client.get(
        "/api/v1/admin/airdrops/00000000-0000-0000-0000-000000000000",
        headers=_HEADERS,
    )
    assert missing.status_code == 404


async def test_malformed_requests_are_422(
    app: FastAPI,
    client: httpx.AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    _install(app, session_maker)
    body = _request()

    padded = await client.post(
        "/api/v1/admin/airdrops/preview",
        headers=_HEADERS,
        json={**body, "reason": "        x"},
    )
    too_large = await client.post(
        "/api/v1/admin/airdrops/preview",
        headers=_HEADERS,
        json=_request(
            recipients=[
                {
                    "kind": "wallet",
                    "address": _ALICE,
                    "amount": 8000 * _ALPHA + 1,
                }
            ]
        ),
    )
    no_digest = await client.post(
        "/api/v1/admin/airdrops/execute",
        headers=_HEADERS,
        json={**body, "dry_run": False},
    )

    assert padded.status_code == 422
    assert too_large.status_code == 422
    assert no_digest.status_code == 422
    assert await _count(session_maker, AirdropRun) == 0


async def test_resume_needs_funding_only_for_pending_rows(
    app: FastAPI,
    client: httpx.AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    live = _CountingExecutor(name="test-live", live=True)
    funding = _Funding(balance=2 * _ALPHA)
    _install(
        app,
        session_maker,
        executors={("alpha", "live"): live},
        funding={"alpha": funding},
    )
    body = _request(mode="live")
    assert (await _run(client, body)).status_code == 200

    funding.balance = 0
    resumed = await _preview(client, body)

    assert resumed["balance"]["required"] == 0
    assert resumed["balance"]["status"] == "sufficient"
    assert resumed["ready"] is True
    assert (await _execute(client, body, resumed)).json()["run"]["resumed"] is True
    assert live.calls == [_ALICE, _BOB]


async def test_ditto_credit_airdrop_coldkey_fallback_and_coldkey_swap_fail_closed(
    app: FastAPI,
    client: httpx.AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    from datetime import UTC, datetime, timedelta
    from uuid import uuid4

    import bittensor

    from ditto.api_models.agent_status import AgentStatus
    from ditto.db.models import Agent, ColdkeyDittoLink, EvaluationPayment

    _install(app, session_maker)
    now = datetime.now(UTC)
    ck_alice_old = bittensor.Keypair.create_from_uri("//AirdropCkAliceOld").ss58_address
    ck_alice_new = bittensor.Keypair.create_from_uri("//AirdropCkAliceNew").ss58_address
    ck_bob = bittensor.Keypair.create_from_uri("//AirdropCkBob").ss58_address
    ck_charlie_old = bittensor.Keypair.create_from_uri(
        "//AirdropCkCharlieOld"
    ).ss58_address
    ck_charlie_new = bittensor.Keypair.create_from_uri(
        "//AirdropCkCharlieNew"
    ).ss58_address

    def _agent_and_payment(
        hotkey: str, coldkey: str, ts: datetime
    ) -> tuple[Agent, EvaluationPayment]:
        agent = Agent(
            agent_id=uuid4(),
            miner_hotkey=hotkey,
            name=f"airdrop-{uuid4().hex[:6]}",
            sha256="b" * 64,
            status=AgentStatus.EVALUATING,
            created_at=ts,
        )
        pay = EvaluationPayment(
            agent_id=agent.agent_id,
            miner_hotkey=hotkey,
            miner_coldkey=coldkey,
            block_hash=f"0x{uuid4().hex}{uuid4().hex}",
            extrinsic_index=0,
            amount_rao=1_000_000,
            dest_address=_DAVE,
            timestamp=ts,
        )
        return agent, pay

    async with session_maker() as session, session.begin():
        # _BOB: no MinerDittoLink, paid by ck_bob which has an active ColdkeyDittoLink.
        a_bob, p_bob = _agent_and_payment(_BOB, ck_bob, now - timedelta(hours=1))
        # _ALICE: had MinerDittoLink bound to ck_alice_old, then swapped to ck_alice_new
        # (ck_alice_new has NO ColdkeyDittoLink) -> MUST fail closed (refused)!
        a_alice_old, p_alice_old = _agent_and_payment(
            _ALICE, ck_alice_old, now - timedelta(hours=2)
        )
        a_alice_new, p_alice_new = _agent_and_payment(
            _ALICE, ck_alice_new, now - timedelta(minutes=10)
        )
        # _CHARLIE: had MinerDittoLink bound to ck_charlie_old, then swapped to
        # ck_charlie_new WHICH HAS a ColdkeyDittoLink -> MUST pay ck_charlie_new's
        # Ditto account, NEVER ck_charlie_old's!
        a_charlie_old, p_charlie_old = _agent_and_payment(
            _CHARLIE, ck_charlie_old, now - timedelta(hours=2)
        )
        a_charlie_new, p_charlie_new = _agent_and_payment(
            _CHARLIE, ck_charlie_new, now - timedelta(minutes=5)
        )
        session.add_all([a_bob, a_alice_old, a_alice_new, a_charlie_old, a_charlie_new])
        await session.flush()
        session.add_all([p_bob, p_alice_old, p_alice_new, p_charlie_old, p_charlie_new])
        session.add_all(
            [
                MinerDittoLink(
                    miner_hotkey=_ALICE,
                    miner_coldkey=ck_alice_old,
                    ditto_user_id="prev-owner-alice",
                    linked_via="cli",
                ),
                MinerDittoLink(
                    miner_hotkey=_CHARLIE,
                    miner_coldkey=ck_charlie_old,
                    ditto_user_id="prev-owner-charlie",
                    linked_via="cli",
                ),
                ColdkeyDittoLink(
                    miner_coldkey=ck_bob,
                    ditto_user_id="ditto-ck-bob",
                    linked_via="cli",
                ),
                ColdkeyDittoLink(
                    miner_coldkey=ck_charlie_new,
                    ditto_user_id="ditto-ck-charlie-new",
                    linked_via="cli",
                ),
            ]
        )

    body = _request(
        key="airdrop-coldkey-fallback-and-swap",
        asset="ditto_credits",
        recipients=[
            {"kind": "account", "address": _BOB, "amount": 1_000},
            {"kind": "account", "address": _ALICE, "amount": 1_000},
            {"kind": "account", "address": _CHARLIE, "amount": 1_000},
        ],
    )
    preview = await _preview(client, body)
    assert [(row["payee"], row["refused"]) for row in preview["recipients"]] == [
        ("ditto-ck-bob", None),
        (None, "hotkey has no active Sign in with Ditto link"),
        ("ditto-ck-charlie-new", None),
    ]
    assert preview["ready"] is False

    # Executing only the two valid recipients settles to their exact coldkey links.
    clean = _request(
        key="airdrop-coldkey-fallback-clean",
        asset="ditto_credits",
        recipients=[
            {"kind": "account", "address": _BOB, "amount": 1_000},
            {"kind": "account", "address": _CHARLIE, "amount": 2_000},
        ],
    )
    clean_preview = await _preview(client, clean)
    assert clean_preview["ready"] is True
    executed = await _execute(client, clean, clean_preview)
    assert executed.status_code == 200, executed.text
    assert [row["payee"] for row in executed.json()["run"]["recipients"]] == [
        "ditto-ck-bob",
        "ditto-ck-charlie-new",
    ]


async def test_round_size_can_be_previewed_but_not_authorized_by_default(
    app: FastAPI,
    client: httpx.AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    _install(app, session_maker)
    body = _request(
        mode="live",
        recipients=[
            {"kind": "wallet", "address": _ALICE, "amount": 5100 * _ALPHA},
            {"kind": "wallet", "address": _BOB, "amount": 4900 * _ALPHA},
        ],
    )
    preview = await _preview(client, body)
    assert preview["total_amount"] == 10000 * _ALPHA
    assert not preview["ready"]
    assert (await _execute(client, body, preview)).status_code == 409


async def test_manual_alpha_reconciles_only_exact_finalized_transfer(
    app: FastAPI,
    client: httpx.AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    from unittest.mock import AsyncMock

    from ditto.api_server.airdrop_live import FINNEY, CustodyPolicy, ManualAlpha
    from ditto.chain import ExtrinsicInfo

    chain = AsyncMock()
    chain.get_finalized_block_hash.side_effect = lambda n: (
        FINNEY if n == 0 else "0x" + "f" * 64
    )
    chain.get_block_timestamp_ms.return_value = 1
    chain.check_extrinsic_success.return_value = True
    args = {
        "destination_coldkey": _ALICE,
        "origin_netuid": 118,
        "destination_netuid": 118,
        "alpha_amount": _ALPHA,
    }
    chain.get_extrinsic_at_block_hash.return_value = ExtrinsicInfo(
        block_number=100,
        extrinsic_index=1,
        extrinsic_hash="0x" + "a" * 64,
        signer_address=_CHARLIE,
        call_module="SubtensorModule",
        call_function="transfer_stake",
        call_args=args,
    )
    policy = CustodyPolicy(source=_CHARLIE, reserve_rao=5, cap_rao=2 * _ALPHA)

    def install(policy):
        _install(
            app,
            session_maker,
            executors={("alpha", "live"): ManualAlpha(policy, lambda: chain)},
            funding={"alpha": _Funding(balance=3 * _ALPHA)},
        )

    install(policy)
    listing = await client.get("/api/v1/admin/airdrops", headers=_HEADERS)
    alpha = next(r for r in listing.json()["policy"]["assets"] if r["asset"] == "alpha")
    assert alpha["max_total_amount"] == AIRDROP_MAX_TOTAL["alpha"]
    assert alpha["live_max_total_amount"] == 2 * _ALPHA
    body = _request(
        mode="live",
        recipients=[{"kind": "wallet", "address": _ALICE, "amount": _ALPHA}],
    )
    preview = await _preview(client, body)
    assert not preview["ready"]
    approved = policy.model_copy(
        update={"approved_digest": preview["confirmation_digest"]}
    )
    install(approved)
    preview = await _preview(client, body)
    assert preview["ready"]
    assert not (await _preview(client, dict(body, reason="different awards")))["ready"]
    install(approved.model_copy(update={"source": _BOB}))
    assert not (await _preview(client, body))["ready"]
    install(approved)
    proofs = dict(body, receipts={_ALICE: "100:1"})
    assert (await _execute(client, proofs, preview)).status_code == 409
    intent = await _execute(client, body, preview)
    assert intent.json()["run"]["settled_amount"] == 0
    assert (await _execute(client, proofs, preview)).status_code == 409
    chain.get_block_timestamp_ms.return_value = 4102444800123
    live = ManualAlpha(approved, lambda: chain)
    assert await live.verify("100:1", _ALICE, _ALPHA, 4102444800.122)
    with pytest.raises(ValueError, match="pre-intent"):
        await live.verify("100:1", _ALICE, _ALPHA, 4102444800.124)
    for key, value in [
        ("destination_netuid", 119),
        ("alpha_amount", 1),
        ("destination_coldkey", _BOB),
    ]:
        old = args[key]
        args[key] = value
        assert (await _execute(client, proofs, preview)).status_code == 409
        args[key] = old
    chain.check_extrinsic_success.return_value = False
    assert (await _execute(client, proofs, preview)).status_code == 409
    chain.check_extrinsic_success.return_value = True
    for _ in range(2):
        result = await _execute(client, proofs, preview)
        assert result.status_code == 200, result.text
        assert result.json()["run"]["settled_amount"] == _ALPHA
    assert await _count(session_maker, AirdropRun) == 1


async def test_custody_reserve_and_wrong_network():
    from unittest.mock import AsyncMock, MagicMock

    from ditto.api_server.airdrop_live import FINNEY, CustodyPolicy, ManualAlpha

    chain = MagicMock()
    reader = AsyncMock()
    chain._treasury_reader.return_value.__aenter__.return_value = reader
    reader.get_block_hash.return_value = FINNEY
    reader.client.runtime_call.return_value = {
        _CHARLIE: {118: {"total": 110, "available": 80, "locked": 30}}
    }
    policy = CustodyPolicy(source=_CHARLIE, reserve_rao=60, cap_rao=30)
    live = ManualAlpha(policy, lambda: chain)
    assert await live.available("alpha") == 20
    assert await live.available("ditto_credits") is None
    reader.get_block_hash.return_value = "wrong"
    assert await live.available("alpha") is None
