"""Unit tests for :mod:`ditto.api_server.endpoints.health`."""

from __future__ import annotations

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.exc import OperationalError

from ditto.api_server import revision
from ditto.chain.errors import ChainConnectionError
from ditto.tests.api_server.conftest import (
    override_get_chain_client,
    override_get_session,
)


@pytest.fixture(autouse=True)
def _clear_revision_cache():
    """``checked_out_commit`` memoises; keep probes independent across tests."""
    revision.reset_cache()
    yield
    revision.reset_cache()


class TestHealthBothDown:
    """Both deps unreachable - HTTP 503 with both fields ``down``."""

    async def test_returns_503(self, app: FastAPI, client: httpx.AsyncClient):
        override_get_session(
            app, raises=OperationalError("SELECT 1", {}, Exception("x"))
        )
        override_get_chain_client(app, raises=ChainConnectionError("y"))

        response = await client.get("/health")

        assert response.status_code == 503
        body = response.json()
        assert body["status"] == "down"
        assert body["db"] == "down"
        assert body["chain"] == "down"
