"""Tests for the public SN118 submission-fee totals."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ditto.api_models.agent_status import AgentStatus
from ditto.api_server.dependencies import get_session
from ditto.db.models import (
    Agent,
    EvaluationPayment,
    GeneratorSubmission,
    GeneratorSubmissionPayment,
)

pytestmark = pytest.mark.asyncio


@pytest.fixture(autouse=True)
def _use_test_database(
    app: FastAPI, session_maker: async_sessionmaker[AsyncSession]
) -> None:
    async def _session() -> AsyncIterator[AsyncSession]:
        async with session_maker() as session:
            yield session

    app.dependency_overrides[get_session] = _session


async def _agent_fee(
    session: AsyncSession, *, paid_at: datetime, rao: int, rate: Decimal | None
) -> None:
    agent = Agent(
        agent_id=uuid4(),
        miner_hotkey=f"hk-{uuid4().hex}",
        name=uuid4().hex,
        version=1,
        sha256=uuid4().hex * 2,
        status=AgentStatus.SCORED,
        created_at=paid_at,
    )
    session.add(agent)
    await session.flush()
    session.add(
        EvaluationPayment(
            block_hash="0x" + uuid4().hex * 2,
            extrinsic_index=1,
            agent_id=agent.agent_id,
            miner_hotkey=agent.miner_hotkey,
            miner_coldkey="secret-coldkey",
            amount_rao=rao,
            tao_usd_rate=rate,
            dest_address="5SecretTreasury",
            timestamp=paid_at,
        )
    )


async def _generator_fee(session: AsyncSession, *, paid_at: datetime, rao: int) -> None:
    submission_id = uuid4()
    session.add(
        GeneratorSubmission(
            submission_id=submission_id,
            miner_hotkey="hk-gen",
            owner_key="coldkey:ck-gen",
            source_sha256="ab" * 32,
            tree_sha256="cd" * 32,
            source_bytes=b"x",
            size_bytes=1,
            module="example.com/gen",
            go_version="1.23",
            file_count=1,
            status="active",
            next_run_at=paid_at,
            submitted_at=paid_at,
            updated_at=paid_at,
        )
    )
    await session.flush()
    session.add(
        GeneratorSubmissionPayment(
            block_hash="0x" + uuid4().hex * 2,
            extrinsic_index=1,
            submission_id=submission_id,
            miner_hotkey="hk-gen",
            miner_coldkey="ck-gen",
            amount_rao=rao,
            tao_usd_rate=Decimal("200"),
            dest_address="5SecretTreasury",
            timestamp=paid_at,
        )
    )


async def test_totals_cover_every_paid_lane_and_name_nobody(
    client: httpx.AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    now = datetime.now(UTC)
    async with session_maker() as session, session.begin():
        await _agent_fee(
            session,
            paid_at=now - timedelta(days=60),
            rao=1_000_000_000,
            rate=Decimal("300"),
        )
        await _agent_fee(
            session,
            paid_at=now - timedelta(days=10),
            rao=2_000_000_000,
            rate=Decimal("150.5"),
        )
        await _agent_fee(
            session, paid_at=now - timedelta(days=1), rao=500_000_000, rate=None
        )
        await _generator_fee(session, paid_at=now - timedelta(days=2), rao=250_000_000)

    response = await client.get("/api/v1/public/submission-fees")

    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "public, max-age=300"
    body = response.json()
    assert body["all_time"] == {
        "amount_rao": 3_750_000_000,
        "paid_uploads": 4,
        # 1 x 300 + 2 x 150.5 + 0.25 x 200. The fee without a price is left out.
        "value_at_payment_usd_micros": 651_000_000,
        "unpriced_uploads": 1,
    }
    assert body["last_30_days"] == {
        "amount_rao": 2_750_000_000,
        "paid_uploads": 3,
        "value_at_payment_usd_micros": 351_000_000,
        "unpriced_uploads": 1,
    }
    assert "secret" not in response.text.lower()
