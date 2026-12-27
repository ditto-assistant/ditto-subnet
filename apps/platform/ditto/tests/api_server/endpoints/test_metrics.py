"""Unit tests for :mod:`ditto.api_server.endpoints.metrics`."""

from __future__ import annotations

import httpx


class TestMetrics:
    """Prometheus exposition shape."""

    async def test_returns_200(self, client: httpx.AsyncClient):
        response = await client.get("/metrics")
        assert response.status_code == 200
