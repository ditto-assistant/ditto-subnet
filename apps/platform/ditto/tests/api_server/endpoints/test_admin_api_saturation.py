"""``GET /api/v1/admin/api-saturation`` and the pool-timeout record (SN-531)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import httpx
from fastapi import FastAPI
from prometheus_client import REGISTRY
from sqlalchemy.exc import OperationalError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError

from ditto.api_server import create_api_server
from ditto.api_server.pool_saturation import PoolTimeoutRecord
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


class TestPoolTimeoutRecord:
    def test_records_pool_timeouts_directly_or_wrapped(self) -> None:
        moments = iter(
            datetime(2026, 12, 10, 23, 30, tzinfo=UTC) + timedelta(seconds=s)
            for s in range(10)
        )
        record = PoolTimeoutRecord(clock=lambda: next(moments))
        before = (
            REGISTRY.get_sample_value("ditto_db_pool_checkout_timeouts_total") or 0.0
        )

        assert record.observe(PoolTimeoutError("QueuePool limit of size 5 overflow 25"))
        try:
            try:
                raise PoolTimeoutError("QueuePool limit reached")
            except PoolTimeoutError as inner:
                raise RuntimeError("handler failed") from inner
        except RuntimeError as wrapped:
            assert record.observe(wrapped)
        assert not record.observe(
            OperationalError("SELECT 1", {}, Exception("connection refused"))
        )

        snapshot = record.snapshot()
        assert snapshot.total == 2
        assert snapshot.first_at == datetime(2026, 12, 10, 23, 30, 1, tzinfo=UTC)
        assert snapshot.last_at == datetime(2026, 12, 10, 23, 30, 2, tzinfo=UTC)
        after = REGISTRY.get_sample_value("ditto_db_pool_checkout_timeouts_total")
        assert after == before + 2
