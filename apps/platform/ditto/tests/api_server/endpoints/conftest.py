"""Shared operator-proof test hook for bounty and contribution endpoint tests."""

from __future__ import annotations

import hashlib
import hmac
import os
import time
from collections.abc import AsyncIterator, Iterator

import httpx
import pytest
from fastapi import FastAPI

BOUNTY_TEST_OPERATOR_PROOF_SECRET = "synthetic-bounty-proof-secret-for-unit-tests-only"


_PROOF_TEST_FILES = ("test_bount", "test_popi_contribution")
_PROOF_PATHS = ("/api/v1/admin/bounties", "/api/v1/admin/popi/contributions")


def sign_operator_proof(
    *,
    secret: str,
    actor: str,
    method: str,
    path: str,
    body: bytes,
    timestamp: int | None = None,
) -> str:
    ts = str(int(time.time()) if timestamp is None else timestamp)
    digest = hashlib.sha256(body).hexdigest()
    msg = "\n".join((ts, actor.strip().lower(), method.upper(), path, digest))
    sig = hmac.new(secret.encode(), msg.encode(), hashlib.sha256).hexdigest()
    return f"{ts}:{sig}"


@pytest.fixture(autouse=True)
def _bounty_operator_proof_env(
    request: pytest.FixtureRequest,
) -> Iterator[None]:
    if not request.path.name.startswith(_PROOF_TEST_FILES):
        yield
        return
    prev = os.environ.get("BACKROOM_PLATFORM_OPERATOR_PROOF_SECRET")
    os.environ["BACKROOM_PLATFORM_OPERATOR_PROOF_SECRET"] = (
        BOUNTY_TEST_OPERATOR_PROOF_SECRET
    )
    try:
        yield
    finally:
        if prev is None:
            os.environ.pop("BACKROOM_PLATFORM_OPERATOR_PROOF_SECRET", None)
        else:
            os.environ["BACKROOM_PLATFORM_OPERATOR_PROOF_SECRET"] = prev


@pytest.fixture
async def client(
    app: FastAPI, request: pytest.FixtureRequest
) -> AsyncIterator[httpx.AsyncClient]:
    """Attach Backroom operator proofs to admin writes in the files that need them."""
    is_bounty_test = request.path.name.startswith(_PROOF_TEST_FILES)

    async def _attach_bounty_proof(req: httpx.Request) -> None:
        if not is_bounty_test:
            return
        if req.method.upper() == "GET":
            return
        if not req.url.path.startswith(_PROOF_PATHS):
            return
        if "x-backroom-operator-proof" in req.headers:
            return
        actor = req.headers.get("x-admin-actor")
        secret = os.environ.get("BACKROOM_PLATFORM_OPERATOR_PROOF_SECRET", "")
        if not actor or len(secret) < 32:
            return
        body = await req.aread()
        req.headers["X-Backroom-Operator-Proof"] = sign_operator_proof(
            secret=secret,
            actor=actor,
            method=req.method,
            path=req.url.path,
            body=body,
        )

    event_hooks = {"request": [_attach_bounty_proof]} if is_bounty_test else None
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, raise_app_exceptions=False),
        base_url="http://test",
        event_hooks=event_hooks,
    ) as c:
        yield c
