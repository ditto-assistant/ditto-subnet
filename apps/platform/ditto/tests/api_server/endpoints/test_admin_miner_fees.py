"""Miner fee address history and the CSV export."""

from __future__ import annotations

import csv
import io
from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ditto.api_models.agent_status import AgentStatus
from ditto.api_server.dependencies import get_session
from ditto.db.models import (
    Agent,
    EvaluationPayment,
    ReadmissionPayment,
    SubmissionDepositAddressRevision,
)

pytestmark = pytest.mark.asyncio

_TOKEN = "test-admin-token-at-least-32-characters"
_HEADERS = {"Authorization": f"Bearer {_TOKEN}"}
_OLD = "5" + "B" * 47
_CURRENT = "5" + "A" * 47
_UNUSED = "5" + "C" * 47
_NOW = datetime(2026, 12, 20, 12, tzinfo=UTC)


async def _agent(session: AsyncSession) -> UUID:
    agent_id = uuid4()
    session.add(
        Agent(
            agent_id=agent_id,
            miner_hotkey="5Hotkey",
            name="miner",
            sha256=agent_id.hex * 2,
            status=AgentStatus.SCORED,
        )
    )
    await session.flush()
    return agent_id


async def test_address_history_and_csv_count_each_proof_once(
    app: FastAPI,
    client: httpx.AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    app.state.config = replace(
        app.state.config, admin_api_token=_TOKEN, upload_payment_address=_OLD
    )

    async def _session() -> AsyncIterator[AsyncSession]:
        async with session_maker() as session:
            yield session

    app.dependency_overrides[get_session] = _session

    async with session_maker() as session, session.begin():
        for revision, address in enumerate((_UNUSED, _CURRENT)):
            session.add(
                SubmissionDepositAddressRevision(
                    parent_revision=revision,
                    payment_address=address,
                    reason="Rotate collection address",
                    actor="operator",
                )
            )
            await session.flush()
        agents = [await _agent(session) for _ in range(4)]

        def proof(salt: int, *, days: int, dest: str, amount: int) -> dict[str, object]:
            return {
                "block_hash": f"0x{salt:064x}",
                "extrinsic_index": 1,
                "miner_hotkey": "5Hotkey",
                "miner_coldkey": "5Coldkey",
                "amount_rao": amount,
                "dest_address": dest,
                "timestamp": _NOW - timedelta(days=days),
            }

        legacy = proof(1, days=90, dest=_OLD, amount=21_000_000_001)
        legacy["miner_coldkey"] = '=SUM(1,2)\n"quoted"'
        session.add(EvaluationPayment(agent_id=agents[0], **legacy))
        session.add(
            EvaluationPayment(
                agent_id=agents[1],
                tao_usd_rate=Decimal("250.12345678"),
                **proof(2, days=3, dest=_CURRENT, amount=1),
            )
        )
        readmission = {"bench_version": 20, "funding": "fresh"}
        session.add(
            ReadmissionPayment(
                agent_id=agents[2],
                outcome="admitted",
                tao_usd_rate=Decimal("400"),
                **readmission,
                **proof(3, days=2, dest=_CURRENT, amount=75_000_000),
            )
        )
        # Refused after payment: one transfer, recorded in both tables.
        refused = proof(4, days=1, dest=_CURRENT, amount=75_000_000)
        session.add(
            ReadmissionPayment(
                agent_id=agents[3],
                outcome="credited",
                refusal_reason="already admitted",
                **readmission,
                **refused,
            )
        )
        session.add(
            EvaluationPayment(
                credit_for_agent_id=agents[3], credit_origin="readmission", **refused
            )
        )

    body = (await client.get("/api/v1/admin/miner-fees", headers=_HEADERS)).json()
    history = body["address_history"]
    assert [row["payment_address"] for row in history] == [_CURRENT, _OLD, _UNUSED]
    current, old, unused = history
    assert (current["is_current"], old["is_current"]) == (True, False)
    assert (current["paid_submissions"], current["gross_amount_rao"]) == (2, 75_000_001)
    assert (current["readmissions"], current["readmission_amount_rao"]) == (
        1,
        75_000_000,
    )
    assert old["gross_amount_rao"] == 21_000_000_001
    assert unused["paid_submissions"] == 0 and unused["first_payment_at"] is None
    assert sum(row["gross_amount_rao"] for row in history) == body["gross_amount_rao"]

    url = "/api/v1/admin/miner-fees/export.csv"
    assert (await client.get(url)).status_code == 401
    response = await client.get(url, headers=_HEADERS)
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert "attachment" in response.headers["content-disposition"]
    rows = list(csv.DictReader(io.StringIO(response.text)))
    assert [row["lane"] for row in rows] == [
        "upload",
        "upload",
        "readmission",
        "upload",
    ]
    assert len({row["block_hash"] for row in rows}) == 4
    assert sum(int(row["amount_rao"]) for row in rows) == sum(
        row["gross_amount_rao"] + row["readmission_amount_rao"] for row in history
    )
    assert rows[0]["amount_tao"] == "21.000000001"
    assert rows[0]["historical_value_usd"] == ""
    assert rows[0]["miner_coldkey"] == "'" + '=SUM(1,2)\n"quoted"'
    assert rows[0]["timestamp_utc"].endswith("+00:00")
    assert Decimal(rows[1]["historical_value_usd"]) == Decimal("2.5012345678E-7")
    assert Decimal(rows[2]["historical_value_usd"]) == 30
    assert rows[3]["credit_for_agent_id"] and not rows[3]["agent_id"]
