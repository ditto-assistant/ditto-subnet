"""Optional shipping details, the public audit log, and the fixed payout clock."""

from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from typing import Any
from uuid import uuid4

import pytest
from fastapi import FastAPI
from httpx import AsyncClient, Response
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ditto.api_models.popi import PopiSettingsValues
from ditto.api_server import popi as lane
from ditto.api_server.dependencies import get_session
from ditto.api_server.popi_council import load_live_capabilities
from ditto.db.models import PopiCapability, PopiReceipt, PopiSettings

ADMIN_TOKEN = "test-popi-admin-token-at-least-32-chars"
ADMIN_HEADERS = {"Authorization": f"Bearer {ADMIN_TOKEN}"}
ADMIN = "/api/v1/admin/popi"
PUBLIC = "/api/v1/public/popi"
OPERATOR = "op@heyditto.ai"
SHA = "a" * 64
SLUG = "feature-one"
BLOG = "https://heyditto.ai/blog/feature-one"
MERGE = sha256(b"merge").hexdigest()
SHIPPED = "2026-12-01T12:00:00+00:00"
BEFORE_AUDIT = "5b0e7c2d91fa"

# The 17 receipts that were live when the payout clock moved to its own column:
# track, tier, miner, shipped_at, created_at. shipped_at is what they tapered from.
SECURITY = "mac_runner_security"
LIVE_RECEIPTS = [
    (
        "agent",
        "T2",
        "miner-1",
        "2026-12-22T22:06:35Z",
        "2026-12-23T03:40:44.621Z",
    ),
    (
        "agent",
        "T2",
        "miner-2",
        "2026-12-23T02:02:37Z",
        "2026-12-23T03:40:50.325Z",
    ),
    (
        "agent",
        "T2",
        "miner-3",
        "2026-12-21T21:41:49Z",
        "2026-12-23T03:40:56.571Z",
    ),
    (
        "agent",
        "T1",
        "miner-4",
        "2026-12-21T21:41:49Z",
        "2026-12-23T03:41:02.035Z",
    ),
    (
        "agent",
        "T2",
        "miner-5",
        "2026-12-20T01:23:39Z",
        "2026-12-23T03:41:06.869Z",
    ),
    (
        "agent",
        "T2",
        "miner-6",
        "2026-12-19T08:49:04Z",
        "2026-12-23T03:41:12.143Z",
    ),
    (
        "generator",
        "T2",
        "miner-7",
        "2026-12-23T12:53:25Z",
        "2026-12-23T13:34:43.005Z",
    ),
    (
        SECURITY,
        "T2",
        "miner-8",
        "2026-12-25T16:41:14Z",
        "2026-12-25T16:44:38.056Z",
    ),
    (
        SECURITY,
        "T2",
        "miner-9",
        "2026-12-25T16:41:14Z",
        "2026-12-25T16:44:52.817Z",
    ),
    (
        SECURITY,
        "T2",
        "miner-9",
        "2026-12-25T16:41:14Z",
        "2026-12-25T16:44:58.797Z",
    ),
    (
        SECURITY,
        "T2",
        "miner-9",
        "2026-12-25T16:41:14Z",
        "2026-12-25T16:45:03.979Z",
    ),
    (
        SECURITY,
        "T1",
        "miner-10",
        "2026-12-25T16:41:14Z",
        "2026-12-25T16:45:09.086Z",
    ),
    (
        SECURITY,
        "T1",
        "miner-6",
        "2026-12-25T16:41:14Z",
        "2026-12-25T16:45:13.882Z",
    ),
    (
        SECURITY,
        "T2",
        "miner-6",
        "2026-12-25T16:41:14Z",
        "2026-12-25T16:45:18.936Z",
    ),
    (
        SECURITY,
        "T2",
        "miner-6",
        "2026-12-25T16:41:14Z",
        "2026-12-25T16:45:23.690Z",
    ),
    (
        SECURITY,
        "T1",
        "miner-6",
        "2026-12-25T16:41:14Z",
        "2026-12-25T16:45:33.840Z",
    ),
    (
        SECURITY,
        "T1",
        "miner-6",
        "2026-12-25T16:41:14Z",
        "2026-12-25T16:45:38.688Z",
    ),
]

LIVE_SETTINGS = PopiSettingsValues(
    mode="hybrid",
    agent_popi_share_bps=6400,
    generator_pobi_share_bps=1600,
    security_popi_share_bps=800,
    gate_slice_share_bps=1200,
    agent_target_active_credits=10,
    generator_target_active_credits=4,
    security_target_active_credits=4,
)
# Weights and burn that the code before this change computed for those receipts.
WEIGHTS_BEFORE: dict[datetime, tuple[dict[str, float], float]] = {
    datetime.fromisoformat("2026-12-27T00:00:00+00:00"): (
        {
            "miner-1": 0.1272158442678037,
            "miner-10": 0.0036363636363636364,
            "miner-2": 0.12813921779559637,
            "miner-3": 0.12172539959968041,
            "miner-4": 0.04057513319989347,
            "miner-5": 0.112716604260264,
            "miner-6": 0.14235507360403477,
            "miner-7": 0.10186328217130548,
            "miner-8": 0.010909090909090908,
            "miner-9": 0.03272727272727273,
        },
        0.17813671782869456,
    ),
    datetime.fromisoformat("2027-03-01T00:00:00+00:00"): (
        {
            "miner-1": 0.03248034627446713,
            "miner-10": 0.0035321603098068823,
            "miner-2": 0.03256193983082094,
            "miner-3": 0.03198152602287165,
            "miner-4": 0.010660508674290551,
            "miner-5": 0.031108268261570877,
            "miner-6": 0.06258113835346449,
            "miner-7": 0.020492932031495714,
            "miner-8": 0.010596480929420648,
            "miner-9": 0.031789442788261936,
        },
        0.7322152565235291,
    ),
}


@pytest.fixture
def api(
    app: FastAPI,
    client: AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
) -> AsyncClient:
    app.state.config = replace(app.state.config, admin_api_token=ADMIN_TOKEN)
    app.state.session_maker = session_maker

    async def _session() -> AsyncIterator[AsyncSession]:
        async with session_maker() as session:
            yield session

    app.dependency_overrides[get_session] = _session
    return client


async def _mint(api: AsyncClient, **extra: Any) -> Response:
    slug = extra.get("feature_slug", SLUG)
    payload: dict[str, Any] = {
        "track": "agent",
        "miner_coldkey": "ck",
        "miner_hotkey": "hk",
        "submission_id": "sub-one",
        "source_sha256": SHA,
        "feature_slug": slug,
        "feature_title": "Feature",
        "feature_summary": "Summary.",
        "impact_tier": "T2",
        "council_verdict": {"consensus": "human_override", "votes": []},
        "actor": OPERATOR,
        "confirmation": f"MINT POPI RECEIPT {slug}",
    }
    if extra.get("track", "agent") == "agent":
        payload |= {
            "impact_override_reason": "Owner approved this one",
            "impact_override_confirmation": f"OVERRIDE POPI IMPACT {slug}",
        }
    return await api.post(
        f"{ADMIN}/receipts", headers=ADMIN_HEADERS, json=payload | extra
    )


async def _update(
    api: AsyncClient, receipt_id: str, version: int, **fields: Any
) -> Response:
    payload = {
        "expected_version": version,
        "reason": "Shipping details confirmed",
        "actor": OPERATOR,
        "confirmation": f"UPDATE POPI RECEIPT {receipt_id}",
    }
    return await api.post(
        f"{ADMIN}/receipts/{receipt_id}/update",
        headers=ADMIN_HEADERS,
        json=payload | fields,
    )


async def _revoke(api: AsyncClient, receipt_id: str) -> Response:
    return await api.post(
        f"{ADMIN}/receipts/{receipt_id}/revoke",
        headers=ADMIN_HEADERS,
        json={
            "reason": f"Reported by {OPERATOR} at ditto-assistant/backend 0f1e2d3c4b",
            "actor": OPERATOR,
            "confirmation": f"REVOKE POPI RECEIPT {receipt_id}",
        },
    )


async def _public(api: AsyncClient, path: str, **params: Any) -> list[dict[str, Any]]:
    resp = await api.get(f"{PUBLIC}/{path}", params=params)
    assert resp.status_code == 200, resp.text
    return resp.json()["items"]


# --- Payout clock -----------------------------------------------------------


def _assert_unchanged(receipts: list[PopiReceipt]) -> None:
    for as_of, (weights, burn) in WEIGHTS_BEFORE.items():
        computed = lane.compute_popi_weights(
            receipts=receipts,
            gate_evaluations=[],
            settings=LIVE_SETTINGS,
            as_of=as_of,
        )
        assert computed.weights == pytest.approx(weights, rel=1e-12)
        assert computed.burn_fraction == pytest.approx(burn, rel=1e-12)


def _alembic(*args: str) -> None:
    done = subprocess.run(
        [sys.executable, "-m", "alembic", *args],
        env=os.environ.copy(),
        capture_output=True,
        text=True,
    )
    assert done.returncode == 0, done.stderr


async def test_migration_keeps_every_live_payout(
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    """The real migration runs over the 17 live receipts and moves no weight."""
    _alembic("downgrade", BEFORE_AUDIT)
    try:
        async with session_maker() as session, session.begin():
            for n, (track, tier, miner, shipped, created) in enumerate(LIVE_RECEIPTS):
                await session.execute(
                    text(
                        """
                        INSERT INTO popi_receipts (
                            receipt_id, track, miner_coldkey, miner_hotkey,
                            submission_id, source_sha256, feature_slug,
                            feature_title, feature_summary, impact_tier,
                            blog_post_url, private_merge_attestation_sha,
                            council_verdict_json, shipped_at, minted_by, created_at
                        ) VALUES (
                            :id, :track, :miner, :miner, :sub, :sha, :slug,
                            'Title', 'Summary', :tier, :blog, :merge,
                            '{}'::jsonb, :shipped, :actor, :created
                        )
                        """
                    ),
                    {
                        "id": uuid4(),
                        "track": track,
                        "miner": miner,
                        "sub": f"sub-{n}",
                        "sha": SHA,
                        "slug": f"feature-{n}",
                        "tier": tier,
                        "blog": BLOG,
                        "merge": MERGE,
                        "shipped": datetime.fromisoformat(shipped),
                        "actor": OPERATOR,
                        "created": datetime.fromisoformat(created),
                    },
                )
                await session.execute(
                    text(
                        "INSERT INTO popi_capabilities (slug, title, summary, "
                        "blog_post_url, track, shipped_at, created_by) VALUES "
                        "(:slug, 'Title', 'Summary', :blog, :track, :shipped, 'op')"
                    ),
                    {
                        "slug": f"feature-{n}",
                        "blog": BLOG,
                        "track": track,
                        "shipped": datetime.fromisoformat(shipped),
                    },
                )
        # Pooled connections hold statements prepared against the old schema.
        await session_maker.kw["bind"].dispose()
    finally:
        _alembic("upgrade", "head")

    async with session_maker() as session:
        receipts = list(
            await session.scalars(
                select(PopiReceipt).order_by(
                    PopiReceipt.created_at, PopiReceipt.receipt_id
                )
            )
        )
        assert len(receipts) == 17
        assert all(r.taper_started_at == r.shipped_at for r in receipts)
        _assert_unchanged(receipts)

        log = await lane.list_receipt_audit(
            session, receipt_id=None, limit=200, offset=0, public_view=True
        )
        assert log.count == 17
        assert all(e.backfilled and e.operator_role == "system" for e in log.items)
        first = next(e for e in log.items if e.receipt_id == receipts[0].receipt_id)
        values = {c.field: c.new for c in first.changes}
        assert values["shipped_at"] == "2026-12-22T22:06:35+00:00"
        assert values["taper_started_at"] == values["shipped_at"]
        assert values["private_merge_attestation_sha"] == MERGE

        owners = {r.feature_slug: r.receipt_id for r in receipts}
        entries = list(
            await session.scalars(
                select(PopiCapability).where(PopiCapability.slug.in_(owners))
            )
        )
        assert len(entries) == 17
        assert all(e.state == "live" for e in entries)
        assert {e.slug: e.receipt_id for e in entries} == owners


async def test_clock_starts_at_mint_whatever_the_shipped_date(
    api: AsyncClient,
) -> None:
    for slug, extra in (("undated", {}), ("dated", {"shipped_at": SHIPPED})):
        minted = await _mint(api, feature_slug=slug, **extra)
        assert minted.status_code == 201, minted.text
        body = minted.json()
        assert body["taper_started_at"] == body["created_at"]
        assert body["current_taper"] == 1.0


async def test_updates_never_change_the_served_envelope(
    api: AsyncClient, session_maker: async_sessionmaker[AsyncSession]
) -> None:
    async with session_maker() as session, session.begin():
        row = await session.get(PopiSettings, 1)
        if row is None:
            row = PopiSettings(id=1)
            session.add(row)
        row.mode = "enforce"
    receipt = (await _mint(api)).json()
    await _mint(api, submission_id="sub-two", feature_slug="two", miner_hotkey="hk2")
    as_of = datetime.now(UTC) + timedelta(days=20)

    async def envelope() -> str:
        async with session_maker() as session:
            built = await lane.build_weight_envelope(session, as_of=as_of)
        assert built is not None and len(built.weights) == 2
        return built.model_dump_json()

    steps: list[dict[str, Any]] = [
        {"private_merge_attestation_sha": MERGE},
        {"shipped_at": SHIPPED, "blog_post_url": BLOG},
        {"shipped_at": "2025-01-01T00:00:00Z"},
        {
            "shipped_at": None,
            "blog_post_url": None,
            "private_merge_attestation_sha": None,
        },
    ]
    before = await envelope()
    for version, fields in enumerate(steps, start=1):
        done = await _update(api, receipt["receipt_id"], version, **fields)
        assert done.status_code == 200, done.text
        assert await envelope() == before


@pytest.mark.parametrize(
    "change",
    [
        "taper_started_at = now()",
        "created_at = now()",
        "miner_hotkey = 'other'",
        "miner_coldkey = 'other'",
        "impact_tier = 'T3'",
        "submission_id = 'other'",
        f"source_sha256 = '{MERGE}'",
        "track = 'generator'",
    ],
)
async def test_the_database_refuses_payout_changes(
    api: AsyncClient, session_maker: async_sessionmaker[AsyncSession], change: str
) -> None:
    assert (await _mint(api)).status_code == 201
    async with session_maker() as session:
        with pytest.raises(DBAPIError, match="payout fields cannot change"):
            await session.execute(text(f"UPDATE popi_receipts SET {change}"))


# --- State, updates and the log ---------------------------------------------


async def test_receipt_moves_from_confirmed_to_live_with_a_full_log(
    api: AsyncClient,
) -> None:
    minted = await _mint(api)
    assert minted.status_code == 201, minted.text
    rid = minted.json()["receipt_id"]

    async def shown() -> dict[str, Any]:
        return (await _public(api, "receipts"))[0]

    first = await shown()
    assert (first["state"], first["state_label"]) == (
        "confirmed",
        "Improvement confirmed",
    )
    assert first["shipped_at"] is None
    assert first["blog_post_url"] is None
    assert first["private_merge_attestation_sha"] is None
    assert first["minted_by"] == "operator"

    merged = await _update(api, rid, 1, private_merge_attestation_sha=MERGE)
    assert merged.json()["state"] == "merged"
    live = await _update(api, rid, 2, shipped_at=SHIPPED, blog_post_url=BLOG)
    assert live.json()["state"] == "live"
    # Leaving a field out keeps it; an explicit null clears it.
    cleared = await _update(api, rid, 3, shipped_at=None)
    assert cleared.json()["state"] == "merged"
    assert cleared.json()["blog_post_url"] == BLOG
    assert (await shown())["version"] == 4

    log = await _public(api, "receipt-audit", receipt_id=rid)
    assert [e["action"] for e in log] == ["update", "update", "update", "mint"]
    assert [e["receipt_version"] for e in log] == [4, 3, 2, 1]
    assert log[0]["changes"] == [{"field": "shipped_at", "old": SHIPPED, "new": None}]
    assert log[1]["changes"] == [
        {"field": "blog_post_url", "old": None, "new": BLOG},
        {"field": "shipped_at", "old": None, "new": SHIPPED},
    ]
    assert log[0]["reason"] == "Shipping details confirmed"
    assert log[3]["reason"] == "Impact override: Owner approved this one"
    assert OPERATOR not in str(log) + str(first)
    assert {e["operator_role"] for e in log} == {"operator"}

    private = await api.get(f"{ADMIN}/receipt-audit", headers=ADMIN_HEADERS)
    assert private.json()["items"][0]["operator"] == OPERATOR


async def test_updates_are_guarded(api: AsyncClient) -> None:
    rid = (await _mint(api)).json()["receipt_id"]
    good = {"blog_post_url": BLOG}
    cases: list[tuple[int, dict[str, Any]]] = [
        (409, {**good, "version": 2}),
        (400, {**good, "confirmation": "UPDATE POPI RECEIPT"}),
        (422, {**good, "reason": "short"}),
        (422, {}),
        (422, {**good, "impact_tier": "T3"}),
        (422, {**good, "taper_started_at": SHIPPED}),
        (422, {"shipped_at": "2999-01-01T00:00:00Z"}),
        (422, {"private_merge_attestation_sha": SHA}),
        (409, {"shipped_at": None}),  # already empty
    ]
    for expected, fields in cases:
        call: dict[str, Any] = {"version": 1, **fields}
        resp = await _update(api, rid, **call)
        assert resp.status_code == expected, (fields, resp.text)
    missing = await _update(api, str(uuid4()), 1, **good)
    assert missing.status_code == 404
    assert len(await _public(api, "receipt-audit")) == 1

    assert (await _revoke(api, rid)).status_code == 200
    assert (await _update(api, rid, 2, **good)).status_code == 409


@pytest.mark.parametrize(
    "placeholder",
    [
        {"blog_post_url": ""},
        {"blog_post_url": "TBD"},
        {"blog_post_url": "https://heyditto.ai"},
        {"blog_post_url": "https://heyditto.ai/blog/coming-soon"},
        {"blog_post_url": "https://example.com/post"},
        {"blog_post_url": "http://heyditto.ai/blog/post"},
        {"blog_post_url": "https://github.com/ditto-assistant/backend/pull/1"},
        {"private_merge_attestation_sha": "0" * 64},
        {"private_merge_attestation_sha": "deadbeef" * 8},
        {"private_merge_attestation_sha": sha256(b"").hexdigest()},
        {"shipped_at": "1970-01-01T00:00:00Z"},
        {"shipped_at": "2999-01-01T00:00:00Z"},
    ],
)
async def test_placeholders_are_refused_at_mint(
    api: AsyncClient, placeholder: dict[str, str]
) -> None:
    assert (await _mint(api, **placeholder)).status_code == 422
    assert await _public(api, "receipts") == []


async def test_log_is_append_only_and_scrubs_private_details(
    api: AsyncClient, session_maker: async_sessionmaker[AsyncSession]
) -> None:
    rid = (await _mint(api)).json()["receipt_id"]
    assert (await _revoke(api, rid)).status_code == 200
    # A revoked receipt leaves the ledger but its log stays public.
    assert await _public(api, "receipts") == []
    entry = (await _public(api, "receipt-audit", receipt_id=rid))[0]
    assert entry["action"] == "revoke"
    assert entry["reason"] == "Reported by [redacted] at [redacted] [redacted]"
    for statement in (
        "UPDATE popi_receipt_audit SET reason = 'rewritten history'",
        "DELETE FROM popi_receipt_audit",
        "TRUNCATE popi_receipt_audit CASCADE",
    ):
        async with session_maker() as session:
            with pytest.raises(DBAPIError, match="append-only"):
                await session.execute(text(statement))


# --- Catalog ----------------------------------------------------------------


async def test_catalog_lists_only_live_features_but_council_sees_both(
    api: AsyncClient, session_maker: async_sessionmaker[AsyncSession]
) -> None:
    async def shipped() -> set[str]:
        return {c["slug"] for c in await _public(api, "capabilities", limit=200)}

    async def council() -> dict[str, str]:
        async with session_maker() as session:
            return {c.slug: c.state for c in await load_live_capabilities(session)}

    async def total() -> int:
        return (await api.get(f"{PUBLIC}/leaderboard")).json()["total_capabilities"]

    seeded = await total()
    rid = (await _mint(api)).json()["receipt_id"]
    assert SLUG not in await shipped()
    assert await total() == seeded
    assert (await council())[SLUG] == "confirmed"
    everything = await _public(api, "capabilities", include_unshipped="true", limit=200)
    entry = next(c for c in everything if c["slug"] == SLUG)
    assert (entry["state_label"], entry["shipped_at"]) == (
        "Improvement confirmed",
        None,
    )
    assert entry["created_by"] == "operator"

    await _update(api, rid, 1, private_merge_attestation_sha=MERGE)
    assert SLUG not in await shipped()
    assert (await council())[SLUG] == "merged"
    await _update(api, rid, 2, shipped_at=SHIPPED)
    assert SLUG in await shipped()
    assert await total() == seeded + 1
    await _update(api, rid, 3, shipped_at=None)
    assert SLUG not in await shipped()

    # The manual catalog tool cannot get around the receipt's log.
    by_hand = await api.post(
        f"{ADMIN}/capabilities",
        headers=ADMIN_HEADERS,
        json={
            "slug": SLUG,
            "title": "Feature",
            "summary": "Summary.",
            "blog_post_url": BLOG,
            "track": "agent",
            "shipped_at": SHIPPED,
        },
    )
    assert by_hand.status_code == 409


async def test_unshipped_receipt_leaves_a_live_entry_alone(api: AsyncClient) -> None:
    seeded = (await _public(api, "capabilities", track="agent"))[0]
    minted = await _mint(api, feature_slug=seeded["slug"], feature_title="Other")
    assert minted.status_code == 201
    after = await _public(api, "capabilities", track="agent")
    assert seeded in after


@pytest.mark.parametrize("merged", [False, True])
async def test_revoking_frees_only_features_the_product_lacks(
    api: AsyncClient, merged: bool
) -> None:
    extra = {"private_merge_attestation_sha": MERGE} if merged else {}
    rid = (await _mint(api, **extra)).json()["receipt_id"]
    await _revoke(api, rid)
    catalog = await _public(api, "capabilities", include_unshipped="true", limit=200)
    assert (SLUG in {c["slug"] for c in catalog}) is merged


# --- Responsible disclosure -------------------------------------------------


async def test_unmerged_security_receipt_is_withheld_in_public(
    api: AsyncClient, session_maker: async_sessionmaker[AsyncSession]
) -> None:
    secret = "relay-nonce-bypass"
    advisory = "https://github.com/ditto-assistant/mac-runner/security/advisories/G-1"
    minted = await _mint(
        api,
        track="mac_runner_security",
        feature_slug=secret,
        feature_title="Relay nonce bypass",
        feature_summary="How the bypass works.",
        blog_post_url=advisory,
        reason="Confirmed relay nonce bypass report",
    )
    assert minted.status_code == 201, minted.text
    rid = minted.json()["receipt_id"]

    async def public_text() -> str:
        return str(
            [
                await _public(api, "receipts"),
                await _public(api, "receipt-audit"),
                await _public(api, "capabilities", include_unshipped="true", limit=200),
            ]
        ).lower()

    hidden = await public_text()
    assert "nonce" not in hidden
    assert advisory.lower() not in hidden
    assert (await _public(api, "receipts"))[0]["redacted_for_responsible_disclosure"]
    async with session_maker() as session:
        judged = await load_live_capabilities(session)
    assert secret not in {c.slug for c in judged}

    merged = await _update(api, rid, 1, private_merge_attestation_sha=MERGE)
    assert merged.status_code == 200, merged.text
    assert "relay nonce bypass" in await public_text()
