"""Operator-granted upload credits: one per upload, recorded, never revenue."""

import asyncio
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import func, select, text
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ditto.api_server.popi_economics import _load_fee_counts_and_rao
from ditto.api_server.submission_fee_buyback import _sum_fees_in_window
from ditto.db.models import (
    Agent,
    BannedHotkey,
    EvaluationPayment,
    UploadCreditGrant,
)
from ditto.db.queries.upload_credit_grants import grant_upload_credit
from ditto.tests.api_server.endpoints.test_admin_upload_payments import (
    _COLDKEY,
    _HEADERS,
    _HOTKEY,
    _install,
    _proof,
    _seed_agent,
    _seed_payment,
)
from ditto.tests.api_server.endpoints.test_bounty_migrations import alembic

_REASON = "The upload never reached a validator."


async def _upload(
    maker: async_sessionmaker[AsyncSession], *, paid: bool = True
) -> UUID:
    now = datetime.now(UTC)
    agent_id = await _seed_agent(maker, name=f"old-{uuid4().hex[:8]}", created_at=now)
    if paid:
        await _seed_payment(
            maker,
            block_hash=_proof(str(agent_id)),
            block_time=now - timedelta(days=120),
            agent_id=agent_id,
        )
    return agent_id


def _body(agent_id: UUID, **changes: str) -> dict[str, str]:
    return {
        "reason": _REASON,
        "actor": "operator@example.com",
        "expected_sha256": agent_id.hex * 2,
        "confirmation": f"CREDIT {agent_id}",
        **changes,
    }


async def _grant(
    client: httpx.AsyncClient, agent_id: UUID, **changes: str
) -> httpx.Response:
    return await client.post(
        f"/api/v1/admin/upload-credits/{agent_id}",
        headers=_HEADERS,
        json=_body(agent_id, **changes),
    )


async def _preview(client: httpx.AsyncClient, agent_id: UUID) -> dict:
    response = await client.get(
        f"/api/v1/admin/upload-credits/{agent_id}", headers=_HEADERS
    )
    assert response.status_code == 200, response.text
    return response.json()


async def _grant_count(maker: async_sessionmaker[AsyncSession]) -> int:
    async with maker() as session:
        credits = await session.scalar(
            select(func.count())
            .select_from(EvaluationPayment)
            .where(EvaluationPayment.credit_origin == "operator_grant")
        )
        grants = await session.scalar(
            select(func.count()).select_from(UploadCreditGrant)
        )
    assert credits == grants
    return int(grants or 0)


@pytest.mark.asyncio
async def test_a_grant_records_who_why_and_which_upload(
    app: FastAPI,
    client: httpx.AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    _install(app, session_maker)
    agent_id = await _upload(session_maker)

    before = await _preview(client, agent_id)
    assert before["can_grant"] is True and before["grant"] is None
    assert before["original_amount_rao"] == 100_000_000
    assert await _grant_count(session_maker) == 0  # the preview changed nothing

    granted = await _grant(client, agent_id)
    assert granted.status_code == 200, granted.text
    body = granted.json()
    assert body["original_agent_id"] == str(agent_id)
    assert (body["miner_hotkey"], body["miner_coldkey"]) == (_HOTKEY, _COLDKEY)
    assert body["reason"] == _REASON
    assert body["granted_by"] == "operator@example.com"
    # No Backroom proof was sent, and the record says so.
    assert body["operator_proof"] == "missing"
    assert body["state"] == "unspent"
    assert datetime.fromisoformat(body["expires_at"]) == (
        datetime.fromisoformat(body["granted_at"]) + timedelta(days=90)
    )

    after = await _preview(client, agent_id)
    assert (after["can_grant"], after["refusal"]) == (False, "already_granted")
    assert after["grant"] == body
    listed = await client.get("/api/v1/admin/upload-credits", headers=_HEADERS)
    assert listed.json()["grants"] == [body]


@pytest.mark.asyncio
async def test_one_upload_never_gets_two_credits(
    app: FastAPI,
    client: httpx.AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    _install(app, session_maker)
    agent_id = await _upload(session_maker)

    together = await asyncio.gather(*(_grant(client, agent_id) for _ in range(4)))
    assert sorted(response.status_code for response in together) == [200, 409, 409, 409]
    # Spending the credit does not free the slot either.
    spent_on = await _seed_agent(
        session_maker, name="spent-on", created_at=datetime.now(UTC)
    )
    async with session_maker() as session, session.begin():
        credit = (
            await session.scalars(
                select(EvaluationPayment).where(
                    EvaluationPayment.credit_for_agent_id == agent_id
                )
            )
        ).one()
        credit.agent_id, credit.credit_for_agent_id = spent_on, None
    again = await _grant(client, agent_id)
    assert again.status_code == 409 and "already has a credit" in again.text
    assert await _grant_count(session_maker) == 1
    shown = (await _preview(client, agent_id))["grant"]
    assert (shown["state"], shown["spent_agent_id"]) == ("spent", str(spent_on))


@pytest.mark.asyncio
async def test_refused_grants_change_nothing(
    app: FastAPI,
    client: httpx.AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    _install(app, session_maker)
    agent_id = await _upload(session_maker)
    unpaid = await _upload(session_maker, paid=False)

    assert (await _grant(client, agent_id, reason="   short  ")).status_code == 422
    assert (await _grant(client, agent_id, actor=" ")).status_code == 422
    assert (await _grant(client, agent_id, confirmation="CREDIT")).status_code == 422
    assert (await _grant(client, agent_id, expected_sha256="0" * 64)).status_code == 409
    assert (await _grant(client, unpaid)).status_code == 409
    assert (await _grant(client, uuid4())).status_code == 404
    anonymous = await client.post(
        f"/api/v1/admin/upload-credits/{agent_id}", json=_body(agent_id)
    )
    assert anonymous.status_code in (401, 403)

    async with session_maker() as session, session.begin():
        session.add(BannedHotkey(hotkey=_HOTKEY, reason="test"))
    banned = await _grant(client, agent_id)
    assert banned.status_code == 409 and "banned" in banned.text
    assert await _grant_count(session_maker) == 0


@pytest.mark.asyncio
async def test_a_credit_is_not_counted_as_a_fee(
    app: FastAPI,
    client: httpx.AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    _install(app, session_maker)
    agent_id = await _upload(session_maker)
    window = {
        "window_start": datetime.now(UTC) - timedelta(days=365),
        "window_end": datetime.now(UTC) + timedelta(days=1),
    }

    async def fees() -> tuple:
        summary = await client.get("/api/v1/admin/miner-fees", headers=_HEADERS)
        export = await client.get(
            "/api/v1/admin/miner-fees/export.csv", headers=_HEADERS
        )
        assert summary.status_code == export.status_code == 200
        body = summary.json()
        body.pop("generated_at")
        async with session_maker() as session:
            return (
                body,
                export.text,
                await _load_fee_counts_and_rao(session, **window),
                await _sum_fees_in_window(session),
            )

    before = await fees()
    assert before[0]["paid_submissions"] == 1
    assert (await _grant(client, agent_id)).status_code == 200
    assert await fees() == before


@pytest.mark.asyncio
async def test_the_database_guards_the_record_and_the_amount(
    app: FastAPI,
    client: httpx.AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    _install(app, session_maker)
    agent_id = await _upload(session_maker)
    assert (await _grant(client, agent_id)).status_code == 200

    for statement in (
        "UPDATE upload_credit_grants SET reason = 'something else'",
        "DELETE FROM upload_credit_grants",
        # A credit that no operator granted must still have cost something.
        "UPDATE evaluation_payments SET credit_origin = NULL "
        "WHERE credit_origin = 'operator_grant'",
        "UPDATE evaluation_payments SET amount_rao = 0 WHERE credit_origin IS NULL",
        "UPDATE evaluation_payments SET amount_rao = 5 "
        "WHERE credit_origin = 'operator_grant'",
    ):
        async with session_maker() as session:
            with pytest.raises(DBAPIError):
                await session.execute(text(statement))
    async with session_maker() as session:
        assert await session.get(Agent, agent_id) is not None


@pytest.mark.asyncio
async def test_a_downgrade_with_a_grant_changes_nothing(
    app: FastAPI,
    client: httpx.AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    _install(app, session_maker)
    checks = text(
        "SELECT conname, convalidated, pg_get_constraintdef(oid) FROM pg_constraint "
        "WHERE conrelid = 'evaluation_payments'::regclass ORDER BY conname"
    )

    async def state() -> list:
        async with session_maker() as session:
            return [tuple(row) for row in await session.execute(checks)]

    before = await state()
    try:
        # Without a grant it runs both ways and restores the same checks.
        down = alembic("downgrade", "b27e5d90f1c4")
        assert down.returncode == 0, down.stderr
        assert await state() != before
        assert alembic("upgrade", "7c94e1b6d2a8").returncode == 0
        assert await state() == before

        agent_id = await _upload(session_maker)
        assert (await _grant(client, agent_id)).status_code == 200
        refused = alembic("downgrade", "b27e5d90f1c4")
        assert refused.returncode != 0
        assert "nothing was changed" in refused.stderr, refused.stderr
        assert await state() == before
        assert await _grant_count(session_maker) == 1
    finally:
        restored = alembic("upgrade", "head")
        assert restored.returncode == 0, restored.stderr


@pytest.mark.asyncio
async def test_another_rows_conflict_is_not_reported_as_a_second_grant(
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    agent_id = await _upload(session_maker)
    async with session_maker() as session:
        payment = await session.get(EvaluationPayment, (_proof(str(agent_id)), 12))
        assert payment is not None
        other = EvaluationPayment(
            block_hash=_proof("other"),
            extrinsic_index=12,
            agent_id=agent_id,  # already paid for by the first payment
            miner_hotkey=_HOTKEY,
            miner_coldkey=_COLDKEY,
            amount_rao=1,
            dest_address="5Dest",
            timestamp=datetime.now(UTC),
        )
        with session.no_autoflush, pytest.raises(IntegrityError):
            session.add(other)
            await grant_upload_credit(
                session,
                agent_id=agent_id,
                reason=_REASON,
                granted_by="operator",
                operator_proof="missing",
                now=datetime.now(UTC),
            )
