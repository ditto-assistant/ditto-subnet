"""Contract and concurrency tests for public source-release settings."""

from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
)

from ditto.api_server.dependencies import get_session

pytestmark = pytest.mark.asyncio

_ADMIN_TOKEN = "test-admin-token-at-least-32-characters"
_HEADERS = {"Authorization": f"Bearer {_ADMIN_TOKEN}"}


def _install(app: FastAPI, maker: async_sessionmaker[AsyncSession]) -> None:
    app.state.config = replace(app.state.config, admin_api_token=_ADMIN_TOKEN)

    async def _session() -> AsyncIterator[AsyncSession]:
        async with maker() as session:
            yield session

    app.dependency_overrides[get_session] = _session


def _payload(hours: int, expected: int = 0) -> dict[str, object]:
    return {
        "expected_revision": expected,
        "embargo_hours": hours,
        "reason": f"stage public source release at {hours} hours",
        "actor": "operator@example.com",
        "confirmation": f"SET SOURCE EMBARGO {hours} HOURS",
    }


def _never(expected: int) -> dict[str, object]:
    return {
        "expected_revision": expected,
        "disclosure": "never",
        # Required and in range even under `never`. It is retained, not used,
        # so returning to `public` restores an agreed window rather than
        # forcing one to be invented during the reversal.
        "embargo_hours": 48,
        "reason": "subnet policy: source is not published",
        "actor": "operator@example.com",
        "confirmation": "SET SOURCE DISCLOSURE NEVER",
    }


async def test_never_needs_its_own_phrase_and_rejects_an_unknown_policy(
    app: FastAPI,
    client: httpx.AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    _install(app, session_maker)
    head = (
        await client.get("/api/v1/admin/artifact-release-settings", headers=_HEADERS)
    ).json()["current"]["revision"]

    # The hours phrase must not apply a `never` policy. These two are one
    # keystroke apart in intent and a world apart in effect.
    borrowed = {**_never(head), "confirmation": "SET SOURCE EMBARGO 48 HOURS"}
    assert (
        await client.post(
            "/api/v1/admin/artifact-release-settings",
            headers=_HEADERS,
            json=borrowed,
        )
    ).status_code == 409

    # And a policy the enum does not know is a 422, not a silently stored
    # string that the release gate would later read as "not public".
    unknown = {**_never(head), "disclosure": "private"}
    assert (
        await client.post(
            "/api/v1/admin/artifact-release-settings",
            headers=_HEADERS,
            json=unknown,
        )
    ).status_code == 422


async def test_omitting_disclosure_keeps_the_write_public(
    app: FastAPI,
    client: httpx.AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    """The strip hazard, from the platform side.

    Backroom boards submit whole policies and `z.object` drops what it does not
    declare, so a console that never learned about `disclosure` would omit it
    on every embargo save. The safe direction for that omission is `public` --
    the status quo, and a visible one -- rather than inheriting `never` and
    silently keeping the subnet dark after an unrelated window change.
    """
    _install(app, session_maker)
    head = (
        await client.get("/api/v1/admin/artifact-release-settings", headers=_HEADERS)
    ).json()["current"]["revision"]
    applied = await client.post(
        "/api/v1/admin/artifact-release-settings",
        headers=_HEADERS,
        json=_never(head),
    )
    assert applied.json()["disclosure"] == "never"

    legacy = await client.post(
        "/api/v1/admin/artifact-release-settings",
        headers=_HEADERS,
        json=_payload(12, expected=applied.json()["revision"]),
    )
    assert legacy.status_code == 200, legacy.text
    assert legacy.json()["disclosure"] == "public"


async def test_release_gate_reports_the_reveal_plan_shadow(
    app: FastAPI,
    client: httpx.AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    from ditto.api_server import source_emission_collector
    from ditto.db.models import SourceEmissionCollectorCursor

    _install(app, session_maker)
    for mode in ("shadow", "primary"):
        # No comparison yet: no status, never a zero-miss summary.
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(source_emission_collector, "_REVEAL_PLAN_MODE", mode)
            response = await client.get(
                "/api/v1/admin/artifact-release-settings", headers=_HEADERS
            )
        assert response.json()["release_gate"]["reveal_plan_shadow"] is None
    async with session_maker() as session, session.begin():
        session.add(
            SourceEmissionCollectorCursor(
                netuid=app.state.config.chain.netuid,
                block=9200000,
                block_hash="0x" + "ab" * 32,
                updated_at=datetime(2026, 10, 18, tzinfo=UTC),
                reveal_plan_shadow={
                    "ranges": 3,
                    "agreed": 2,
                    "missed": 1,
                    "blocks": 2160,
                    "calls": 240,
                    "last_outcome": "agreed",
                    "recent_misses": [
                        {"first_block": 1, "last_block": 720, "blocks": [42]}
                    ],
                    "updated_at": "2026-10-18T03:00:00+00:00",
                },
            )
        )
    response = await client.get(
        "/api/v1/admin/artifact-release-settings", headers=_HEADERS
    )
    shadow = response.json()["release_gate"]["reveal_plan_shadow"]
    assert shadow["mode"] == "primary"
    assert (shadow["ranges"], shadow["agreed"], shadow["missed"]) == (3, 2, 1)
    assert shadow["recent_misses"] == [
        {"first_block": 1, "last_block": 720, "blocks": [42]}
    ]


async def test_release_gate_reports_how_catch_up_ranges_replayed(
    app: FastAPI,
    client: httpx.AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    from ditto.db.models import SourceEmissionCollectorCursor

    _install(app, session_maker)
    response = await client.get(
        "/api/v1/admin/artifact-release-settings", headers=_HEADERS
    )
    # No planned range yet: no summary, never a zero-fallback one.
    assert response.json()["release_gate"]["catch_up"] is None
    async with session_maker() as session, session.begin():
        session.add(
            SourceEmissionCollectorCursor(
                netuid=app.state.config.chain.netuid,
                block=9200000,
                block_hash="0x" + "ab" * 32,
                updated_at=datetime(2026, 10, 20, tzinfo=UTC),
                catch_up={
                    "ranges": 4,
                    "sparse": 2,
                    "full_scan": 1,
                    "error": 1,
                    "blocks_read": 9,
                    "blocks_skipped": 1431,
                    "full_scan_reasons": {"uid_mapping": 1},
                    "last_range": [9199281, 9200000],
                    "last_outcome": "sparse",
                    "last_error": "RPC call is unsafe",
                    "updated_at": "2026-10-20T03:00:00+00:00",
                },
            )
        )
    response = await client.get(
        "/api/v1/admin/artifact-release-settings", headers=_HEADERS
    )
    catch_up = response.json()["release_gate"]["catch_up"]
    # Recorded before planners were named: the planner running now.
    assert catch_up["planner"] == "reveal"
    assert (catch_up["sparse"], catch_up["full_scan"], catch_up["error"]) == (2, 1, 1)
    assert catch_up["full_scan_reasons"] == {"uid_mapping": 1}
    assert (catch_up["blocks_read"], catch_up["blocks_skipped"]) == (9, 1431)
    # A summary names the planner that replayed its ranges, whatever runs now.
    async with session_maker() as session, session.begin():
        cursor = await session.get(
            SourceEmissionCollectorCursor, app.state.config.chain.netuid
        )
        assert cursor is not None and cursor.catch_up is not None
        cursor.catch_up = {**cursor.catch_up, "planner": "event"}
    response = await client.get(
        "/api/v1/admin/artifact-release-settings", headers=_HEADERS
    )
    assert response.json()["release_gate"]["catch_up"]["planner"] == "event"


async def test_release_gate_flags_a_cursor_that_stopped_moving(
    app: FastAPI,
    client: httpx.AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    """#2704: a stalled collector must read differently from a current one."""
    from sqlalchemy import update

    from ditto.api_server.source_emission_collector import (
        SOURCE_EMISSION_CURSOR_STALL_SECONDS,
        SourceEmissionCollector,
    )
    from ditto.db.models import SourceEmissionCollectorCursor
    from ditto.db.queries.source_emission_collector import (
        advance_source_emission_cursor,
    )

    _install(app, session_maker)
    netuid = app.state.config.chain.netuid
    advanced_at = datetime.now(UTC) - timedelta(minutes=5)
    async with session_maker() as session, session.begin():
        assert await advance_source_emission_cursor(
            session,
            netuid=netuid,
            block=9200000,
            block_hash="0x" + "ab" * 32,
            expected_block=None,
            expected_block_hash=None,
            now=advanced_at,
        )

    async def gate() -> dict[str, Any]:
        response = await client.get(
            "/api/v1/admin/artifact-release-settings", headers=_HEADERS
        )
        assert response.status_code == 200
        return response.json()["release_gate"]

    current = await gate()
    assert current["collector_stalled"] is False
    assert current["collector_stall_after_seconds"] == (
        SOURCE_EMISSION_CURSOR_STALL_SECONDS
    )
    assert datetime.fromisoformat(current["collector_cursor_advanced_at"]) == (
        advanced_at
    )

    # A blocked sweep records why and leaves the advance time alone, which is
    # what lets the age measure the stall.
    collector = SourceEmissionCollector(
        app_state=app.state, session_maker=session_maker, interval_seconds=0.0
    )

    async def blocked() -> None:
        collector._stop.set()
        raise RuntimeError("source runtime fingerprint is not audited")

    collector.sweep = blocked  # type: ignore[method-assign]
    await collector._run()
    reported = await gate()
    assert reported["collector_blocked_reason"] == (
        "RuntimeError: source runtime fingerprint is not audited"
    )
    assert (
        reported["collector_cursor_advanced_at"]
        == (current["collector_cursor_advanced_at"])
    )
    # A transient failure inside the window is not a stall.
    assert reported["collector_stalled"] is False

    # The same reason an hour on is.
    async with session_maker() as session, session.begin():
        await session.execute(
            update(SourceEmissionCollectorCursor)
            .where(SourceEmissionCollectorCursor.netuid == netuid)
            .values(
                updated_at=datetime.now(UTC)
                - timedelta(seconds=SOURCE_EMISSION_CURSOR_STALL_SECONDS + 60)
            )
        )
    stalled = await gate()
    assert stalled["collector_stalled"] is True
    assert stalled["collector_blocked_reason"] is not None

    # So is a cursor that stopped without saying why.
    async with session_maker() as session, session.begin():
        await session.execute(
            update(SourceEmissionCollectorCursor)
            .where(SourceEmissionCollectorCursor.netuid == netuid)
            .values(last_blocked_reason=None)
        )
    silent = await gate()
    assert silent["collector_blocked_reason"] is None
    assert silent["collector_stalled"] is True


async def test_pending_receipt_count_avoids_correlated_jsonb_scan(
    app: FastAPI,
    client: httpx.AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    """Flattened anti-join matches containment semantics without O(R*P) @> scans."""
    from uuid import uuid4

    from sqlalchemy import text

    from ditto.api_server.endpoints.admin_artifact_release_settings import (
        _pending_receipt_count_statement,
    )
    from ditto.db.models import SourceEmissionPayoutResolution, ValidatorWeightReceipt

    _install(app, session_maker)
    netuid = app.state.config.chain.netuid
    other_netuid = netuid + 1
    now = datetime.now(UTC)

    def _receipt(digest: str, *, subnet: int = netuid) -> ValidatorWeightReceipt:
        return ValidatorWeightReceipt(
            validator_hotkey=f"hotkey-{digest}",
            request_id=uuid4(),
            attempt_id=uuid4(),
            netuid=subnet,
            receipt_digest=digest,
            ciphertext_hash=f"cipher-{digest}",
            receipt={},
            first_seen_at=now,
            signed_at=1,
            signature="ab" * 64,
        )

    def _resolution(
        block_hash: str, proof: dict[str, Any], *, subnet: int = netuid
    ) -> SourceEmissionPayoutResolution:
        return SourceEmissionPayoutResolution(
            netuid=subnet,
            block_hash=block_hash,
            agent_id=uuid4(),
            artifact_sha256="aa" * 32,
            proof=proof,
            created_at=now,
        )

    async with session_maker() as session, session.begin():
        session.add_all(
            [
                _receipt("resolved-once"),
                _receipt("resolved-twice"),
                _receipt("pending-plain"),
                _receipt("pending-other-netuid-only"),
                _receipt("pending-nonstring-match"),
                _receipt("other-netuid-receipt", subnet=other_netuid),
                _resolution(
                    "0x01",
                    {
                        "validators": [
                            {"receipt_digest": "resolved-once"},
                            {"receipt_digest": "resolved-twice"},
                            {"other": "missing-key"},
                            {"receipt_digest": None},
                            {"receipt_digest": 123},
                            "scalar-element",
                        ]
                    },
                ),
                _resolution(
                    "0x02",
                    {"validators": [{"receipt_digest": "resolved-twice"}]},
                ),
                # Malformed/empty proofs must not error or hide pending receipts.
                _resolution("0x03", {}),
                _resolution("0x04", {"validators": None}),
                _resolution("0x05", {"validators": "not-an-array"}),
                # A resolution on another netuid must not clear our receipt.
                _resolution(
                    "0x06",
                    {"validators": [{"receipt_digest": "pending-other-netuid-only"}]},
                    subnet=other_netuid,
                ),
            ]
        )

    response = await client.get(
        "/api/v1/admin/artifact-release-settings", headers=_HEADERS
    )
    assert response.status_code == 200
    assert response.json()["release_gate"]["pending_receipt_count"] == 3

    async with session_maker() as session:
        stmt = _pending_receipt_count_statement(netuid)
        compiled = stmt.compile(
            dialect=session.bind.dialect, compile_kwargs={"literal_binds": True}
        )
        plan_rows = (
            (await session.execute(text(f"EXPLAIN (ANALYZE, FORMAT TEXT) {compiled}")))
            .scalars()
            .all()
        )
        plan = "\n".join(plan_rows)
    assert "@>" not in plan
    assert "SubPlan" not in plan
    assert "Anti Join" in plan
    assert "jsonb_array_elements" in plan
