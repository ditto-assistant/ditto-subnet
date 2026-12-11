"""``GET /api/v1/admin/api-saturation`` and the pool-timeout record (SN-531)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock

import httpx
import pytest
from fastapi import FastAPI
from prometheus_client import REGISTRY
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.util import greenlet_spawn

from ditto.api_server import create_api_server
from ditto.db.factory import create_db_engine
from ditto.db.pool_saturation import POOL_TIMEOUTS, ObservedQueuePool, PoolTimeoutRecord
from ditto.tests.api_server.conftest import make_api_server_config

TOKEN = "admin-test-token"


class _Pool:
    def checkedout(self) -> int:
        return 30

    def checkedin(self) -> int:
        return 0

    def timeout(self) -> float:
        return 30.0


def _app(**overrides) -> FastAPI:
    return create_api_server(make_api_server_config(admin_api_token=TOKEN, **overrides))


async def _get(app: FastAPI) -> httpx.Response:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://t") as client:
        return await client.get(
            "/api/v1/admin/api-saturation",
            headers={"Authorization": f"Bearer {TOKEN}"},
        )


class TestApiSaturationRead:
    async def test_reports_an_exhausted_pool_and_the_public_gate(self) -> None:
        app = _app()
        # The read must not need a session; a stand-in engine proves it only
        # reads pool counters.
        app.state.engine = SimpleNamespace(pool=_Pool())
        response = await _get(app)
        assert response.status_code == 200
        body = response.json()
        assert body["db_pool"]["max_connections"] == 10
        assert body["db_pool"]["checked_out"] == 30
        assert body["db_pool"]["idle"] == 0
        assert body["db_pool"]["checkout_timeout_seconds"] == 30.0
        gate = body["public_read_admission"]
        assert gate["enabled"] is True
        assert gate["limit"] == 5
        assert gate["queue_timeout_seconds"] == 2.0
        assert gate["in_flight"] == 0

    async def test_without_an_engine_or_gate(self) -> None:
        app = _app(public_read_max_in_flight=0)
        response = await _get(app)
        assert response.status_code == 200
        body = response.json()
        assert body["db_pool"] is None
        assert body["public_read_admission"]["enabled"] is False

    async def test_requires_the_admin_token(self) -> None:
        app = _app()
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://t") as c:
            response = await c.get("/api/v1/admin/api-saturation")
        assert response.status_code == 401


class TestObservedQueuePool:
    """Checkout timeouts are recorded at the pool, so a handler or background
    loop that catches ``SQLAlchemyError`` and degrades still counts."""

    async def test_a_checkout_timeout_is_recorded_once_even_when_caught(
        self,
    ) -> None:
        before_total = POOL_TIMEOUTS.snapshot().total
        before_metric = (
            REGISTRY.get_sample_value("ditto_db_pool_checkout_timeouts_total") or 0.0
        )
        pool = ObservedQueuePool(
            creator=MagicMock, pool_size=1, max_overflow=0, timeout=0.01
        )
        held = await greenlet_spawn(pool.connect)
        try:
            # A route that swallows SQLAlchemyError, like a degraded public read.
            with pytest.raises(SQLAlchemyError):
                await greenlet_spawn(pool.connect)
        finally:
            await greenlet_spawn(held.close)
        assert POOL_TIMEOUTS.snapshot().total == before_total + 1
        assert POOL_TIMEOUTS.snapshot().last_at is not None
        assert REGISTRY.get_sample_value(
            "ditto_db_pool_checkout_timeouts_total"
        ) == pytest.approx(before_metric + 1)

        # A free slot is an ordinary checkout and records nothing.
        again = await greenlet_spawn(pool.connect)
        await greenlet_spawn(again.close)
        assert POOL_TIMEOUTS.snapshot().total == before_total + 1

    def test_the_engine_uses_the_observed_pool(self) -> None:
        engine = create_db_engine(make_api_server_config().postgres)
        assert isinstance(engine.pool, ObservedQueuePool)


class TestPoolTimeoutRecord:
    def test_record_keeps_first_and_last(self) -> None:
        moments = iter(
            datetime(2026, 12, 10, 23, 30, tzinfo=UTC) + timedelta(seconds=s)
            for s in range(10)
        )
        record = PoolTimeoutRecord(clock=lambda: next(moments))
        record.record()
        record.record()
        snapshot = record.snapshot()
        assert snapshot.total == 2
        assert snapshot.first_at == datetime(2026, 12, 10, 23, 30, 1, tzinfo=UTC)
        assert snapshot.last_at == datetime(2026, 12, 10, 23, 30, 2, tzinfo=UTC)
