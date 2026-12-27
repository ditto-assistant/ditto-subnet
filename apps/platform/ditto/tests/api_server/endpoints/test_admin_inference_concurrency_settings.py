"""Contract tests for the hosted-embedding concurrency board."""

from collections.abc import AsyncIterator
from dataclasses import replace
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
)

from ditto.api_server.dependencies import get_session
from ditto.api_server.inference_concurrency_settings import (
    InferenceConcurrencySettingsResolver,
)

pytestmark = pytest.mark.asyncio

_ADMIN_TOKEN = "test-admin-token-at-least-32-characters"
_HEADERS = {"Authorization": f"Bearer {_ADMIN_TOKEN}"}
_URL = "/api/v1/admin/inference-concurrency-settings"
_CONFIRMATION = "APPLY INFERENCE CONCURRENCY SETTINGS"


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
    app.state.inference_concurrency_settings = InferenceConcurrencySettingsResolver()

    async def _session() -> AsyncIterator[AsyncSession]:
        async with maker() as session:
            yield session

    app.dependency_overrides[get_session] = _session


def _settings(**overrides: object) -> dict[str, object]:
    """A COMPLETE policy body; the board stores the whole object."""
    settings: dict[str, object] = {
        "chat_request_budget": 8192,
        "chat_token_budget": 25_000_000,
        "chat_per_ticket_concurrency": 16,
        "chat_per_validator_concurrency": 48,
        "chat_global_concurrency": 96,
        "embedding_per_ticket_concurrency": 12,
        "embedding_per_validator_concurrency": 48,
        "embedding_global_concurrency": 96,
        "chat_per_ticket_requests_per_minute": 1920,
        "chat_per_validator_requests_per_minute": 7680,
        "chat_global_requests_per_minute": 23040,
        "embedding_per_ticket_requests_per_minute": 10_000,
        "embedding_per_validator_requests_per_minute": 40_000,
        "embedding_global_requests_per_minute": 100_000,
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
        "reason": "widen the hosted v7 embedding lane; ollama rationale is gone",
        "actor": "backroom:test",
        "confirmation": confirmation,
    }


class TestWrite:
    async def test_apply_then_read_back(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        settings_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        _install(app, settings_maker)
        created = await client.post(
            _URL, json=_payload(embedding_per_ticket_concurrency=24), headers=_HEADERS
        )
        assert created.status_code == 200, created.text
        assert created.json()["revision"] == 1

        body = (await client.get(_URL, headers=_HEADERS)).json()
        assert body["effective"]["source"] == "revision"
        assert body["effective"]["settings"]["embedding_per_ticket_concurrency"] == 24
        assert len(body["history"]) == 1

    async def test_cost_ceiling_round_trips_with_actor_and_reason(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        settings_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        _install(app, settings_maker)
        created = await client.post(
            _URL,
            json=_payload(
                run_cost_ceiling_microusd=5_000_000,
                cost_ceiling_mode="shadow",
                case_cost_report_microusd=50_000,
            ),
            headers=_HEADERS,
        )
        assert created.status_code == 200, created.text
        revision = created.json()
        assert revision["actor"] == "backroom:test"
        assert revision["reason"].startswith("widen the hosted")
        assert revision["settings"]["run_cost_ceiling_microusd"] == 5_000_000
        assert revision["settings"]["cost_ceiling_mode"] == "shadow"
        assert revision["settings"]["case_cost_report_microusd"] == 50_000
        body = (await client.get(_URL, headers=_HEADERS)).json()
        assert body["effective"]["settings"]["cost_ceiling_mode"] == "shadow"
        assert body["default"]["cost_ceiling_mode"] == "off"
        assert body["default"]["run_cost_ceiling_microusd"] is None

    async def test_a_mode_with_no_ceiling_stored_is_still_refused(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        settings_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        """Deferring the rule to the merge never lets a ceiling-less mode in."""
        _install(app, settings_maker)
        bare = _settings(cost_ceiling_mode="enforce")
        bare.pop("run_cost_ceiling_microusd", None)
        bare.pop("case_cost_report_microusd", None)
        refused = await client.post(
            _URL, json=_payload(settings=bare), headers=_HEADERS
        )
        assert refused.status_code == 422, refused.text
        assert "needs run_cost_ceiling_microusd" in refused.text

    async def test_wrong_confirmation_is_refused(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        settings_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        _install(app, settings_maker)
        response = await client.post(
            _URL, json=_payload(confirmation="yes"), headers=_HEADERS
        )
        assert response.status_code == 409


class TestDecisionLaneRead:
    async def test_reports_switch_pin_and_ledger_usage(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        settings_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        _install(app, settings_maker)
        url = f"{_URL}/decision-lane"
        dark = (await client.get(url, headers=_HEADERS)).json()
        assert dark["state"] == "disabled"
        assert dark["settings"]["enabled"] is False
        assert dark["upstream"] == "https://openrouter.ai/api/v1/systemone"
        assert [w["requests"] for w in dark["usage"]] == [0, 0, 0]

        agent, grant = uuid4(), uuid4()
        async with settings_maker() as session, session.begin():
            await session.execute(
                text(
                    "INSERT INTO agents (agent_id, miner_hotkey, name, sha256) "
                    "VALUES (:a, 'miner', 'decision-agent', repeat('d', 64))"
                ),
                {"a": agent},
            )
            await session.execute(
                text(
                    "INSERT INTO validator_tickets (agent_id, validator_hotkey, "
                    "slot_id, status, deadline, bench_version, attempt_count) "
                    "VALUES (:a, 'validator', 'slot-0', 'issued', "
                    "now() + interval '1 hour', 9, 1)"
                ),
                {"a": agent},
            )
            await session.execute(
                text(
                    "INSERT INTO inference_grants (grant_id, agent_id, bench_version, "
                    "validator_hotkey, slot_id, ticket_deadline, status, generation, "
                    "allowed_models, request_budget, token_budget, expires_at, "
                    "decision_model, decision_input_microusd_per_mtok, "
                    "decision_request_budget, decision_token_budget) "
                    "VALUES (:g, :a, 9, 'validator', 'slot-0', "
                    "now() + interval '1 hour', 'active', 1, '[\"m\"]'::jsonb, 10, "
                    "10, now() + interval '1 hour', 'typesafe/jev-1.14', 42000, 10, "
                    "1000)"
                ),
                {"g": grant, "a": agent},
            )
            for code, tokens, cost in (
                (None, 476, 20),
                ("decision_model_mismatch", 0, 0),
            ):
                await session.execute(
                    text(
                        "INSERT INTO inference_requests (grant_id, nonce, generation, "
                        "request_kind, model, reserved_tokens, max_chargeable_tokens, "
                        "started_at, status, prompt_tokens, completion_tokens, "
                        "cost_microusd, timed_out, terminal_error_code) VALUES "
                        "(:g, :n, 1, 'decision', 'typesafe/jev-1.14', 1, 2000, now(), "
                        ":s, :t, 0, :c, false, :code)"
                    ),
                    {
                        "g": grant,
                        "n": uuid4(),
                        "s": "completed" if code is None else "failed",
                        "t": tokens,
                        "c": cost,
                        "code": code,
                    },
                )

        body = (await client.get(url, headers=_HEADERS)).json()
        hour = body["usage"][0]
        assert hour["window_seconds"] == 3600
        assert (hour["requests"], hour["completed"], hour["model_mismatches"]) == (
            2,
            1,
            1,
        )
        assert (hour["input_tokens"], hour["ledger_cost_microusd"]) == (476, 20)
        assert hour["provider_failures"] == 0
        assert body["live_grants_with_lane"] == 1
        assert body["terminal_error_codes_24h"] == [
            {"terminal_error_code": "decision_model_mismatch", "requests": 1}
        ]
