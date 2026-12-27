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
from httpx import AsyncClient, Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ditto.api_server.dependencies import get_session
from ditto.db.models import PopiReceipt, PopiReceiptAudit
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
        lambda path, body: _proof(path, body, timestamp=int(time.time()) + 301),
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
    # Not refused yet: this step only records what arrives.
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
    assert any("operator proof verified for POST" in m for m in logged)
    assert any("operator proof missing for POST" in m for m in logged)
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
