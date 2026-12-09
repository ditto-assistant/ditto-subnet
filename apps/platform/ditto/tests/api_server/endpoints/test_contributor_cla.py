"""Versioned consent, real signatures, immutable storage and upload rollout."""

from __future__ import annotations

import asyncio
import hashlib
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import bittensor
import pytest
from sqlalchemy import event, func, select, text
from sqlalchemy.exc import DBAPIError

from ditto.api_models.contributor_identity import cla_message
from ditto.api_models.http_errors import HttpErrorEnvelope
from ditto.api_server.cla import evaluate_cla_gate, record_shadow_upload
from ditto.chain import ChainConnectionError, ExtrinsicNotFoundError
from ditto.chain.models import BlockInfo
from ditto.db.models import (
    Agent,
    AgentStatus,
    ClaSignature,
)
from ditto.db.queries.contributor_identity import current_cla_version
from ditto.tests.api_server.conftest import fake_registration
from ditto.tests.api_server.endpoints.test_admin_artifact_release_settings import (
    _HEADERS as _ADMIN_TOKEN,
)
from ditto.tests.api_server.endpoints.test_admin_artifact_release_settings import (
    _install,
)
from ditto.tests.api_server.endpoints.test_upload import (
    _signed_request_body,
)

pytestmark = pytest.mark.asyncio
FIXTURE = "TEST FIXTURE ONLY. NOT A LEGAL AGREEMENT.\nplaceholder version {version}\n"
# Backroom names its live operator in a header; audit rows record that actor.
_HEADERS = {**_ADMIN_TOKEN, "X-Admin-Actor": "operator-fixture"}


async def test_missing_policy_seed_cannot_silently_disable_consent(session_maker):
    async with session_maker() as session, session.begin():
        await session.execute(
            text(
                "ALTER TABLE cla_settings_revisions DISABLE TRIGGER "
                "cla_settings_revisions_no_truncate"
            )
        )
        await session.execute(text("TRUNCATE cla_settings_revisions"))
        await session.execute(
            text(
                "ALTER TABLE cla_settings_revisions ENABLE TRIGGER "
                "cla_settings_revisions_no_truncate"
            )
        )
        with pytest.raises(RuntimeError, match="migration seed is missing"):
            await evaluate_cla_gate(session, netuid=118, hotkey="fixture")


@pytest.mark.parametrize("suffix", ["/text"])
async def test_unpublished_document_returns_documented_json_error(
    app, client, session_maker, suffix
):
    setup(app, session_maker)
    response = await client.get(f"/api/v1/public/cla/versions/999{suffix}")
    assert response.status_code == 404
    assert response.headers["content-type"].startswith("application/json")
    assert HttpErrorEnvelope.model_validate(response.json()).error_code == 3002


@pytest.mark.parametrize("failure", ["owner_missing", "finalized_missing", "rpc"])
async def test_owner_absence_and_chain_unavailability_are_distinct(
    app, client, session_maker, failure
):
    setup(app, session_maker)
    version = await publish(client)
    if failure == "owner_missing":
        app.state.chain.get_coldkey_for_hotkey.side_effect = ExtrinsicNotFoundError(
            "no Owner entry"
        )
        expected = 400
    elif failure == "finalized_missing":
        app.state.chain.get_finalized_block.side_effect = ExtrinsicNotFoundError(
            "finalized chain unavailable"
        )
        expected = 503
    else:
        app.state.chain.get_coldkey_for_hotkey.side_effect = ChainConnectionError(
            "temporary RPC unavailable"
        )
        expected = 503
    alice = bittensor.Keypair.create_from_uri("//Alice")
    response = await client.post("/api/v1/cla/sign", json=signed(alice, version))
    assert response.status_code == expected, response.text
    if expected == 400:
        assert "register ownership" in response.text


def setup(app, maker):
    _install(app, maker)
    owner = bittensor.Keypair.create_from_uri("//Bob").ss58_address
    chain = SimpleNamespace(
        get_finalized_block=AsyncMock(
            return_value=BlockInfo(number=123, hash="0x" + "ab" * 32)
        ),
        get_coldkey_for_hotkey=AsyncMock(return_value=owner),
        get_registered_coldkey=AsyncMock(return_value=owner),
        is_registered=AsyncMock(return_value=True),
        get_hotkey_registration=AsyncMock(
            side_effect=lambda hotkey, netuid, **_: fake_registration(
                hotkey, netuid, owner
            )
        ),
    )
    app.state.chain = chain
    app.state.payment_verifier = SimpleNamespace(verify_payment=AsyncMock())
    return chain


async def publish(client, version=1, *, effective=None):
    content = FIXTURE.format(version=version)
    digest = hashlib.sha256(content.encode()).hexdigest()
    response = await client.post(
        "/api/v1/admin/cla/versions",
        headers=_HEADERS,
        json={
            "version": version,
            "text": content,
            "sha256": digest,
            "effective_at": (effective or datetime.now(UTC)).isoformat(),
            "reason": "publish test-only placeholder fixture",
            "confirmation": f"PUBLISH CLA {version} {digest}",
        },
    )
    assert response.status_code == 200, response.text
    return response.json()


async def policy(client, mode):
    current = (await client.get("/api/v1/admin/cla/settings", headers=_HEADERS)).json()[
        "current"
    ]
    response = await client.post(
        "/api/v1/admin/cla/settings",
        headers=_HEADERS,
        json={
            "expected_revision": current["revision"],
            "mode": mode,
            "reason": "test the staged consent rollout",
            "confirmation": f"SET CLA GATE {mode.upper()}",
        },
    )
    assert response.status_code == 200, response.text
    return response.json()


async def elapse_cla_notice(maker):
    """Backdate every publication past the enforcement notice period.

    Publication time is server-assigned and the history is append-only, so
    tests age it directly instead of waiting a day.
    """
    async with maker() as session, session.begin():
        await session.execute(
            text("ALTER TABLE cla_versions DISABLE TRIGGER cla_versions_immutable")
        )
        await session.execute(
            text(
                "UPDATE cla_versions "
                "SET published_at = published_at - interval '25 hours'"
            )
        )
        await session.execute(
            text("ALTER TABLE cla_versions ENABLE TRIGGER cla_versions_immutable")
        )


def signed(key, version, *, nonce=None, issued=None, signer=None):
    nonce, issued = nonce or uuid4(), issued or datetime.now(UTC)
    payload = cla_message(
        netuid=118,
        cla_version=version["version"],
        cla_sha256=version["sha256"],
        hotkey=key.ss58_address,
        nonce=nonce,
        issued_at=issued,
    )
    return {
        "netuid": 118,
        "hotkey": key.ss58_address,
        "cla_version": version["version"],
        "cla_sha256": version["sha256"],
        "nonce": str(nonce),
        "issued_at": issued.isoformat(),
        "signature": (signer or key).sign(payload).hex(),
    }


async def test_registry_off_default_pinned_bytes_signature_status_and_immutable_history(
    app, client, session_maker
):
    setup(app, session_maker)
    alice = bittensor.Keypair.create_from_uri("//Alice")
    before = await client.get(f"/api/v1/public/cla/status/{alice.ss58_address}")
    assert before.json()["mode"] == "off" and before.json()["current"] is None
    blocked = await client.post(
        "/api/v1/admin/cla/settings",
        headers=_HEADERS,
        json={
            "expected_revision": 0,
            "mode": "enforce",
            "reason": "cannot enforce missing text",
            "confirmation": "SET CLA GATE ENFORCE",
        },
    )
    assert blocked.status_code == 409
    version = await publish(client)
    document = await client.get("/api/v1/public/cla/versions/1/text")
    assert document.content == FIXTURE.format(version=1).encode()
    assert hashlib.sha256(document.content).hexdigest() == version["sha256"]
    # Weak: the same digest names the identity and the gzip representation.
    etag = document.headers["etag"]
    assert etag == f'W/"{version["sha256"]}"'
    strong = etag.removeprefix("W/")
    for validator in (etag, strong, "*", '"unrelated", ' + strong):
        cached = await client.get(
            "/api/v1/public/cla/versions/1/text", headers={"if-none-match": validator}
        )
        assert cached.status_code == 304 and cached.content == b""
        assert cached.headers["etag"] == etag
        assert cached.headers["cache-control"] == document.headers["cache-control"]
        assert cached.headers["x-content-type-options"] == "nosniff"
        assert cached.headers["vary"] == "Accept-Encoding"
    fresh = await client.get(
        "/api/v1/public/cla/versions/1/text", headers={"if-none-match": '"unrelated"'}
    )
    assert fresh.status_code == 200 and fresh.content == document.content
    body = signed(alice, version)
    result = await client.post(
        "/api/v1/cla/sign", json={**body, "future_unknown": "ignored"}
    )
    assert result.status_code == 200, result.text
    assert (
        result.json()["coldkey"]
        == bittensor.Keypair.create_from_uri("//Bob").ss58_address
    )
    assert result.json()["owner_block"] == 123
    replay = await client.post("/api/v1/cla/sign", json=body)
    assert replay.status_code == 200 and replay.json() == result.json()
    async with session_maker() as session:
        unique_constraints = set(
            await session.scalars(
                text(
                    "SELECT conname FROM pg_constraint "
                    "WHERE conrelid = 'cla_signatures'::regclass AND contype = 'u'"
                )
            )
        )
        assert {
            "uq_cla_signatures_nonce",
            "uq_cla_signatures_hotkey_version",
        } <= unique_constraints
    status = (
        await client.get(f"/api/v1/public/cla/status/{alice.ss58_address}")
    ).json()
    assert (
        status["is_current"] is True
        and status["signature"]["signature"] == body["signature"]
    )
    for table in ("cla_signatures", "cla_versions", "cla_settings_revisions"):
        for operation in (
            f"DELETE FROM {table}",
            f"UPDATE {table} SET "
            + ("signature=signature" if table == "cla_signatures" else "reason=reason"),
        ):
            async with session_maker() as session:
                with pytest.raises(DBAPIError):
                    await session.execute(text(operation))
                await session.rollback()
    async with session_maker() as session:
        assert await session.scalar(select(func.count()).select_from(ClaSignature)) == 1


@pytest.mark.parametrize(
    "case,status",
    [
        ("stale", 400),
        ("future", 400),
        ("wrong_signer", 400),
        ("wrong_digest", 409),
        ("wrong_netuid", 400),
    ],
)
async def test_cla_rejects_invalid_proofs(app, client, session_maker, case, status):
    setup(app, session_maker)
    version = await publish(client)
    alice = bittensor.Keypair.create_from_uri("//Alice")
    kwargs = {}
    if case == "stale":
        kwargs["issued"] = datetime.now(UTC) - timedelta(hours=25)
    if case == "future":
        kwargs["issued"] = datetime.now(UTC) + timedelta(minutes=6)
    if case == "wrong_signer":
        kwargs["signer"] = bittensor.Keypair.create_from_uri("//Charlie")
    if case == "wrong_digest":
        version = {**version, "sha256": "cd" * 32}
    body = signed(alice, version, **kwargs)
    if case == "naive":
        body["issued_at"] = datetime.now().isoformat()
    if case == "wrong_netuid":
        body["netuid"] = 119
    result = await client.post("/api/v1/cla/sign", json=body)
    assert result.status_code == status, result.text
    async with session_maker() as session:
        assert await session.scalar(select(func.count()).select_from(ClaSignature)) == 0


@pytest.mark.parametrize(
    "mode,allowed", [("off", True), ("shadow", True), ("enforce", False)]
)
async def test_upload_check_modes_require_current_consent_before_payment(
    app, client, session_maker, mode, allowed
):
    setup(app, session_maker)
    version = await publish(client)
    await elapse_cla_notice(session_maker)
    await policy(client, mode)
    alice = bittensor.Keypair.create_from_uri("//Alice")
    response = await client.post(
        "/api/v1/upload/check", json=_signed_request_body(keypair=alice)
    )
    assert response.status_code == 200, response.text
    assert response.json()["ok"] is allowed
    assert (1106 in response.json()["error_codes"]) is (not allowed)
    async with session_maker() as session:
        decision = await evaluate_cla_gate(
            session, netuid=118, hotkey=alice.ss58_address
        )
        assert ("is required" in decision.message) is (not allowed)
        if allowed:
            assert "Uploads are accepted" in decision.message
    if not allowed:
        assert response.json()["payment_required"] is False
    assert (
        await client.post("/api/v1/cla/sign", json=signed(alice, version))
    ).status_code == 200
    accepted = await client.post(
        "/api/v1/upload/check", json=_signed_request_body(keypair=alice)
    )
    assert accepted.json()["ok"] is True, accepted.text
    if mode == "enforce":
        await policy(client, "off")
    await publish(client, 2)
    if mode == "enforce":
        await elapse_cla_notice(session_maker)
        await policy(client, "enforce")
    outdated = await client.post(
        "/api/v1/upload/check", json=_signed_request_body(keypair=alice)
    )
    assert outdated.json()["ok"] is allowed
    status = (
        await client.get(f"/api/v1/public/cla/status/{alice.ss58_address}")
    ).json()
    assert status["is_current"] is False and status["signature"]["cla_version"] == 1


@pytest.mark.parametrize("mode", ["shadow"])
async def test_policy_change_before_admission_rechecks_consent(
    app, client, session_maker, monkeypatch, mode
):
    from ditto.api_server.endpoints import upload

    setup(app, session_maker)
    await publish(client)
    await elapse_cla_notice(session_maker)
    await policy(client, mode)
    original_lock = upload.lock_identity_writes
    original_gate = upload.evaluate_cla_gate
    observed = []

    async def changing_policy(session, *, namespace, shared=False):
        assert namespace == "cla-policy"
        assert shared is True
        await policy(client, "enforce")
        await original_lock(session, namespace=namespace, shared=shared)

    async def observe_gate(session, *, netuid, hotkey):
        decision = await original_gate(session, netuid=netuid, hotkey=hotkey)
        observed.append(decision.mode)
        return decision

    monkeypatch.setattr(upload, "lock_identity_writes", changing_policy)
    monkeypatch.setattr(upload, "evaluate_cla_gate", observe_gate)
    alice = bittensor.Keypair.create_from_uri("//Alice")
    body = _signed_request_body(keypair=alice)
    body["reserve_submission_slot"] = True
    response = await client.post("/api/v1/upload/check", json=body)
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["error_codes"] == [1106]
    assert result["ok"] is False and result["payment_required"] is False
    assert result["admission_token"] is None
    assert observed == [mode, "enforce"]
    async with session_maker() as session:
        assert (
            await session.scalar(
                text("SELECT count(*) FROM upload_admission_reservations")
            )
            == 0
        )


async def test_an_agreement_that_takes_effect_during_the_coldkey_wait_applies(
    app, client, session_maker, monkeypatch
):
    from ditto.api_server.endpoints import upload
    from ditto.db.queries import submission_settings

    setup(app, session_maker)
    first = await publish(client)
    alice = bittensor.Keypair.create_from_uri("//Alice")
    signature = await client.post("/api/v1/cla/sign", json=signed(alice, first))
    assert signature.status_code == 200, signature.text
    await publish(client, 2, effective=datetime.now(UTC) + timedelta(days=1))
    await elapse_cla_notice(session_maker)
    await policy(client, "enforce")
    original = submission_settings.lock_upload_admission_coldkey

    async def v2_takes_effect_during_the_wait(session, miner_coldkey):
        await original(session, miner_coldkey)
        async with session_maker() as other, other.begin():
            await other.execute(
                text("ALTER TABLE cla_versions DISABLE TRIGGER cla_versions_immutable")
            )
            await other.execute(
                text(
                    "UPDATE cla_versions "
                    "SET effective_at = now() - interval '1 second' "
                    "WHERE version = 2"
                )
            )
            await other.execute(
                text("ALTER TABLE cla_versions ENABLE TRIGGER cla_versions_immutable")
            )

    monkeypatch.setattr(
        submission_settings,
        "lock_upload_admission_coldkey",
        v2_takes_effect_during_the_wait,
    )
    monkeypatch.setattr(
        upload, "lock_upload_admission_coldkey", v2_takes_effect_during_the_wait
    )
    body = _signed_request_body(keypair=alice)
    body["reserve_submission_slot"] = True
    response = await client.post("/api/v1/upload/check", json=body)
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["error_codes"] == [1106] and result["admission_token"] is None
    assert "v2" in result["messages"][0]
    async with session_maker() as session:
        assert (
            await session.scalar(
                text("SELECT count(*) FROM upload_admission_reservations")
            )
            == 0
        )


async def test_future_version_publication_hash_guards_policy_cas_and_adoption(
    app, client, session_maker
):
    setup(app, session_maker)
    alice = bittensor.Keypair.create_from_uri("//Alice")
    bob = bittensor.Keypair.create_from_uri("//Bob")
    first = await publish(client)
    assert (
        await client.post("/api/v1/cla/sign", json=signed(alice, first))
    ).status_code == 200
    await publish(client, 2, effective=datetime.now(UTC) + timedelta(days=1))
    status = (
        await client.get(f"/api/v1/public/cla/status/{alice.ss58_address}")
    ).json()
    assert status["current"]["version"] == 1 and status["is_current"]
    async with session_maker() as session, session.begin():
        for hotkey in (alice.ss58_address, bob.ss58_address):
            session.add(
                Agent(
                    agent_id=uuid4(),
                    miner_hotkey=hotkey,
                    name="fixture",
                    sha256="ab" * 32,
                    status=AgentStatus.SCORED,
                )
            )
        session.add(
            Agent(
                agent_id=uuid4(),
                miner_hotkey=bittensor.Keypair.create_from_uri("//Eve").ss58_address,
                name="banned-only",
                sha256="ab" * 32,
                status=AgentStatus.BANNED,
            )
        )
    await policy(client, "shadow")
    async with session_maker() as session, session.begin():
        decision = await evaluate_cla_gate(session, netuid=118, hotkey=bob.ss58_address)
        await record_shadow_upload(
            session, netuid=118, hotkey=bob.ss58_address, decision=decision
        )
    control = (
        await client.get("/api/v1/admin/cla/settings?history_limit=1", headers=_HEADERS)
    ).json()
    assert (
        control["active_hotkeys"] == 2
        and control["signed_active_hotkeys"] == 1
        and control["unsigned_active_hotkeys"] == 1
    )
    assert control["unsigned_shadow_uploads"] == 1 and control["history_has_more"]
    denied = await client.post(
        "/api/v1/admin/cla/settings",
        headers=_HEADERS,
        json={
            "expected_revision": 0,
            "mode": "enforce",
            "reason": "stale update rejected",
            "confirmation": "SET CLA GATE ENFORCE",
        },
    )
    assert denied.status_code == 409
    bad = await client.post(
        "/api/v1/admin/cla/versions",
        headers=_HEADERS,
        json={
            "version": 3,
            "text": "TEST FIXTURE ONLY",
            "sha256": "ab" * 32,
            "effective_at": datetime.now(UTC).isoformat(),
            "reason": "hash mismatch rejected",
            "confirmation": "PUBLISH CLA 3 " + "ab" * 32,
        },
    )
    assert bad.status_code == 400


async def test_nonexistent_owner_is_rejected_without_uid_registration(
    app, client, session_maker
):
    chain = setup(app, session_maker)
    version = await publish(client)
    zero = bittensor.Keypair(public_key="0x" + "00" * 32, ss58_format=42).ss58_address
    chain.get_coldkey_for_hotkey.return_value = zero
    alice = bittensor.Keypair.create_from_uri("//Alice")
    result = await client.post("/api/v1/cla/sign", json=signed(alice, version))
    assert result.status_code == 400, result.text
    assert "Owner(hotkey)" in result.json()["message"]
    chain.is_registered.assert_not_awaited()
    chain.get_hotkey_registration.assert_not_awaited()
    assert (
        await client.get(f"/api/v1/public/cla/status/{alice.ss58_address}")
    ).headers["cache-control"] == "no-store"


@pytest.mark.parametrize("same_nonce", [True, False])
async def test_concurrent_signing_records_one_receipt_after_both_prechecks(
    app, client, session_maker, same_nonce
):
    chain = setup(app, session_maker)
    version = await publish(client)
    alice = bittensor.Keypair.create_from_uri("//Alice")
    body = signed(alice, version)
    bodies = [body, body if same_nonce else signed(alice, version)]
    arrivals = 0
    ready = asyncio.Event()

    async def owner(*_args, **_kwargs):
        nonlocal arrivals
        arrivals += 1
        if arrivals == 2:
            ready.set()
        await asyncio.wait_for(ready.wait(), 10)
        return bittensor.Keypair.create_from_uri("//Bob").ss58_address

    chain.get_coldkey_for_hotkey.side_effect = owner
    results = await asyncio.wait_for(
        asyncio.gather(
            *(client.post("/api/v1/cla/sign", json=item) for item in bodies)
        ),
        15,
    )
    assert [result.status_code for result in results] == [200, 200]
    assert results[0].json() == results[1].json()
    async with session_maker() as session:
        assert await session.scalar(select(func.count()).select_from(ClaSignature)) == 1


@pytest.mark.parametrize("hours,accepted", [(23, False), (24, True)])
async def test_enforced_cla_publication_requires_one_day_notice(
    app, client, session_maker, monkeypatch, hours, accepted
):
    from ditto.api_server.endpoints import contributor_cla

    setup(app, session_maker)
    await publish(client)
    await elapse_cla_notice(session_maker)
    await policy(client, "enforce")
    now = datetime.now(UTC)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now.astimezone(tz)

    monkeypatch.setattr(contributor_cla, "datetime", Clock)
    metadata = (await client.get("/api/v1/admin/cla/settings", headers=_HEADERS)).json()
    assert metadata["minimum_enforced_notice_seconds"] == 86400
    assert datetime.fromisoformat(
        metadata["earliest_enforced_effective_at"]
    ) == now + timedelta(hours=24)
    content = FIXTURE.format(version=2)
    digest = hashlib.sha256(content.encode()).hexdigest()
    result = await client.post(
        "/api/v1/admin/cla/versions",
        headers=_HEADERS,
        json={
            "version": 2,
            "text": content,
            "sha256": digest,
            "effective_at": (now + timedelta(hours=hours)).isoformat(),
            "reason": "test notice before enforced agreement changes",
            "confirmation": f"PUBLISH CLA 2 {digest}",
        },
    )
    assert result.status_code == (200 if accepted else 409), result.text
    if not accepted:
        assert "24 hours notice" in result.text
    current = (await client.get("/api/v1/public/cla")).json()
    assert current["current"]["version"] == 1


async def enforce_attempt(client):
    current = (await client.get("/api/v1/admin/cla/settings", headers=_HEADERS)).json()
    return await client.post(
        "/api/v1/admin/cla/settings",
        headers=_HEADERS,
        json={
            "expected_revision": current["current"]["revision"],
            "mode": "enforce",
            "reason": "test the enforcement notice window",
            "confirmation": "SET CLA GATE ENFORCE",
        },
    )


async def test_public_identity_paths_accept_valid_values(app, client, session_maker):
    setup(app, session_maker)
    hotkey = bittensor.Keypair.create_from_uri("//Alice").ss58_address
    for path in (
        f"/api/v1/public/cla/status/{hotkey}",
        f"/api/v1/public/github-link/{hotkey}",
        "/api/v1/public/github-account/9223372036854775807",
    ):
        assert (await client.get(path)).status_code == 200, path
    assert (
        await client.get("/api/v1/public/cla/versions/2147483647")
    ).status_code == 404


async def test_policy_write_gives_up_instead_of_queueing_uploads(
    app, client, session_maker, monkeypatch
):
    from ditto.api_server.endpoints import contributor_cla

    setup(app, session_maker)
    monkeypatch.setattr(contributor_cla, "CLA_POLICY_WRITE_LOCK_TIMEOUT", "100ms")
    async with session_maker() as upload, upload.begin():
        # An in-flight upload holds the policy lock shared.
        await upload.execute(
            text(
                "SELECT pg_advisory_xact_lock_shared(hashtextextended('cla-policy', 0))"
            )
        )
        busy = await client.post(
            "/api/v1/admin/cla/settings",
            headers=_HEADERS,
            json={
                "expected_revision": 0,
                "mode": "shadow",
                "reason": "test a busy policy lock",
                "confirmation": "SET CLA GATE SHADOW",
            },
        )
        assert busy.status_code == 503, busy.text
        assert busy.json()["message"] == contributor_cla.CLA_POLICY_BUSY_MESSAGE
    assert (await policy(client, "shadow"))["mode"] == "shadow"


async def test_off_gate_reads_only_the_policy_and_offers_nothing_to_bind(
    app, client, session_maker
):
    setup(app, session_maker)
    version = await publish(client)
    alice = bittensor.Keypair.create_from_uri("//Alice")
    receipt = await client.post("/api/v1/cla/sign", json=signed(alice, version))
    assert receipt.status_code == 200, receipt.text
    engine = session_maker.kw["bind"].sync_engine
    statements: list[str] = []

    def record(_conn, _cursor, statement, *_args) -> None:
        if "cla_" in statement:
            statements.append(statement)

    event.listen(engine, "before_cursor_execute", record)
    try:
        async with session_maker() as session:
            off = await evaluate_cla_gate(
                session, netuid=118, hotkey=alice.ss58_address
            )
    finally:
        event.remove(engine, "before_cursor_execute", record)
    # Even a signed miner gets no signature to bind while the gate is off.
    assert (off.mode, off.allowed, off.signature_id, off.required_version) == (
        "off",
        True,
        None,
        None,
    )
    assert len(statements) == 1 and "cla_settings_revisions" in statements[0]
    await policy(client, "shadow")
    async with session_maker() as session:
        shadow = await evaluate_cla_gate(session, netuid=118, hotkey=alice.ss58_address)
    assert shadow.signature_id == UUID(receipt.json()["signature_id"])


async def test_the_policy_write_timeout_bounds_only_its_lock(session_maker):
    from ditto.api_server.endpoints import contributor_cla

    show = text("SELECT current_setting('lock_timeout')")
    async with session_maker() as session, session.begin():
        before = await session.scalar(show)
        await contributor_cla.lock_cla_policy_for_write(session)
        # The write after the lock keeps the session's own timeout.
        assert await session.scalar(show) == before
    assert before != contributor_cla.CLA_POLICY_WRITE_LOCK_TIMEOUT


async def test_enforce_without_an_effective_agreement_refuses_uploads(
    app, session_maker, monkeypatch
):
    # No agreement takes effect, so there is nothing to have signed: enforce
    # refuses and points the submitter at the operator.
    setup(app, session_maker)
    enforce = AsyncMock(return_value=SimpleNamespace(mode="enforce"))
    monkeypatch.setattr("ditto.api_server.cla.current_cla_settings", enforce)
    alice = bittensor.Keypair.create_from_uri("//Alice")
    async with session_maker() as session:
        assert await current_cla_version(session) is None
        gate = await evaluate_cla_gate(session, netuid=118, hotkey=alice.ss58_address)
    assert (gate.allowed, gate.signature_id, gate.required_version) == (
        False,
        None,
        None,
    )
    assert "contact the operator" in gate.message
