"""Build-bounty publication and the public board (issue #2942, P1)."""

from __future__ import annotations

import re

import pytest
from fastapi.routing import iter_route_contexts
from sqlalchemy import func, select

from ditto.api_server import create_api_server
from ditto.db.models import Bounty, BountyEvent, BountyRevision, BountyRound, BountySlot
from ditto.tests.api_server.conftest import make_api_server_config
from ditto.tests.api_server.endpoints.test_admin_artifact_release_settings import (
    _HEADERS as _ADMIN_TOKEN,
)
from ditto.tests.api_server.endpoints.test_admin_artifact_release_settings import (
    _install,
)

pytestmark = pytest.mark.asyncio
_ACTOR = "operator-fixture@example.com"
_REVIEWER = "reviewer-private@example.com"
_HEADERS = {**_ADMIN_TOKEN, "X-Admin-Actor": _ACTOR}
_REPO = "ditto-assistant/ditto-subnet"
TERMS = {
    "title": "TEST FIXTURE bounty",
    "scope": "Fixture scope. Not real work.",
    "public_interfaces": "Fixture interface.",
    "acceptance_evidence": "Fixture tests pass.",
    "dependencies": ["ditto-assistant/ditto-subnet#2889"],
    "reviewer_login": "reviewer-fixture",
    "entry_fee_alpha_rao": 2_000_000_000,
    "reward_pool_alpha_rao": 100_000_000_000,
    "funding_mode": "rehearsal",
    "fee_escrow_coldkey": "5FHneW46xGXgs5mUiveU4sbTyGBzmstUspZC92UhjJM694ty",
    "fee_escrow_hotkey": "5GrwvaEF5zXb26Fz9rcQpDWS57CtERHpNehXCPcNoHGKutQY",
}


def _request(*, issue=2942, expected=0, terms=None, **extra):
    return {
        "repo": _REPO,
        "issue": issue,
        "expected_revision": expected,
        "terms": {**TERMS, **(terms or {})},
        "reviewer_actor": _REVIEWER,
        "reason": "publish a test-only fixture bounty",
        **extra,
    }


async def preview(client, **kwargs):
    body = _request(**kwargs)
    for key in ("reviewer_actor", "reason"):
        body.pop(key)
    response = await client.post(
        "/api/v1/admin/bounties/preview", headers=_HEADERS, json=body
    )
    assert response.status_code == 200, response.text
    return response.json()


async def publish(client, **kwargs):
    phrase = (await preview(client, **kwargs))["confirmation"]
    return await client.post(
        "/api/v1/admin/bounties/revisions",
        headers=_HEADERS,
        json=_request(**kwargs, confirmation=phrase),
    )


async def counts(maker) -> dict[str, int]:
    async with maker() as session:
        return {
            model.__tablename__: int(
                await session.scalar(select(func.count()).select_from(model))
            )
            for model in (Bounty, BountyRevision, BountyRound, BountySlot, BountyEvent)
        }


@pytest.mark.parametrize(
    "terms,refusal",
    [
        ({"entry_fee_alpha_rao": 0}, "entry fee must be a positive alpha amount"),
        ({"funding_mode": "live"}, "live funding needs separate operator approval"),
    ],
)
async def test_incomplete_terms_are_refused_by_preview_and_publish(
    app, client, session_maker, terms, refusal
):
    _install(app, session_maker)
    shown = await preview(client, terms=terms)
    assert any(refusal in item for item in shown["refusals"]), shown
    refused = await client.post(
        "/api/v1/admin/bounties/revisions",
        headers=_HEADERS,
        json=_request(terms=terms, confirmation=shown["confirmation"]),
    )
    assert refused.status_code == 409, refused.text
    assert refusal in refused.json()["message"]
    assert set((await counts(session_maker)).values()) == {0}


@pytest.mark.parametrize(
    "phrase",
    [
        f"PUBLISH BOUNTY {_REPO}#2942 REVISION 2 {{digest}}",
    ],
)
async def test_publication_needs_the_exact_confirmation(
    app, client, session_maker, phrase
):
    _install(app, session_maker)
    digest = (await preview(client))["spec_digest"]
    refused = await client.post(
        "/api/v1/admin/bounties/revisions",
        headers=_HEADERS,
        json=_request(confirmation=phrase.replace("{digest}", digest)),
    )
    assert refused.status_code == 409, refused.text
    assert "confirmation" in refused.json()["message"]
    assert set((await counts(session_maker)).values()) == {0}


async def test_public_reads_page_cache_and_hide_private_operator_fields(
    app, client, session_maker
):
    _install(app, session_maker)
    for issue in (101, 102, 103):
        assert (await publish(client, issue=issue)).status_code == 200
    first = await client.get("/api/v1/public/bounties", params={"limit": 2})
    rest = await client.get("/api/v1/public/bounties", params={"limit": 2, "offset": 2})
    assert first.headers["cache-control"].startswith("public, max-age=")
    assert first.json()["total"] == rest.json()["total"] == 3
    issues = [item["issue"] for item in first.json()["items"] + rest.json()["items"]]
    assert sorted(issues) == [101, 102, 103] and len(first.json()["items"]) == 2
    # One issue's bounty is found without paging.
    one = await client.get(
        "/api/v1/public/bounties", params={"repo": _REPO, "issue": 102}
    )
    assert [item["issue"] for item in one.json()["items"]] == [102]
    assert one.json()["total"] == 1
    other = await client.get(
        "/api/v1/public/bounties", params={"repo": "ditto-assistant/other"}
    )
    assert other.json() == {"items": [], "total": 0, "limit": 50, "offset": 0}
    for params in ({"repo": "Ditto-Assistant/ditto-subnet"}, {"issue": 0}):
        bad = await client.get("/api/v1/public/bounties", params=params)
        assert bad.status_code == 422, bad.text
    detail = await client.get(
        f"/api/v1/public/bounties/{first.json()['items'][0]['bounty_id']}"
    )
    assert detail.headers["cache-control"].startswith("public, max-age=")
    for response in (first, rest, detail):
        # Operator identities and publication reasons stay private.
        assert _REVIEWER not in response.text
        assert _ACTOR not in response.text
        assert "publish a test-only fixture bounty" not in response.text


_ADMIN_PREFIX = "/api/v1/admin/bounties"
# Admin POSTs that write nothing: the preview only computes a digest.
_ADMIN_READS = frozenset({f"{_ADMIN_PREFIX}/preview"})
# Path parameters take a fixed id: parametrized ids must match across workers.
_PATH_ID = "00000000-0000-4000-8000-000000000000"


def _admin_writes() -> list[tuple[str, str]]:
    """Every write route under the bounty admin prefix, read from the app."""
    app = create_api_server(make_api_server_config())
    return sorted(
        (method, route.path)
        for route in iter_route_contexts(app.routes)
        if route.path is not None
        and route.path.startswith(_ADMIN_PREFIX)
        and route.path not in _ADMIN_READS
        for method in (route.methods or set()) - {"GET", "HEAD", "OPTIONS"}
    )


ADMIN_WRITES = _admin_writes()


async def bounty_rows(maker) -> dict[str, int]:
    """Row counts of every bounty table."""
    async with maker() as session:
        return {
            table.name: int(
                await session.scalar(select(func.count()).select_from(table))
            )
            for table in Bounty.metadata.tables.values()
            if table.name.startswith("bount")
        }


@pytest.mark.parametrize(("method", "path"), ADMIN_WRITES)
async def test_every_admin_write_needs_the_token_and_a_named_actor(
    app, client, session_maker, method, path
):
    _install(app, session_maker)
    assert (await publish(client)).status_code == 200
    before = await bounty_rows(session_maker)
    url = re.sub(r"\{[a-z_]+\}", _PATH_ID, path)
    # The token and actor are checked before the body is validated, so an
    # empty body reaches them, and nothing else may answer first.
    anonymous = await client.request(method, url, json={})
    assert anonymous.status_code == 401, anonymous.text
    unnamed = await client.request(method, url, headers=_ADMIN_TOKEN, json={})
    assert unnamed.status_code == 403, unnamed.text
    forged = await client.request(
        method,
        url,
        headers={**_HEADERS, "X-Backroom-Operator-Proof": "1700000000:" + "00" * 32},
        json={},
    )
    assert forged.status_code == 403, forged.text
    assert await bounty_rows(session_maker) == before
