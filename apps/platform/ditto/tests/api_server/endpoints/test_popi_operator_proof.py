"""Backroom's operator proof on PoPI writes."""

from __future__ import annotations

import json
import logging
import time
from collections.abc import AsyncIterator, Callable
from dataclasses import replace
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.routing import APIRoute
from httpx import AsyncClient, Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ditto.api_server.dependencies import get_session
from ditto.api_server.endpoints import admin_popi
from ditto.db.models import PopiReceipt, PopiReceiptAudit, WatcherEvent
from ditto.tests.api_server.endpoints.conftest import sign_operator_proof

ADMIN_TOKEN = "test-popi-admin-token-at-least-32-chars"
SECRET = "synthetic-popi-proof-secret-for-unit-tests"
ADMIN = "/api/v1/admin/popi"
SIGNED_IN = "signed-in@heyditto.ai"
CLAIMED = "someone-else@heyditto.ai"
SLUG = "feature-one"

Headers = Callable[[str, bytes], dict[str, str]]


@pytest.fixture
def api(
    app: FastAPI,
    client: AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncClient:
    app.state.config = replace(app.state.config, admin_api_token=ADMIN_TOKEN)
    app.state.session_maker = session_maker
    monkeypatch.setenv("BACKROOM_PLATFORM_OPERATOR_PROOF_SECRET", SECRET)

    async def _session() -> AsyncIterator[AsyncSession]:
        async with session_maker() as session:
            yield session

    app.dependency_overrides[get_session] = _session
    return client


def _proof(path: str, body: bytes, **changes: Any) -> dict[str, str]:
    signed: dict[str, Any] = {
        "secret": SECRET,
        "actor": SIGNED_IN,
        "method": "POST",
        "path": path,
        "body": body,
    }
    return {
        "X-Admin-Actor": SIGNED_IN,
        "X-Backroom-Operator-Proof": sign_operator_proof(**(signed | changes)),
    }


async def _send(
    api: AsyncClient, path: str, body: dict[str, Any], headers: Headers = _proof
) -> Response:
    raw = json.dumps(body).encode()
    return await api.post(
        path,
        content=raw,
        headers={
            "Authorization": f"Bearer {ADMIN_TOKEN}",
            "Content-Type": "application/json",
            **headers(path, raw),
        },
    )


def _mint_body(slug: str = SLUG) -> dict[str, Any]:
    return {
        "track": "agent",
        "miner_coldkey": "ck",
        "miner_hotkey": "hk",
        "submission_id": "sub-one",
        "source_sha256": "a" * 64,
        "feature_slug": slug,
        "feature_title": "Feature",
        "feature_summary": "Summary.",
        "impact_tier": "T1",
        "council_verdict": {"consensus": "human_override", "votes": []},
        "impact_override_reason": "Owner approved this one",
        "impact_override_confirmation": f"OVERRIDE POPI IMPACT {slug}",
        "actor": CLAIMED,
        "confirmation": f"MINT POPI RECEIPT {slug}",
    }


def _update_body(receipt_id: str, version: int = 1) -> dict[str, Any]:
    return {
        "expected_version": version,
        "blog_post_url": "https://heyditto.ai/blog/feature-one",
        "reason": "The write-up is public",
        "actor": CLAIMED,
        "confirmation": f"UPDATE POPI RECEIPT {receipt_id}",
    }


def _revoke_body(receipt_id: str) -> dict[str, Any]:
    return {
        "reason": "Credited to the wrong miner",
        "actor": CLAIMED,
        "confirmation": f"REVOKE POPI RECEIPT {receipt_id}",
    }


async def _log(
    session_maker: async_sessionmaker[AsyncSession],
) -> list[tuple[str, str, str | None]]:
    async with session_maker() as session:
        rows = await session.scalars(
            select(PopiReceiptAudit).order_by(PopiReceiptAudit.id)
        )
        return [(r.action, r.operator, r.operator_proof) for r in rows]


async def test_the_log_names_the_verified_operator_not_the_request(
    api: AsyncClient, session_maker: async_sessionmaker[AsyncSession]
) -> None:
    minted = await _send(api, f"{ADMIN}/receipts", _mint_body())
    assert minted.status_code == 201, minted.text
    rid = minted.json()["receipt_id"]
    assert minted.json()["minted_by"] == SIGNED_IN
    updated = await _send(api, f"{ADMIN}/receipts/{rid}/update", _update_body(rid))
    assert updated.status_code == 200, updated.text
    revoked = await _send(api, f"{ADMIN}/receipts/{rid}/revoke", _revoke_body(rid))
    assert revoked.status_code == 200, revoked.text
    assert await _log(session_maker) == [
        ("mint", SIGNED_IN, "verified"),
        ("update", SIGNED_IN, "verified"),
        ("revoke", SIGNED_IN, "verified"),
    ]
    public = await api.get("/api/v1/public/popi/receipt-audit")
    assert SIGNED_IN not in public.text
    assert {e["operator_proof"] for e in public.json()["items"]} == {None}


def _none(_path: str, _body: bytes) -> dict[str, str]:
    return {"X-Admin-Actor": SIGNED_IN}


BAD_PROOFS: dict[str, tuple[Headers, str]] = {
    "missing": (_none, "missing"),
    "malformed": (
        lambda path, body: _none(path, body) | {"X-Backroom-Operator-Proof": "yes"},
        "invalid",
    ),
    "forged": (lambda path, body: _proof(path, body, secret="x" * 40), "invalid"),
    "expired": (
        lambda path, body: _proof(path, body, timestamp=int(time.time()) - 301),
        "invalid",
    ),
    "from the future": (
        # Well past the 300 s limit: every second until the check runs brings a
        # future proof closer to valid.
        lambda path, body: _proof(path, body, timestamp=int(time.time()) + 600),
        "invalid",
    ),
    "for another operator": (
        lambda path, body: _proof(path, body, actor=CLAIMED),
        "invalid",
    ),
    "for another action": (
        lambda path, body: _proof(path.replace("/update", "/revoke"), body),
        "invalid",
    ),
    "for another receipt": (
        lambda _path, body: _proof(f"{ADMIN}/receipts/{'0' * 32}/update", body),
        "invalid",
    ),
    "for another method": (
        lambda path, body: _proof(path, body, method="PUT"),
        "invalid",
    ),
    "for another body": (lambda path, body: _proof(path, body + b" "), "invalid"),
}


@pytest.mark.parametrize("case", BAD_PROOFS)
async def test_a_bad_proof_never_counts_as_verified(
    api: AsyncClient, session_maker: async_sessionmaker[AsyncSession], case: str
) -> None:
    rid = (await _send(api, f"{ADMIN}/receipts", _mint_body())).json()["receipt_id"]
    headers, outcome = BAD_PROOFS[case]
    resp = await _send(
        api, f"{ADMIN}/receipts/{rid}/update", _update_body(rid), headers
    )
    assert resp.status_code == 200, resp.text
    assert (await _log(session_maker))[-1] == ("update", CLAIMED, outcome)


async def test_a_platform_without_the_secret_says_so(
    api: AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("BACKROOM_PLATFORM_OPERATOR_PROOF_SECRET")
    assert (await _send(api, f"{ADMIN}/receipts", _mint_body())).status_code == 201
    assert await _log(session_maker) == [("mint", CLAIMED, "unavailable")]


async def test_a_replayed_request_changes_nothing(
    api: AsyncClient, session_maker: async_sessionmaker[AsyncSession]
) -> None:
    """A captured request is still valid for five minutes, but each one is spent."""
    sent: dict[str, dict[str, str]] = {}

    def once(path: str, body: bytes) -> dict[str, str]:
        return sent.setdefault(path, _proof(path, body))

    mint = f"{ADMIN}/receipts"
    rid = (await _send(api, mint, _mint_body(), once)).json()["receipt_id"]
    update, revoke = f"{mint}/{rid}/update", f"{mint}/{rid}/revoke"
    calls = [
        (mint, _mint_body()),
        (update, _update_body(rid)),
        (revoke, _revoke_body(rid)),
    ]
    for path, body in calls[1:]:
        assert (await _send(api, path, body, once)).status_code == 200
    before = await _log(session_maker)
    for path, body in calls:
        assert (await _send(api, path, body, once)).status_code == 409
    assert await _log(session_maker) == before
    async with session_maker() as session:
        [receipt] = await session.scalars(select(PopiReceipt))
        assert receipt.version == 3


async def test_other_popi_writes_use_the_verified_operator_too(
    api: AsyncClient, caplog: pytest.LogCaptureFixture
) -> None:
    body = {
        "slug": SLUG,
        "title": "Feature",
        "summary": "Summary.",
        "blog_post_url": "https://heyditto.ai/blog/feature-one",
        "track": "agent",
        "shipped_at": "2026-12-01T00:00:00Z",
        "actor": CLAIMED,
    }
    with caplog.at_level(logging.INFO, logger="ditto.api_server.operator_proof"):
        signed = await _send(api, f"{ADMIN}/capabilities", body)
        await _send(api, f"{ADMIN}/capabilities", body, _none)
    assert signed.json()["created_by"] == SIGNED_IN
    logged = [r.getMessage() for r in caplog.records]
    assert any(
        f"operator proof verified for POST {ADMIN}/capabilities" in m for m in logged
    )
    assert any(
        f"operator proof missing for POST {ADMIN}/capabilities" in m for m in logged
    )
    assert not any(SIGNED_IN in m or CLAIMED in m for m in logged)


@pytest.mark.parametrize(
    ("secret", "outcome"), [(SECRET, "verified"), ("x" * 40, "invalid")]
)
async def test_status_checks_the_proof_without_writing(
    api: AsyncClient, secret: str, outcome: str
) -> None:
    path = f"{ADMIN}/status"
    headers = {"Authorization": f"Bearer {ADMIN_TOKEN}"}
    signed = headers | _proof(path, b"", method="GET", secret=secret)
    assert (await api.get(path, headers=signed)).json()["operator_proof"] == outcome
    unsigned = await api.get(path, headers=headers)
    assert unsigned.json()["operator_proof"] == "missing"


# --- Requiring the proof ----------------------------------------------------


def _set_mode(app: FastAPI, mode: str) -> None:
    app.state.config = replace(app.state.config, popi_operator_proof_mode=mode)


async def _alerts(
    session_maker: async_sessionmaker[AsyncSession],
) -> list[tuple[str, str, bool]]:
    async with session_maker() as session:
        rows = await session.scalars(select(WatcherEvent).order_by(WatcherEvent.seq))
        return [
            (r.details["route"], r.details["outcome"], r.details["refused"])
            for r in rows
            if r.details is not None
        ]


@pytest.mark.parametrize("case", BAD_PROOFS)
async def test_require_refuses_every_bad_proof(
    app: FastAPI,
    api: AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
    case: str,
) -> None:
    _set_mode(app, "require")
    rid = (await _send(api, f"{ADMIN}/receipts", _mint_body())).json()["receipt_id"]
    before = await _log(session_maker)
    headers, outcome = BAD_PROOFS[case]
    resp = await _send(
        api, f"{ADMIN}/receipts/{rid}/update", _update_body(rid), headers
    )
    assert resp.status_code == 403, resp.text
    assert await _log(session_maker) == before
    [(route, seen, refused)] = await _alerts(session_maker)
    assert route == f"{ADMIN}/receipts/{{receipt_id}}/update"
    assert (seen, refused) == (outcome, True)


WRITES = [
    ("PUT", "/settings"),
    ("PUT", "/infra-costs"),
    ("POST", "/receipts"),
    ("POST", "/receipts/11111111-2222-4333-8444-555555555555/update"),
    ("POST", "/receipts/11111111-2222-4333-8444-555555555555/revoke"),
    ("POST", "/impact"),
    ("POST", "/capabilities"),
    ("POST", "/evaluations"),
    ("POST", "/evaluations/11111111-2222-4333-8444-555555555555/retry"),
    ("POST", "/evaluations/11111111-2222-4333-8444-555555555555/reward-decision"),
]


def test_the_list_above_has_every_popi_write() -> None:
    routes = {
        (method, route.path)
        for route in admin_popi.router.routes
        if isinstance(route, APIRoute)
        for method in route.methods or ()
        if method != "GET"
    }
    assert len(routes) == len(WRITES)


@pytest.mark.parametrize(("method", "path"), WRITES)
async def test_require_covers_every_write_including_revoke(
    app: FastAPI,
    api: AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
    method: str,
    path: str,
) -> None:
    _set_mode(app, "require")
    refused = await api.request(
        method,
        ADMIN + path,
        json={},
        headers={"Authorization": f"Bearer {ADMIN_TOKEN}"},
    )
    assert refused.status_code == 403, refused.text
    assert [a[1:] for a in await _alerts(session_maker)] == [("missing", True)]


async def test_a_request_without_the_admin_token_raises_no_alert(
    api: AsyncClient, session_maker: async_sessionmaker[AsyncSession]
) -> None:
    resp = await api.post(f"{ADMIN}/receipts", json=_mint_body())
    assert resp.status_code == 401
    assert await _alerts(session_maker) == []


async def test_a_lost_secret_refuses_writes_and_shows_in_status(
    app: FastAPI, api: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _set_mode(app, "require")
    monkeypatch.delenv("BACKROOM_PLATFORM_OPERATOR_PROOF_SECRET")
    assert (await _send(api, f"{ADMIN}/receipts", _mint_body())).status_code == 503
    # Reads keep working, so an operator can see what is wrong.
    status = await api.get(
        f"{ADMIN}/status",
        headers={"Authorization": f"Bearer {ADMIN_TOKEN}"}
        | _proof(f"{ADMIN}/status", b"", method="GET"),
    )
    assert status.json()["operator_proof"] == "unavailable"
    assert status.json()["operator_proof_mode"] == "require"
    assert status.json()["unverified_writes_7d"] == {
        "missing": 0,
        "invalid": 0,
        "unavailable": 1,
    }


async def test_record_mode_accepts_and_alerts_and_verified_writes_do_not(
    api: AsyncClient, session_maker: async_sessionmaker[AsyncSession]
) -> None:
    assert (await _send(api, f"{ADMIN}/receipts", _mint_body())).status_code == 201
    assert await _alerts(session_maker) == []
    other = _mint_body("feature-two")
    assert (await _send(api, f"{ADMIN}/receipts", other, _none)).status_code == 201
    assert [a[1:] for a in await _alerts(session_maker)] == [("missing", False)]
    async with session_maker() as session:
        [event] = await session.scalars(select(WatcherEvent))
        assert SIGNED_IN not in str(vars(event))
        assert CLAIMED not in str(vars(event))


async def test_alerts_are_capped_but_refusals_are_not(
    app: FastAPI,
    api: AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("ditto.api_server.popi_operator_proof._MAX_ALERTS_PER_DAY", 2)
    _set_mode(app, "require")
    for _ in range(4):
        resp = await _send(api, f"{ADMIN}/receipts", _mint_body(), _none)
        assert resp.status_code == 403
    assert len(await _alerts(session_maker)) == 2
