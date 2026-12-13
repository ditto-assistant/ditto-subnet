"""Contract tests for the append-only subnet-watcher event log."""

import asyncio
import json
from collections.abc import AsyncIterator
from dataclasses import replace
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI
from pydantic import ValidationError
from sqlalchemy import event, func, select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from ditto.api_models.admin_watcher_events import AdminWatcherEventRecordRequest
from ditto.api_server.dependencies import get_session
from ditto.api_server.endpoints import admin_watcher_events
from ditto.db.queries.watcher_events import WatcherEventFilter, list_watcher_events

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

    for bad_float in (float("nan"), float("inf"), float("-inf")):
        with pytest.raises(ValidationError):
            AdminWatcherEventRecordRequest.model_validate(
                _event(details={"nested": {"metric": bad_float}})
            )
        raw_payload = json.dumps(
            _event(details={"nested": {"metric": bad_float}}), allow_nan=True
        )
        non_finite = await client.post(
            _URL,
            headers={**_HEADERS, "Content-Type": "application/json"},
            content=raw_payload,
        )
        assert non_finite.status_code == 422, raw_payload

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


async def test_concurrent_posts_serialize_per_actor_daily_cap(
    app: FastAPI,
    client: httpx.AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install(app, session_maker)
    actor = _HEADERS["X-Admin-Actor"]
    monkeypatch.setattr(admin_watcher_events, "WATCHER_EVENT_MAX_PER_ACTOR_PER_DAY", 1)

    # Deterministic check: hold the actor advisory lock while inserting the
    # actor's single allowed event; a concurrent POST must wait for the lock
    # and then observe the freshly committed row under READ COMMITTED.
    async with session_maker() as holder:
        await holder.begin()
        await holder.execute(
            select(
                func.pg_advisory_xact_lock(
                    func.hashtextextended("watcher-events:" + actor, 0)
                )
            )
        )
        await holder.execute(
            text(
                "INSERT INTO watcher_events "
                "(event_id, run_id, kind, summary, details, actor, payload_sha256) "
                "VALUES (:event_id, 'watch-lock', 'observation', 'first event', "
                "'{}'::jsonb, :actor, :sha)"
            ),
            {"event_id": str(uuid4()), "actor": actor, "sha": "b" * 64},
        )

        waiting_post = asyncio.create_task(
            client.post(_URL, headers=_HEADERS, json=_event())
        )
        await asyncio.sleep(0.05)
        assert not waiting_post.done()

        await holder.commit()
        response = await asyncio.wait_for(waiting_post, timeout=5.0)
        assert response.status_code == 429, response.text

    # Concurrent burst for a fresh actor with cap=2: exactly 2 succeed.
    burst_actor = {**_HEADERS, "X-Admin-Actor": "burst-operator@example.com"}
    monkeypatch.setattr(admin_watcher_events, "WATCHER_EVENT_MAX_PER_ACTOR_PER_DAY", 2)
    burst_responses = await asyncio.gather(
        *(client.post(_URL, headers=burst_actor, json=_event()) for _ in range(6))
    )
    statuses = sorted(resp.status_code for resp in burst_responses)
    assert statuses == [200, 200, 429, 429, 429, 429]

    # Concurrent idempotent replay of the same event_id at cap=1 succeeds cleanly.
    replay_actor = {**_HEADERS, "X-Admin-Actor": "replay-operator@example.com"}
    monkeypatch.setattr(admin_watcher_events, "WATCHER_EVENT_MAX_PER_ACTOR_PER_DAY", 1)
    shared = _event()
    replay_responses = await asyncio.gather(
        *(client.post(_URL, headers=replay_actor, json=shared) for _ in range(3))
    )
    assert [resp.status_code for resp in replay_responses] == [200, 200, 200]
    assert sorted(resp.json()["created"] for resp in replay_responses) == [
        False,
        False,
        True,
    ]


async def test_list_watcher_events_reads_single_consistent_snapshot(
    app: FastAPI,
    client: httpx.AsyncClient,
    engine: AsyncEngine,
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    _install(app, session_maker)

    # Empty table returns zeros without failing the outer join.
    empty = await client.get(_URL, headers=_HEADERS)
    assert empty.status_code == 200, empty.text
    assert empty.json()["total"] == 0
    assert empty.json()["counts_by_kind"] == {}
    assert empty.json()["events"] == []

    for kind in ("decision", "decision", "issue_filed"):
        resp = await client.post(_URL, headers=_HEADERS, json=_event(kind=kind))
        assert resp.status_code == 200, resp.text

    # Filtering to a kind with 0 rows or offsetting past the end still returns
    # accurate total and per-kind counts.
    missing_kind = await client.get(_URL, headers=_HEADERS, params={"kind": "error"})
    assert missing_kind.status_code == 200, missing_kind.text
    assert missing_kind.json()["total"] == 0
    assert missing_kind.json()["counts_by_kind"] == {"decision": 2, "issue_filed": 1}
    assert missing_kind.json()["events"] == []

    past_end = await client.get(
        _URL, headers=_HEADERS, params={"limit": 10, "offset": 10}
    )
    assert past_end.status_code == 200, past_end.text
    assert past_end.json()["total"] == 3
    assert past_end.json()["counts_by_kind"] == {"decision": 2, "issue_filed": 1}
    assert past_end.json()["events"] == []
    assert past_end.json()["has_more"] is False

    # Verify list_watcher_events executes as a single SQL statement so total,
    # per-kind counts, and page always share one PostgreSQL MVCC snapshot.
    statements: list[str] = []

    def _capture(
        _conn: object,
        _cursor: object,
        statement: str,
        _params: object,
        _context: object,
        _executemany: object,
    ) -> None:
        statements.append(statement)

    event.listen(engine.sync_engine, "before_cursor_execute", _capture)
    try:
        async with session_maker() as session, session.begin():
            total, counts, rows = await list_watcher_events(
                session, WatcherEventFilter(), limit=50, offset=0
            )
    finally:
        event.remove(engine.sync_engine, "before_cursor_execute", _capture)

    assert len(statements) == 1
    assert total == 3
    assert counts == {"decision": 2, "issue_filed": 1}
    assert len(rows) == 3

    # Concurrent READ COMMITTED inserts must never produce inconsistent
    # total / counts_by_kind / page combinations.
    stop_inserting = asyncio.Event()

    async def _writer() -> None:
        for idx in range(10):
            resp = await client.post(
                _URL,
                headers=_HEADERS,
                json=_event(kind="observation" if idx % 2 == 0 else "error"),
            )
            assert resp.status_code == 200, resp.text
        stop_inserting.set()

    async def _reader() -> None:
        while not stop_inserting.is_set():
            async with session_maker() as session, session.begin():
                t, c, r = await list_watcher_events(
                    session, WatcherEventFilter(), limit=50, offset=0
                )
            assert t == sum(c.values())
            assert len(r) == t
            observed: dict[str, int] = {}
            for row in r:
                observed[row.kind] = observed.get(row.kind, 0) + 1
            assert observed == c

    await asyncio.gather(_writer(), _reader())
