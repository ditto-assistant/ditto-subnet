"""Contract tests for the append-only subnet-watcher event log."""

from collections.abc import AsyncIterator
from dataclasses import replace
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ditto.api_server.dependencies import get_session
from ditto.api_server.endpoints import admin_watcher_events

pytestmark = pytest.mark.asyncio

_ADMIN_TOKEN = "test-admin-token-at-least-32-characters"
_HEADERS = {
    "Authorization": f"Bearer {_ADMIN_TOKEN}",
    "X-Admin-Actor": "operator@example.com",
}
_URL = "/api/v1/admin/watcher-events"
_HOTKEY = "5FKbkmKbJHTgsELVPigLJqbmovaviDN7dHZzX7UJ6xoqG4fx"


def _install(app: FastAPI, maker: async_sessionmaker[AsyncSession]) -> None:
    app.state.config = replace(app.state.config, admin_api_token=_ADMIN_TOKEN)

    async def _session() -> AsyncIterator[AsyncSession]:
        async with maker() as session:
            yield session

    app.dependency_overrides[get_session] = _session


def _event(**overrides: object) -> dict[str, object]:
    body: dict[str, object] = {
        "event_id": str(uuid4()),
        "run_id": "watch-2026-12-10T12:00Z",
        "kind": "decision",
        "summary": "Agent stuck in screening for 3h; filing an infra issue.",
        "agent_id": str(uuid4()),
        "hotkey": _HOTKEY,
        "dedupe_key": "stuck-screening:agent",
        "details": {"stuck_minutes": 180},
        "client_name": "Ditto Code",
    }
    body.update(overrides)
    return body


async def test_records_lists_and_filters_events(
    app: FastAPI,
    client: httpx.AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    _install(app, session_maker)
    decision = _event()
    issue = _event(
        kind="issue_filed",
        summary="Filed ditto-subnet issue for the stuck screening.",
        github_repo="ditto-assistant/ditto-subnet",
        issue_number=4100,
        external_url="https://github.com/ditto-assistant/ditto-subnet/issues/4100",
    )
    job = _event(
        run_id="watch-other",
        kind="job_dispatched",
        summary="Dispatched a Ditto Code job to fix the screener retry.",
        job_id="job-123",
        hotkey=None,
        agent_id=None,
        dedupe_key=None,
    )
    for body in (decision, issue, job):
        response = await client.post(_URL, headers=_HEADERS, json=body)
        assert response.status_code == 200, response.text
        assert response.json()["created"] is True
        assert response.json()["event"]["actor"] == "operator@example.com"

    listing = await client.get(_URL, headers=_HEADERS)
    assert listing.status_code == 200, listing.text
    page = listing.json()
    assert page["total"] == 3
    assert page["self_reported"] is True
    assert [row["kind"] for row in page["events"]] == [
        "job_dispatched",
        "issue_filed",
        "decision",
    ]
    assert page["counts_by_kind"] == {
        "decision": 1,
        "issue_filed": 1,
        "job_dispatched": 1,
    }

    by_run = await client.get(
        _URL,
        headers=_HEADERS,
        params={"run_id": "watch-2026-12-10T12:00Z", "kind": "issue_filed"},
    )
    assert by_run.json()["total"] == 1
    assert by_run.json()["events"][0]["issue_number"] == 4100
    # counts ignore the kind filter so a digest still sees the whole run.
    assert by_run.json()["counts_by_kind"] == {"decision": 1, "issue_filed": 1}

    by_event = await client.get(
        _URL, headers=_HEADERS, params={"event_id": str(issue["event_id"])}
    )
    assert by_event.json()["total"] == 1
    assert by_event.json()["events"][0]["kind"] == "issue_filed"

    by_dedupe = await client.get(
        _URL, headers=_HEADERS, params={"dedupe_key": "stuck-screening:agent"}
    )
    assert by_dedupe.json()["total"] == 2

    paged = await client.get(_URL, headers=_HEADERS, params={"limit": 1, "offset": 1})
    assert paged.json()["has_more"] is True
    assert paged.json()["events"][0]["kind"] == "issue_filed"


async def test_replay_is_idempotent_and_conflicting_replay_is_refused(
    app: FastAPI,
    client: httpx.AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    _install(app, session_maker)
    body = _event(occurred_at="2026-12-10T12:00:00+00:00")
    first = await client.post(_URL, headers=_HEADERS, json=body)
    assert first.status_code == 200, first.text

    same_instant = dict(body, occurred_at="2026-12-10T12:00:00Z")
    replay = await client.post(_URL, headers=_HEADERS, json=same_instant)
    assert replay.status_code == 200, replay.text
    assert replay.json()["created"] is False
    assert replay.json()["event"]["seq"] == first.json()["event"]["seq"]

    changed = dict(body, summary="A different decision under the same id.")
    conflict = await client.post(_URL, headers=_HEADERS, json=changed)
    assert conflict.status_code == 409
    assert "different content or actor" in conflict.text

    other_actor = {**_HEADERS, "X-Admin-Actor": "other-operator@example.com"}
    actor_conflict = await client.post(_URL, headers=other_actor, json=body)
    assert actor_conflict.status_code == 409
    assert "different content or actor" in actor_conflict.text

    listing = await client.get(_URL, headers=_HEADERS)
    assert listing.json()["total"] == 1


async def test_enforces_per_actor_daily_limit_without_blocking_replays(
    app: FastAPI,
    client: httpx.AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install(app, session_maker)
    monkeypatch.setattr(admin_watcher_events, "WATCHER_EVENT_MAX_PER_ACTOR_PER_DAY", 2)

    first = _event()
    second = _event()
    for body in (first, second):
        response = await client.post(_URL, headers=_HEADERS, json=body)
        assert response.status_code == 200, response.text

    # A new event past the actor's daily limit is refused.
    over_limit = await client.post(_URL, headers=_HEADERS, json=_event())
    assert over_limit.status_code == 429
    assert "daily watcher event limit" in over_limit.text

    # Replaying an already recorded event_id remains idempotent even at the cap.
    replay = await client.post(_URL, headers=_HEADERS, json=first)
    assert replay.status_code == 200, replay.text
    assert replay.json()["created"] is False

    # Another actor has an independent daily quota.
    other_actor = {**_HEADERS, "X-Admin-Actor": "second-operator@example.com"}
    other = await client.post(_URL, headers=other_actor, json=_event())
    assert other.status_code == 200, other.text


async def test_rejects_missing_actor_and_unsafe_fields(
    app: FastAPI,
    client: httpx.AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    _install(app, session_maker)
    no_actor = await client.post(
        _URL,
        headers={"Authorization": _HEADERS["Authorization"]},
        json=_event(),
    )
    assert no_actor.status_code == 422

    for bad in (
        _event(kind="merged_pr"),
        _event(external_url="http://example.com/x"),
        _event(github_repo="not a repo"),
        _event(summary=""),
        _event(details={"blob": "x" * 20_000}),
    ):
        response = await client.post(_URL, headers=_HEADERS, json=bad)
        assert response.status_code == 422, bad

    unauthenticated = await client.get(_URL)
    assert unauthenticated.status_code in {401, 403}


async def test_watcher_events_guard_allows_redaction_and_aged_retention_only(
    app: FastAPI,
    client: httpx.AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    _install(app, session_maker)
    body = _event()
    response = await client.post(_URL, headers=_HEADERS, json=body)
    assert response.status_code == 200, response.text
    event_id = str(body["event_id"])

    for statement in (
        "UPDATE watcher_events SET summary = 'rewritten'",
        (
            "UPDATE watcher_events "
            "SET redacted_at = now(), summary = NULL, details = NULL, actor = 'forged'"
        ),
        "DELETE FROM watcher_events",
    ):
        async with session_maker() as session:
            with pytest.raises(DBAPIError, match="append-only"):
                async with session.begin():
                    await session.execute(text(statement))

    # One-time redaction clears summary and details while preserving audit metadata.
    async with session_maker() as session, session.begin():
        await session.execute(
            text(
                "UPDATE watcher_events "
                "SET redacted_at = now(), summary = NULL, details = NULL "
                "WHERE event_id = :event_id"
            ),
            {"event_id": event_id},
        )

    listed = await client.get(_URL, headers=_HEADERS, params={"event_id": event_id})
    assert listed.status_code == 200, listed.text
    redacted_row = listed.json()["events"][0]
    assert redacted_row["summary"] is None
    assert redacted_row["details"] is None
    assert redacted_row["redacted_at"] is not None
    assert redacted_row["actor"] == "operator@example.com"

    # A redacted row cannot be modified again.
    async with session_maker() as session:
        with pytest.raises(DBAPIError, match="append-only"):
            async with session.begin():
                await session.execute(
                    text(
                        "UPDATE watcher_events SET redacted_at = now() "
                        "WHERE event_id = :event_id"
                    ),
                    {"event_id": event_id},
                )

    # Rows older than 90 days can be deleted for retention sweeps.
    old_event_id = str(uuid4())
    async with session_maker() as session, session.begin():
        await session.execute(
            text(
                "INSERT INTO watcher_events "
                "(event_id, run_id, kind, summary, details, actor, "
                "payload_sha256, recorded_at) "
                "VALUES (:event_id, 'old-run', 'observation', 'aged event', "
                "'{}'::jsonb, 'operator@example.com', :sha, "
                "now() - INTERVAL '91 days')"
            ),
            {"event_id": old_event_id, "sha": "a" * 64},
        )
    async with session_maker() as session, session.begin():
        deleted = await session.execute(
            text(
                "DELETE FROM watcher_events WHERE event_id = :event_id "
                "RETURNING event_id"
            ),
            {"event_id": old_event_id},
        )
        assert str(deleted.scalar_one()) == old_event_id
