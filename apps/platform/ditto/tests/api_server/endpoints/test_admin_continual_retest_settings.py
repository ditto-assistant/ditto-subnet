"""Contract tests for hot-swappable continual-retest settings."""

from collections.abc import AsyncIterator
from dataclasses import replace

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
)

from ditto.api_server.continual_retest_settings import aggregate_is_active
from ditto.api_server.dependencies import get_session

pytestmark = pytest.mark.asyncio

_ADMIN_TOKEN = "test-admin-token-at-least-32-characters"
_HEADERS = {"Authorization": f"Bearer {_ADMIN_TOKEN}"}
_URL = "/api/v1/admin/continual-retest-settings"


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
    app.state.continual_retest_settings.invalidate()


def _payload(
    *,
    expected_revision: int = 0,
    aggregate_mode: str = "fleet_ready",
    idle_retests_enabled: bool = False,
    rollout_standdown: str = "capable_validators",
    retest_cohort_size: int = 5,
    **band: object,
) -> dict[str, object]:
    settings: dict[str, object] = {
        "aggregate_mode": aggregate_mode,
        "idle_retests_enabled": idle_retests_enabled,
        "rollout_standdown": rollout_standdown,
        "retest_cohort_size": retest_cohort_size,
    }
    settings.update(band)
    return {
        "expected_revision": expected_revision,
        "scope": "*",
        "settings": settings,
        "reason": "operator-approved continual retest policy change",
        "actor": "operator@example.com",
        "confirmation": "APPLY CONTINUAL RETEST SETTINGS",
    }


async def test_rejects_stale_revision_and_wrong_confirmation(
    app: FastAPI,
    client: httpx.AsyncClient,
    settings_maker: async_sessionmaker[AsyncSession],
) -> None:
    _install(app, settings_maker)
    first = await client.post(_URL, headers=_HEADERS, json=_payload())
    assert first.status_code == 200

    stale = await client.post(_URL, headers=_HEADERS, json=_payload())
    assert stale.status_code == 409

    wrong = _payload(expected_revision=1)
    wrong["confirmation"] = "ENABLE RETESTS"
    confirmation = await client.post(_URL, headers=_HEADERS, json=wrong)
    assert confirmation.status_code == 409


async def test_aggregate_modes_are_explicit() -> None:
    from ditto.api_models.continual_retest_settings import ContinualRetestSettings

    assert aggregate_is_active(
        ContinualRetestSettings(aggregate_mode="fleet_ready"),
        fleet_protocol_ready=True,
    )
    assert not aggregate_is_active(
        ContinualRetestSettings(aggregate_mode="fleet_ready"),
        fleet_protocol_ready=False,
    )
    assert aggregate_is_active(
        ContinualRetestSettings(aggregate_mode="enabled"),
        fleet_protocol_ready=False,
    )
    assert not aggregate_is_active(
        ContinualRetestSettings(aggregate_mode="disabled"),
        fleet_protocol_ready=True,
    )


async def test_open_rollout_surfaces_the_standdown_state(
    app: FastAPI,
    client: httpx.AsyncClient,
    settings_maker: async_sessionmaker[AsyncSession],
) -> None:
    """An operator must be able to see why retests went quiet."""
    from datetime import UTC, datetime, timedelta
    from uuid import uuid4

    from ditto.db.models import BenchmarkRollout

    _install(app, settings_maker)
    async with settings_maker() as session, session.begin():
        session.add(
            BenchmarkRollout(
                rollout_id=uuid4(),
                from_version=11,
                desired_version=12,
                status="collecting",
                cohort_size=5,
                created_at=datetime.now(UTC) - timedelta(hours=1),
            )
        )

    collecting = await client.get(_URL, headers=_HEADERS)
    assert collecting.status_code == 200, collecting.text
    effective = collecting.json()["effective"]
    assert effective["open_rollout_desired_version"] == 12
    assert effective["rollout_standdown_active"] is True

    override = _payload(rollout_standdown="off")
    applied = await client.post(_URL, headers=_HEADERS, json=override)
    assert applied.status_code == 200, applied.text
    assert applied.json()["settings"]["rollout_standdown"] == "off"

    forced = await client.get(_URL, headers=_HEADERS)
    assert forced.json()["effective"]["open_rollout_desired_version"] == 12
    assert forced.json()["effective"]["rollout_standdown_active"] is False


async def test_the_tie_band_is_operator_controlled_and_bounded(
    app: FastAPI,
    client: httpx.AsyncClient,
    settings_maker: async_sessionmaker[AsyncSession],
) -> None:
    """The band is one audited revision away, with both rails enforced."""
    _install(app, settings_maker)

    applied = await client.post(
        _URL,
        headers=_HEADERS,
        json=_payload(
            retest_cohort_size=10,
            retest_eligibility_mode="statistical",
            retest_eligibility_z=1.64,
            retest_cohort_max_size=25,
        ),
    )
    assert applied.status_code == 200, applied.text
    assert applied.json()["settings"]["retest_eligibility_mode"] == "statistical"
    assert applied.json()["settings"]["retest_eligibility_z"] == 1.64

    # z is bounded: past three the band stops meaning "tied".
    over_z = await client.post(
        _URL,
        headers=_HEADERS,
        json=_payload(expected_revision=1, retest_eligibility_z=3.5),
    )
    assert over_z.status_code == 422, over_z.text

    # The ceiling is bounded by the same cap as the cohort itself.
    over_ceiling = await client.post(
        _URL,
        headers=_HEADERS,
        json=_payload(expected_revision=1, retest_cohort_max_size=26),
    )
    assert over_ceiling.status_code == 422, over_ceiling.text

    # A ceiling below the requested cohort would cut into the fixed rank.
    incoherent = await client.post(
        _URL,
        headers=_HEADERS,
        json=_payload(
            expected_revision=1,
            retest_cohort_size=20,
            retest_cohort_max_size=10,
        ),
    )
    assert incoherent.status_code == 422, incoherent.text


async def test_season_duels_are_one_bounded_revision_away(
    app: FastAPI,
    client: httpx.AsyncClient,
    settings_maker: async_sessionmaker[AsyncSession],
) -> None:
    """``retest_mode = season_duel`` (docs/title-duels.md) with both rails."""
    _install(app, settings_maker)

    applied = await client.post(
        _URL,
        headers=_HEADERS,
        json=_payload(retest_mode="season_duel", season_duel_seeds=3),
    )
    assert applied.status_code == 200, applied.text
    assert applied.json()["settings"]["retest_mode"] == "season_duel"
    assert applied.json()["settings"]["season_duel_seeds"] == 3

    for seeds in (1, 6):
        out_of_range = await client.post(
            _URL,
            headers=_HEADERS,
            json=_payload(expected_revision=1, season_duel_seeds=seeds),
        )
        assert out_of_range.status_code == 422, out_of_range.text

    # A season holding fewer seeds than the crown gate could never dethrone.
    starved = await client.post(
        _URL,
        headers=_HEADERS,
        json=_payload(
            expected_revision=1,
            retest_mode="season_duel",
            season_duel_seeds=2,
            min_dethrone_confirmations=3,
        ),
    )
    assert starved.status_code == 422, starved.text


async def test_rollout_standdown_modes_are_explicit() -> None:
    from ditto.api_models.continual_retest_settings import ContinualRetestSettings
    from ditto.api_server.continual_retest_settings import rollout_standdown_reason

    default = ContinualRetestSettings()
    assert default.rollout_standdown == "capable_validators"
    # No open rollout is the only state in which the lane is unconditionally on.
    assert (
        rollout_standdown_reason(
            default,
            open_rollout_desired_version=None,
            validator_supports_desired_version=True,
        )
        is None
    )
    reason = rollout_standdown_reason(
        default,
        open_rollout_desired_version=7,
        validator_supports_desired_version=True,
    )
    assert reason is not None
    assert "resume automatically" in reason
    # Capacity the rollout cannot consume keeps confirming the active era.
    assert (
        rollout_standdown_reason(
            default,
            open_rollout_desired_version=7,
            validator_supports_desired_version=False,
        )
        is None
    )
    assert (
        rollout_standdown_reason(
            ContinualRetestSettings(rollout_standdown="all"),
            open_rollout_desired_version=7,
            validator_supports_desired_version=False,
        )
        is not None
    )
    assert (
        rollout_standdown_reason(
            ContinualRetestSettings(rollout_standdown="off"),
            open_rollout_desired_version=7,
            validator_supports_desired_version=True,
        )
        is None
    )
    # A leftover collecting row after the desired era already owns the board
    # is previous-cohort catchup, not a reason to pause current-generation
    # retests. The operator setting stays capable_validators.
    assert (
        rollout_standdown_reason(
            default,
            open_rollout_desired_version=7,
            validator_supports_desired_version=True,
            desired_authority_earned=True,
        )
        is None
    )


async def test_idle_duel_seeds_need_season_seeded_rotations() -> None:
    from typing import Any

    from pydantic import ValidationError

    from ditto.api_models.continual_retest_settings import (
        AdminContinualRetestSettingsRequest,
        ContinualRetestSettings,
    )

    seeded: dict[str, Any] = {
        "retest_mode": "season_duel",
        "season_duel_rotation_seeds": True,
        "idle_rotation_duel_seeds": "on",
    }
    AdminContinualRetestSettingsRequest.model_validate(_payload(**seeded))
    for missing in (
        {"season_duel_rotation_seeds": False},
        {"retest_mode": "continual"},
    ):
        body = _payload(**{**seeded, **missing})
        with pytest.raises(ValidationError, match="idle_rotation_duel_seeds needs"):
            AdminContinualRetestSettingsRequest.model_validate(body)
        # A stored revision still parses, so it cannot reset the live policy.
        ContinualRetestSettings.model_validate(body["settings"])
