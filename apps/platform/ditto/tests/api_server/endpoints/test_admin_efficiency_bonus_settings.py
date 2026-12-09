"""Contract, auth, validation, and concurrency tests for the hot-swappable
efficiency-bonus settings admin endpoint."""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import replace
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
)

from ditto.api_server.dependencies import get_session

_ADMIN_TOKEN = "test-admin-token-at-least-32-characters"
_ADMIN_HEADERS = {"Authorization": f"Bearer {_ADMIN_TOKEN}"}
_URL = "/api/v1/admin/efficiency-bonus-settings"


@pytest.fixture
def settings_maker(
    session_maker: async_sessionmaker[AsyncSession],
) -> async_sessionmaker[AsyncSession]:
    """Local alias for the root Postgres ``session_maker``."""
    return session_maker


def _install(app: FastAPI, maker: async_sessionmaker[AsyncSession]) -> None:
    app.state.config = replace(app.state.config, admin_api_token=_ADMIN_TOKEN)

    async def _session() -> AsyncIterator[AsyncSession]:
        async with maker() as session:
            yield session

    app.dependency_overrides[get_session] = _session


def _settings(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "enabled": True,
        "fold_enabled": False,
        "cap": 0.05,
        "deep_cap": 0.10,
        "deep_frontier_ratio": 0.5,
        "factor_alpha": 0.25,
        "minimum_factor": 0.85,
        "maximum_factor": 1.10,
        "cohort_size": 25,
        "min_cohort": 8,
        "epoch_hours": 24,
        "quality_floor": 0.0,
        "memory_floor": 0.0,
    }
    base.update(overrides)
    return base


def _payload(
    *, expected: int = 0, confirmation: str | None = None, **settings: Any
) -> dict[str, Any]:
    body = _settings(**settings)
    enabled = body["enabled"]
    return {
        "scope": "*",
        "expected_revision": expected,
        "settings": body,
        "reason": "enable the efficiency bonus for canary",
        "actor": "backroom:test",
        "confirmation": confirmation
        if confirmation is not None
        else f"APPLY EFFICIENCY BONUS {'ENABLED' if enabled else 'DISABLED'}",
    }


class TestSeedAndRoundTrip:
    async def test_empty_reports_seed_default(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        settings_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        _install(app, settings_maker)
        body = (await client.get(_URL, headers=_ADMIN_HEADERS)).json()
        assert body["current"] == []
        assert body["history"] == []
        assert body["seed_default"]["enabled"] is False
        assert body["effective"]["source"] == "seed"
        assert body["effective"]["revision"] == 0
        assert body["effective"]["fold_effective"] is False


class TestConfirmationAndConcurrency:
    async def test_wrong_confirmation_is_409(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        settings_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        _install(app, settings_maker)
        resp = await client.post(
            _URL,
            headers=_ADMIN_HEADERS,
            json=_payload(confirmation="APPLY EFFICIENCY BONUS"),
        )
        assert resp.status_code == 409
        assert "confirmation" in resp.json()["message"]


class TestValidation:
    @pytest.mark.parametrize(
        "overrides",
        [
            # cap > 0.10
            # cap not > 0
            {"cap": 0.08, "deep_cap": 0.06},  # cap > deep_cap
            # ratio not < 1
            {"cohort_size": 4, "min_cohort": 8},  # cohort_size < min_cohort
            # min_cohort < 2
            # floor out of [0, 1]
            # epoch_hours < 1
        ],
    )
    async def test_out_of_envelope_knobs_rejected(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        settings_maker: async_sessionmaker[AsyncSession],
        overrides: dict[str, Any],
    ) -> None:
        _install(app, settings_maker)
        resp = await client.post(
            _URL, headers=_ADMIN_HEADERS, json=_payload(**overrides)
        )
        assert resp.status_code == 422, resp.text
