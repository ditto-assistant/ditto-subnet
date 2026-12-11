"""``GET /api/v1/admin/api-saturation`` and the pool-timeout record (SN-531)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock

import httpx
import pytest
from fastapi import FastAPI
from prometheus_client import REGISTRY
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.util import greenlet_spawn

from ditto.api_server import create_api_server
from ditto.db.factory import create_db_engine
from ditto.db.pool_saturation import (
    ObservedQueuePool,
    PoolTimeoutRecord,
    observed_pool_class,
    pool_timeouts,
)
from ditto.tests.api_server.conftest import make_api_server_config

TOKEN = "admin-test-token"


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
    async def test_reports_the_real_main_pool_and_the_public_gate(self) -> None:
        app = _app()
        # A real engine (no connection is opened): the read uses only the
        # pool's public counters and its own timeout record.
        engine = create_db_engine(app.state.config.postgres)
        app.state.engine = engine
        record = pool_timeouts(engine.pool)
        assert record is not None
        record.record()
        response = await _get(app)
        assert response.status_code == 200
        body = response.json()
        assert body["db_pool"]["max_connections"] == 10
        assert body["db_pool"]["checked_out"] == 0
        assert body["db_pool"]["idle"] == 0
        assert body["db_pool"]["checkout_timeout_seconds"] == 30.0
        assert body["db_pool"]["checkout_timeouts_total"] == 1
        assert body["db_pool"]["last_checkout_timeout_at"] is not None
        gate = body["public_read_admission"]
        assert gate["enabled"] is True
        assert gate["limit"] == 5
        assert gate["queue_timeout_seconds"] == 2.0
        assert gate["in_flight"] == 0
        await engine.dispose()

    async def test_a_side_engine_timeout_is_not_main_pool_saturation(self) -> None:
        app = _app()
        main = create_db_engine(app.state.config.postgres)
        preparation = create_db_engine(
            app.state.config.postgres, pool_name="preparation"
        )
        app.state.engine = main
        side = pool_timeouts(preparation.pool)
        assert side is not None and side is not pool_timeouts(main.pool)
        side.record()
        body = (await _get(app)).json()
        assert body["db_pool"]["checkout_timeouts_total"] == 0
        await main.dispose()
        await preparation.dispose()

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
        pool_class = observed_pool_class("unit")
        record = pool_class.timeouts
        assert record is not None
        before_metric = (
            REGISTRY.get_sample_value(
                "ditto_db_pool_checkout_timeouts_total", {"pool": "unit"}
            )
            or 0.0
        )
        pool = pool_class(creator=MagicMock, pool_size=1, max_overflow=0, timeout=0.01)
        held = await greenlet_spawn(pool.connect)
        try:
            # A route that swallows SQLAlchemyError, like a degraded public read.
            with pytest.raises(SQLAlchemyError):
                await greenlet_spawn(pool.connect)
        finally:
            await greenlet_spawn(held.close)
        assert record.snapshot().total == 1
        assert record.snapshot().last_at is not None
        assert REGISTRY.get_sample_value(
            "ditto_db_pool_checkout_timeouts_total", {"pool": "unit"}
        ) == pytest.approx(before_metric + 1)

        # A free slot is an ordinary checkout and records nothing.
        again = await greenlet_spawn(pool.connect)
        await greenlet_spawn(again.close)
        assert record.snapshot().total == 1

        # recreate() keeps the same record (it builds from self.__class__).
        assert pool_timeouts(pool.recreate()) is record

    def test_the_engine_uses_the_observed_pool(self) -> None:
        engine = create_db_engine(make_api_server_config().postgres)
        assert isinstance(engine.pool, ObservedQueuePool)
        snapshot = pool_timeouts(engine.pool).snapshot()  # type: ignore[union-attr]
        assert snapshot.pool == "main"


class TestPoolTimeoutRecord:
    def test_record_keeps_first_and_last(self) -> None:
        moments = iter(
            datetime(2026, 12, 10, 23, 30, tzinfo=UTC) + timedelta(seconds=s)
            for s in range(10)
        )
        record = PoolTimeoutRecord("unit", clock=lambda: next(moments))
        record.record()
        record.record()
        snapshot = record.snapshot()
        assert snapshot.total == 2
        assert snapshot.first_at == datetime(2026, 12, 10, 23, 30, 1, tzinfo=UTC)
        assert snapshot.last_at == datetime(2026, 12, 10, 23, 30, 2, tzinfo=UTC)
