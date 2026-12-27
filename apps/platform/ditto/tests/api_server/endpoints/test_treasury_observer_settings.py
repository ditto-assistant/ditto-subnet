"""Exact historic observer reads never substitute defaults or expose audit rows."""

import hashlib
import json
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ditto.db.models import TreasurySettingsRevision
from ditto.tests.api_server.endpoints.test_admin_treasury_settings import (
    _HEADERS,
    _URL,
    _install,
)

pytestmark = pytest.mark.asyncio


def row(
    revision: int, settings: Any, checksum: str | None = None
) -> TreasurySettingsRevision:
    return TreasurySettingsRevision(
        revision=revision,
        parent_revision=revision - 1,
        settings=settings,
        checksum=checksum
        or hashlib.sha256(
            json.dumps(settings, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest(),
        reason="private operator audit reason",
        actor="private-operator@example.com",
    )


async def test_exact_read_auth_missing_and_bounds(
    app: FastAPI,
    client: httpx.AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    _install(app, session_maker)
    assert (await client.get(f"{_URL}/revisions/1")).status_code in {401, 403}
    assert (
        await client.get(f"{_URL}/revisions/1", headers=_HEADERS)
    ).status_code == 404
    for value in ["0", "-1", "2147483648", "1.1", "true"]:
        assert (
            await client.get(f"{_URL}/revisions/{value}", headers=_HEADERS)
        ).status_code == 422
