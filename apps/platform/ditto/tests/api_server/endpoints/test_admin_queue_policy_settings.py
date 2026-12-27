"""Contract tests for the operator-controlled validator-queue policy board."""

from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import UTC, datetime
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
)

from ditto.api_server.dependencies import get_session
from ditto.db.models import BenchmarkRollout

pytestmark = pytest.mark.asyncio

_ADMIN_TOKEN = "test-admin-token-at-least-32-characters"
_HEADERS = {"Authorization": f"Bearer {_ADMIN_TOKEN}"}
_URL = "/api/v1/admin/queue-policy-settings"
_CONFIRMATION = "APPLY QUEUE POLICY SETTINGS"


@pytest.fixture
def settings_maker(
    session_maker: async_sessionmaker[AsyncSession],
) -> async_sessionmaker[AsyncSession]:
    """Local alias for the root Postgres ``session_maker``."""
    return session_maker


def _install(app: FastAPI, maker: async_sessionmaker[AsyncSession]) -> None:
    app.state.config = replace(app.state.config, admin_api_token=_ADMIN_TOKEN)
    app.state.session_maker = maker

    async def _session() -> AsyncIterator[AsyncSession]:
        async with maker() as session:
            yield session

    app.dependency_overrides[get_session] = _session


def _settings(**overrides: object) -> dict[str, object]:
    """A COMPLETE policy body.

    The board stores the whole policy, so the endpoint requires every field to be
    present; sending a partial body is its own (tested) 422. Helpers therefore
    always start from the full shipped default.
    """
    settings: dict[str, object] = {
        "rescore_cohort_size": 25,
        "priority_cohort_size": 5,
        "lane_cycle_size": 4,
        "fresh_submission_slots": [0, 1, 3],
        "owner_concurrent_submission_limit": 2,
        "similarity_budget": {
            "enabled": True,
            "concurrent_submission_limit": 1,
            "jaccard_threshold": 0.9,
            "containment_threshold": 0.95,
        },
        "prev_gen_carryover": {
            "enabled": False,
            "max_agents": 10,
            "min_score_count": 2,
            "include_exhausted": False,
            "dedupe_scope": "coldkey",
            "require_cohort_complete": True,
            "require_desired_era_drained": True,
        },
        "lineage_reference_mode": "same_owner_version",
    }
    settings.update(overrides)
    return settings


def _payload(
    *,
    expected_revision: int = 0,
    confirmation: str = _CONFIRMATION,
    settings: dict[str, object] | None = None,
    **setting_overrides: object,
) -> dict[str, object]:
    return {
        "scope": "*",
        "expected_revision": expected_revision,
        "settings": settings
        if settings is not None
        else _settings(**setting_overrides),
        "reason": "the subnet is scaling; widen the rescore cohort to 25",
        "actor": "backroom:test",
        "confirmation": confirmation,
    }


class TestConfirmationAndConcurrency:
    async def test_wrong_confirmation_is_refused(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        settings_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        _install(app, settings_maker)
        response = await client.post(
            _URL, headers=_HEADERS, json=_payload(confirmation="APPLY")
        )
        assert response.status_code == 409
        assert _CONFIRMATION in response.json()["message"]
        assert (await client.get(_URL, headers=_HEADERS)).json()["current"] == []


class TestWholePolicyWrites:
    """A revision stores the whole policy, so a partial body must not silently
    reset the fields it omits."""

    async def test_partial_settings_are_refused_and_name_the_missing_fields(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        settings_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        _install(app, settings_maker)
        response = await client.post(
            _URL,
            headers=_HEADERS,
            json=_payload(settings={"rescore_cohort_size": 25}),
        )
        assert response.status_code == 422
        assert (await client.get(_URL, headers=_HEADERS)).json()["current"] == []


class TestLaneModulusIsLockedDuringARollout:
    """Changing the lane cycle mid-rollout reassigns every validator's position
    in it, because the counter is measured from rollout start."""

    @staticmethod
    async def _open_rollout(maker: async_sessionmaker[AsyncSession]) -> None:
        async with maker() as session, session.begin():
            session.add(
                BenchmarkRollout(
                    rollout_id=uuid4(),
                    from_version=6,
                    desired_version=7,
                    status="collecting",
                    cohort_size=10,
                    rescore_cohort_target=10,
                    priority_cohort_target=5,
                    created_at=datetime.now(UTC),
                )
            )

    async def test_changing_only_the_slot_set_is_refused_while_open(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        settings_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        _install(app, settings_maker)
        await self._open_rollout(settings_maker)
        response = await client.post(
            _URL, headers=_HEADERS, json=_payload(fresh_submission_slots=[0, 1, 2])
        )
        assert response.status_code == 409
        assert "fresh_submission_slots" in response.json()["message"]


# The block every revision written before the 2026-11-07 review retirement
# carries, exactly as live revision 16 stores it -- with the double-check set
# to enforce, which this endpoint used to refuse without a reviewer posture.
_RETIRED_DEFERRED_SOURCE_REVIEW = {
    "mode": "off",
    "integrity_double_check_mode": "enforce",
    "min_cohort_size": 8,
    "composite_mad_multiplier": 6.0,
    "axis_mad_multiplier": 6.0,
    "min_composite_delta": 0.10,
    "min_axis_delta": 0.15,
}


class TestRetiredDeferredSourceReviewBlock:
    """``deferred_source_review`` gated only source review, which is retired.

    A write must not need it, a write that still carries it must not be gated
    on it, and a stored revision that holds it must keep reading.
    """

    async def test_a_write_without_the_block_is_accepted(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        settings_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        _install(app, settings_maker)
        body = _payload()
        assert "deferred_source_review" not in body["settings"]  # type: ignore[operator]
        response = await client.post(_URL, headers=_HEADERS, json=body)
        assert response.status_code == 200, response.text
        board = (await client.get(_URL, headers=_HEADERS)).json()
        assert board["effective"]["revision"] == 1
        assert "deferred_source_review" not in board["effective"]["settings"]
        assert "deferred_source_review" not in board["default"]
