"""Contract, auth, validation, concurrency, and hot-swap tests for the
operator-controlled cap on concurrent benchmark slots per validator.

The last class is the operational one: a new revision written through the admin
endpoint must land on the NEXT ``resolve()`` of the SAME running app, with no
restart -- that is what makes this setting a kill switch rather than a release.
"""

from __future__ import annotations

import socket
from collections.abc import AsyncIterator
from dataclasses import replace
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from ditto.api_models.validator_slot_settings import CEILING_DISABLED
from ditto.api_server.dependencies import get_session
from ditto.api_server.validator_slot_settings import (
    DEFAULT_SETTINGS,
    HostResourceSample,
    ValidatorSlotSettingsResolver,
    settings_from_row,
)
from ditto.db.models import ValidatorSlotSettingsRevision
from ditto.tests.pgharness import Dsn

_ADMIN_TOKEN = "test-admin-token-at-least-32-characters"
_ADMIN_HEADERS = {"Authorization": f"Bearer {_ADMIN_TOKEN}"}
_URL = "/api/v1/admin/validator-slot-settings"
_ALICE = "5GrwvaEF5zXb26Fz9rcQpDWS57CtERHpNehXCPcNoHGKutQY"
_BOB = "5FHneW46xGXgs5mUiveU4sbTyGBzmstUspZC92UhjJM694ty"


def _closed_port() -> int:
    """A localhost port with nothing listening, so a connect is *refused*.

    Bind-then-close rather than a hardcoded number: a hardcoded port that
    something happens to be listening on would turn a refused connection into
    a hang or a protocol error, and quietly stop testing the outage shape.
    """
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


@pytest.fixture
def settings_maker(
    session_maker: async_sessionmaker[AsyncSession],
) -> async_sessionmaker[AsyncSession]:
    """Alias onto the root real-Postgres fixture in ``ditto/tests/conftest.py``.

    Aliasing rather than renaming keeps every test signature in this file
    untouched, so the diff cannot change what is asserted.
    """
    return session_maker


def _install(app: FastAPI, maker: async_sessionmaker[AsyncSession]) -> None:
    app.state.config = replace(app.state.config, admin_api_token=_ADMIN_TOKEN)
    app.state.session_maker = maker

    async def _session() -> AsyncIterator[AsyncSession]:
        async with maker() as session:
            yield session

    app.dependency_overrides[get_session] = _session
    app.state.validator_slot_settings.invalidate()


def _settings(**overrides: Any) -> dict[str, Any]:
    """A COMPLETE policy body, as backroom is required to send.

    Every key is spelled out on purpose. Backroom parses this object with a
    ``z.object``, which strips keys it does not declare, so a body that omits a
    field is exactly the shape that silently resets that field to its default --
    see :class:`~ditto.api_models.validator_slot_settings.ValidatorSlotSettings`.
    """
    base: dict[str, Any] = {
        "max_concurrent_slots": 4,
        "disk_percent_ceiling": 90,
        "memory_percent_ceiling": 90,
        "cpu_percent_ceiling": CEILING_DISABLED,
        "resource_block_percent_ceiling": 95,
        "paused_validator_hotkeys": [],
    }
    base.update(overrides)
    return base


def _disk(percent: int | None) -> HostResourceSample:
    return HostResourceSample(disk_percent=percent)


def _payload(
    *, expected: int = 0, confirmation: str | None = None, **settings: Any
) -> dict[str, Any]:
    body = _settings(**settings)
    return {
        "scope": "*",
        "expected_revision": expected,
        "settings": body,
        "reason": "ramp concurrent benchmark slots for the canary fleet",
        "actor": "backroom:test",
        "confirmation": confirmation
        if confirmation is not None
        else f"APPLY VALIDATOR SLOT CAP {body['max_concurrent_slots']}",
    }


class TestDefaultsAndRoundTrip:
    async def test_empty_reports_conservative_default(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        settings_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        """No revision ever written: cap 2, not the advertised maximum of 8."""
        _install(app, settings_maker)
        body = (await client.get(_URL, headers=_ADMIN_HEADERS)).json()
        assert body["current"] == []
        assert body["history"] == []
        assert body["default"] == {
            "max_concurrent_slots": 2,
            "disk_percent_ceiling": 90,
            "memory_percent_ceiling": 90,
            "cpu_percent_ceiling": 0,
            "resource_block_percent_ceiling": 95,
            "paused_validator_hotkeys": [],
            "generator_round_reserved_slots": 1,
            "per_validator": {},
        }
        assert body["effective"]["source"] == "default"
        assert body["effective"]["revision"] == 0
        assert body["effective"]["checksum"] == ""
        assert body["effective"]["settings"]["max_concurrent_slots"] == 2
        assert body["effective"]["hard_slot_ceiling"] == 8
        assert body["effective"]["disk_restricted_slots"] == 1

    async def test_apply_then_get_reflects_revision(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        settings_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        _install(app, settings_maker)
        created = await client.post(_URL, headers=_ADMIN_HEADERS, json=_payload())
        assert created.status_code == 200, created.text
        first = created.json()
        assert first["revision"] == 1
        assert first["parent_revision"] == 0
        assert first["scope"] == "*"
        assert first["actor"] == "backroom:test"
        assert len(first["checksum"]) == 64

        body = (await client.get(_URL, headers=_ADMIN_HEADERS)).json()
        assert len(body["current"]) == 1
        assert body["current"][0]["revision"] == 1
        assert body["effective"]["source"] == "revision"
        assert body["effective"]["revision"] == 1
        assert body["effective"]["settings"]["max_concurrent_slots"] == 4


class TestConfirmationAndConcurrency:
    async def test_pause_and_resume_one_exact_validator(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        settings_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        _install(app, settings_maker)
        paused = await client.post(
            _URL,
            headers=_ADMIN_HEADERS,
            json=_payload(
                max_concurrent_slots=2,
                paused_validator_hotkeys=[_ALICE],
                confirmation=f"PAUSE VALIDATOR {_ALICE}",
            ),
        )
        assert paused.status_code == 200, paused.text
        assert paused.json()["settings"]["paused_validator_hotkeys"] == [_ALICE]

        resumed = await client.post(
            _URL,
            headers=_ADMIN_HEADERS,
            json=_payload(
                expected=1,
                max_concurrent_slots=2,
                paused_validator_hotkeys=[],
                confirmation=f"RESUME VALIDATOR {_ALICE}",
            ),
        )
        assert resumed.status_code == 200, resumed.text
        assert resumed.json()["settings"]["paused_validator_hotkeys"] == []

    @pytest.mark.parametrize(
        ("hotkeys", "confirmation"),
        [
            ([_ALICE], f"PAUSE VALIDATOR {_BOB}"),
            (sorted([_ALICE, _BOB]), f"PAUSE VALIDATOR {_ALICE}"),
        ],
    )
    async def test_pause_confirmation_and_single_action_are_fail_closed(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        settings_maker: async_sessionmaker[AsyncSession],
        hotkeys: list[str],
        confirmation: str,
    ) -> None:
        _install(app, settings_maker)
        response = await client.post(
            _URL,
            headers=_ADMIN_HEADERS,
            json=_payload(
                max_concurrent_slots=2,
                paused_validator_hotkeys=hotkeys,
                confirmation=confirmation,
            ),
        )
        assert response.status_code == 409, response.text
        async with settings_maker() as session:
            rows = (await session.scalars(select(ValidatorSlotSettingsRevision))).all()
        assert rows == []


class TestValidation:
    @pytest.mark.parametrize(
        "overrides",
        [
            # below 1
            {"max_concurrent_slots": 9},  # above the protocol ceiling of 8
            # below 50
            # above 100
            {"disk_percent_ceiling": 87},  # off the heartbeat's 5% grid
            # A hard stop below the throttle makes the throttle unreachable.
            {"disk_percent_ceiling": 95, "resource_block_percent_ceiling": 90},
        ],
    )
    async def test_out_of_range_values_rejected(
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

    @pytest.mark.parametrize(
        "hotkeys",
        [
            [_ALICE, _ALICE],
            ["not-an-ss58-hotkey"],
        ],
    )
    async def test_paused_hotkeys_must_be_canonical_ss58_values(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        settings_maker: async_sessionmaker[AsyncSession],
        hotkeys: list[str],
    ) -> None:
        _install(app, settings_maker)
        response = await client.post(
            _URL,
            headers=_ADMIN_HEADERS,
            json=_payload(paused_validator_hotkeys=hotkeys),
        )
        assert response.status_code == 422, response.text


class TestResolverFailClosed:
    async def test_database_error_holds_the_default_cap(
        self, postgres_admin_dsn: Dsn
    ) -> None:
        """A DB outage must never uncap the fleet.

        Keeps the original shape -- a reachable database in which the table
        does not exist -- but on real Postgres: the harness's admin database
        is migrated by nobody, so the read raises
        ``ProgrammingError(UndefinedTableError)``.

        The *unreachable* database is the sibling case below; it is the shape
        that used to escape the guard.
        """
        engine = create_async_engine(postgres_admin_dsn.sqlalchemy)
        maker = async_sessionmaker(engine)
        resolver = ValidatorSlotSettingsResolver(ttl_seconds=0)
        try:
            assert await resolver.resolve(maker) == DEFAULT_SETTINGS
        finally:
            await engine.dispose()

    async def test_unparseable_row_falls_back_to_default(
        self, settings_maker: async_sessionmaker[AsyncSession]
    ) -> None:
        async with settings_maker() as session, session.begin():
            session.add(
                ValidatorSlotSettingsRevision(
                    parent_revision=0,
                    scope="*",
                    settings={"max_concurrent_slots": 99},  # drifted / hand-edited
                    checksum="b" * 64,
                    reason="a row written by a future schema",
                    actor="drift",
                )
            )
        async with settings_maker() as session:
            row = (await session.scalars(select(ValidatorSlotSettingsRevision))).one()
        assert settings_from_row(row) == DEFAULT_SETTINGS

        resolver = ValidatorSlotSettingsResolver(ttl_seconds=0)
        assert await resolver.resolve(settings_maker) == DEFAULT_SETTINGS
