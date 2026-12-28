"""An operator-granted credit pays for a real upload, whatever the fee is now."""

from __future__ import annotations

import asyncio
import time
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import bittensor
import httpx
import pytest
from sqlalchemy import select, update

from ditto.api_models.readmission import readmission_signature_payload
from ditto.api_server.dependencies import get_chain_client, get_payment_verifier
from ditto.api_server.endpoints.upload import ERROR_CODE_UPLOAD_CREDIT_AVAILABLE
from ditto.api_server.middleware.error_envelope import (
    ERROR_CODE_PAYMENT_RECOVERY_EXPIRED,
    ERROR_CODE_PAYMENT_REPLAYED,
)
from ditto.api_server.upload_credits import upload_credits_payload
from ditto.chain import HotkeyRegistration
from ditto.chain.errors import ChainConnectionError, ExtrinsicNotFoundError
from ditto.db.models import Agent, AgentStatus, EvaluationPayment, UploadCreditGrant
from ditto.db.queries.submission_settings import effective_submission_settings
from ditto.tests.integration.test_upload_agent_integration import (  # noqa: F401
    _COLDKEY,
    _TAR_BYTES,
    _TAR_SHA,
    _alembic_upgrade_head,
    _build_form,
    _new_block_hash,
    _running_app,
    _truncate_between_tests,
    pytestmark,
)

_TOKEN = "test-admin-token-at-least-32-characters"


@pytest.fixture(autouse=True)
def _clean_database(session_maker) -> None:
    """Uploads obey the CLA policy and open reservations, and other tests on this
    worker leave both behind. ``session_maker`` starts from a reset database."""
    del session_maker


_HEADERS = {"Authorization": f"Bearer {_TOKEN}", "X-Admin-Actor": "operator"}
_OLD_FEE_RAO = 1_000


def _set_owners(chain, owners: dict[str, str]) -> None:
    async def owner(hotkey: str, block_hash: str) -> str:
        assert block_hash == "0xhead"
        if hotkey not in owners:
            raise ExtrinsicNotFoundError("no Owner entry")
        return owners[hotkey]

    async def registration(hotkey: str, netuid: int, **_: object) -> HotkeyRegistration:
        return HotkeyRegistration(
            hotkey=hotkey,
            netuid=netuid,
            uid=1,
            coldkey=owners.get(hotkey, "5StaleCache"),
            snapshot_block=1,
        )

    chain.get_hotkey_registration = AsyncMock(side_effect=registration)
    chain.get_finalized_block = AsyncMock(
        return_value=SimpleNamespace(number=13579, hash="0xhead")
    )
    chain.get_coldkey_for_hotkey = AsyncMock(side_effect=owner)


async def _old_upload(app, hotkey: str) -> UUID:
    """An old upload that paid far less than the current fee."""
    agent_id = uuid4()
    paid_at = datetime.now(UTC) - timedelta(days=150)
    async with app.state.session_maker() as session, session.begin():
        session.add(
            Agent(
                agent_id=agent_id,
                miner_hotkey=hotkey,
                name="old-agent",
                version=1,
                sha256="ab" * 32,
                status=AgentStatus.EVALUATING,
                created_at=paid_at,
            )
        )
        await session.flush()
        session.add(
            EvaluationPayment(
                block_hash=_new_block_hash(77),
                extrinsic_index=3,
                agent_id=agent_id,
                miner_hotkey=hotkey,
                miner_coldkey=_COLDKEY,
                amount_rao=_OLD_FEE_RAO,
                dest_address="5Old",
                timestamp=paid_at,
            )
        )
    return agent_id


async def _credit(client: httpx.AsyncClient, agent_id: UUID) -> str:
    granted = await client.post(
        f"/api/v1/admin/upload-credits/{agent_id}",
        headers=_HEADERS,
        json={
            "reason": "The upload never reached a validator.",
            "actor": "operator@example.com",
            "expected_sha256": "ab" * 32,
            "confirmation": f"CREDIT {agent_id}",
        },
    )
    assert granted.status_code == 200, granted.text
    flags = granted.json()["upload_flags"].split()
    assert flags[0::2] == [
        "--payment-block-hash",
        "--payment-block-number",
        "--payment-extrinsic-index",
    ]
    assert flags[3::2] == ["1", "0"]
    return flags[1]


def _form(keypair: bittensor.Keypair, reference: str, name: str = "new-agent"):
    data, files = _build_form(keypair=keypair, block_hash=reference, name=name)
    return data | {"payment_block_number": 1}, files


def _check_body(data: dict) -> dict:
    return {
        key: data[key]
        for key in (
            "hotkey",
            "sha256",
            "name",
            "signature",
            "signature_timestamp",
            "signature_nonce",
            "payment_block_hash",
            "payment_block_number",
            "payment_extrinsic_index",
        )
    } | {"file_size_bytes": len(_TAR_BYTES)}


def _readmission_commit(
    keypair: bittensor.Keypair, agent_id: UUID, reference: str
) -> dict:
    timestamp, nonce = int(time.time()), uuid4()
    payload = readmission_signature_payload(
        operation="commit",
        hotkey=keypair.ss58_address,
        agent_id=agent_id,
        bench_version=20,
        signature_timestamp=timestamp,
        signature_nonce=nonce,
    )
    return {
        "hotkey": keypair.ss58_address,
        "agent_id": str(agent_id),
        "bench_version": 20,
        "signature": keypair.sign(payload).hex(),
        "signature_timestamp": timestamp,
        "signature_nonce": str(nonce),
        "payment_block_hash": reference,
        "payment_block_number": 1,
        "payment_extrinsic_index": 0,
    }


async def test_a_credit_from_a_cheap_old_upload_pays_the_current_fee():
    miner = bittensor.Keypair.create_from_uri("//Alice")
    async with _running_app(block_hash=_new_block_hash(78)) as app:
        app.state.config = replace(app.state.config, admin_api_token=_TOKEN)
        verifier = await app.dependency_overrides[get_payment_verifier]()
        chain = await app.dependency_overrides[get_chain_client]()
        _set_owners(chain, {miner.ss58_address: _COLDKEY})
        original = await _old_upload(app, miner.ss58_address)
        async with app.state.session_maker() as session:
            settings = await effective_submission_settings(
                session,
                default_payment_address=app.state.config.upload_payment_address,
            )
        assert settings.fee_amount_rao > _OLD_FEE_RAO
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, raise_app_exceptions=False),
            base_url="http://test",
        ) as client:
            reference = await _credit(client, original)

            data, files = _form(miner, reference)
            check = await client.post("/api/v1/upload/check", json=_check_body(data))
            assert check.status_code == 200, check.text
            assert check.json()["ok"] is True
            assert check.json()["payment_required"] is False

            data, files = _form(miner, reference)
            uploaded = await client.post("/api/v1/upload/agent", data=data, files=files)
            assert uploaded.status_code == 200, uploaded.text
            assert uploaded.json()["payment_disposition"] == "credit_consumed"
            new_agent = UUID(uploaded.json()["agent_id"])
            assert new_agent != original

            # One credit, one upload.
            data, files = _form(miner, reference, name="another-agent")
            twice = await client.post("/api/v1/upload/agent", data=data, files=files)
            assert twice.status_code == 402, twice.text

        # No transfer was ever asked for or checked.
        verifier.verify_payment.assert_not_awaited()
        async with app.state.session_maker() as session:
            agent = await session.get(Agent, new_agent)
            assert agent.sha256 == _TAR_SHA and agent.status == AgentStatus.UPLOADED
            credit = (
                await session.scalars(
                    select(EvaluationPayment).where(
                        EvaluationPayment.agent_id == new_agent
                    )
                )
            ).one()
            # The new upload keeps its owner, and no fee is claimed for it.
            assert credit.miner_coldkey == _COLDKEY
            assert (credit.amount_rao, credit.credit_origin) == (0, "operator_grant")
            assert await session.get(UploadCreditGrant, original) is not None


async def test_any_registered_hotkey_of_the_owner_can_spend_it_and_no_other():
    old = bittensor.Keypair.create_from_uri("//Alice")
    new = bittensor.Keypair.create_from_uri("//Bob")
    stranger = bittensor.Keypair.create_from_uri("//Charlie")
    async with _running_app(block_hash=_new_block_hash(80)) as app:
        app.state.config = replace(app.state.config, admin_api_token=_TOKEN)
        chain = await app.dependency_overrides[get_chain_client]()
        owners = {new.ss58_address: _COLDKEY, stranger.ss58_address: "5SomeoneElse"}
        _set_owners(chain, owners)
        original = await _old_upload(app, old.ss58_address)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, raise_app_exceptions=False),
            base_url="http://test",
        ) as client:
            reference = await _credit(client, original)

            async def check(keypair: bittensor.Keypair) -> httpx.Response:
                data, _files = _form(keypair, reference)
                return await client.post("/api/v1/upload/check", json=_check_body(data))

            async def upload(
                keypair: bittensor.Keypair, name: str = "new-agent"
            ) -> httpx.Response:
                data, files = _form(keypair, reference, name=name)
                return await client.post("/api/v1/upload/agent", data=data, files=files)

            # Another owner's hotkey, also the original one if it was sold.
            for keypair in (stranger, old):
                for refused in (await check(keypair), await upload(keypair)):
                    assert refused.status_code == 402, refused.text
                    assert refused.json()["error_code"] == ERROR_CODE_PAYMENT_REPLAYED
            # A chain outage is not an answer about the owner.
            chain.get_coldkey_for_hotkey.side_effect = ChainConnectionError("down")
            assert (await check(new)).status_code == 503
            assert (await upload(new)).status_code == 503
            _set_owners(chain, owners)
            chain.get_finalized_block.side_effect = ExtrinsicNotFoundError("no head")
            assert (await check(new)).status_code == 503

            _set_owners(chain, owners)
            checked = await check(new)
            assert checked.json()["ok"] is True, checked.text
            assert checked.json()["payment_required"] is False
            done = await upload(new)
            assert done.status_code == 200, done.text
            assert done.json()["payment_disposition"] == "credit_consumed"
            # Used once, by any hotkey.
            owners[old.ss58_address] = _COLDKEY
            assert (await upload(old, "again")).status_code == 402
            assert (await upload(new, "again")).status_code == 402
        async with app.state.session_maker() as session:
            agent = await session.get(Agent, UUID(done.json()["agent_id"]))
            assert agent.miner_hotkey == new.ss58_address
            payment = (
                await session.scalars(
                    select(EvaluationPayment).where(
                        EvaluationPayment.agent_id == agent.agent_id
                    )
                )
            ).one()
            assert (payment.miner_hotkey, payment.miner_coldkey) == (
                new.ss58_address,
                _COLDKEY,
            )
            # The record still names the original upload and its hotkey.
            grant = await session.get(UploadCreditGrant, original)
            assert grant.miner_hotkey == old.ss58_address


async def test_a_readmission_and_a_late_upload_cannot_spend_it():
    miner = bittensor.Keypair.create_from_uri("//Alice")
    async with _running_app(block_hash=_new_block_hash(79)) as app:
        app.state.config = replace(app.state.config, admin_api_token=_TOKEN)
        chain = await app.dependency_overrides[get_chain_client]()
        _set_owners(chain, {miner.ss58_address: _COLDKEY})
        original = await _old_upload(app, miner.ss58_address)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, raise_app_exceptions=False),
            base_url="http://test",
        ) as client:
            reference = await _credit(client, original)

            refused = await client.post(
                "/api/v1/readmission/commit",
                json=_readmission_commit(miner, original, reference),
            )
            assert refused.status_code == 409, refused.text
            assert "not spent" in refused.text

            async with app.state.session_maker() as session, session.begin():
                await session.execute(
                    update(EvaluationPayment)
                    .where(EvaluationPayment.credit_origin == "operator_grant")
                    .values(timestamp=datetime.now(UTC) - timedelta(days=91))
                )
            data, files = _form(miner, reference)
            late = await client.post("/api/v1/upload/agent", data=data, files=files)
            assert late.json()["error_code"] == ERROR_CODE_PAYMENT_RECOVERY_EXPIRED
            shown = await client.get(
                f"/api/v1/admin/upload-credits/{original}", headers=_HEADERS
            )
            assert shown.json()["grant"]["state"] == "expired"


def _lookup_body(keypair: bittensor.Keypair, *, age: int = 0, signer=None) -> dict:
    timestamp, nonce = int(time.time()) - age, uuid4()
    payload = upload_credits_payload(
        hotkey=keypair.ss58_address,
        signature_timestamp=timestamp,
        signature_nonce=nonce,
    )
    return {
        "hotkey": keypair.ss58_address,
        "signature": (signer or keypair).sign(payload).hex(),
        "signature_timestamp": timestamp,
        "signature_nonce": str(nonce),
    }


def _unpaid_check(keypair: bittensor.Keypair, **extra: object) -> dict:
    data, _files = _form(keypair, _new_block_hash(1))
    body = _check_body(data)
    for field in ("hash", "number"):
        del body[f"payment_block_{field}"]
    del body["payment_extrinsic_index"]
    return body | {"reserve_submission_slot": True} | extra


async def test_the_lookup_finds_the_owners_credit_and_the_upload_uses_it():
    old = bittensor.Keypair.create_from_uri("//Alice")
    new = bittensor.Keypair.create_from_uri("//Bob")
    stranger = bittensor.Keypair.create_from_uri("//Charlie")
    async with _running_app(block_hash=_new_block_hash(81)) as app:
        app.state.config = replace(app.state.config, admin_api_token=_TOKEN)
        chain = await app.dependency_overrides[get_chain_client]()
        other_coldkey = bittensor.Keypair.create_from_uri("//Dave").ss58_address
        owners = {new.ss58_address: _COLDKEY, stranger.ss58_address: other_coldkey}
        _set_owners(chain, owners)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, raise_app_exceptions=False),
            base_url="http://test",
        ) as client:
            reference = await _credit(client, await _old_upload(app, old.ss58_address))

            async def lookup(body: dict) -> httpx.Response:
                return await client.post("/api/v1/upload/credits", json=body)

            # Only a fresh signature of the hotkey itself reads anything, and an
            # upload signature is not one.
            upload_signature, _files = _form(new, reference)
            for body in (
                _lookup_body(new, signer=stranger),
                _lookup_body(new, age=301),
                {k: upload_signature[k] for k in _lookup_body(new)},
            ):
                refused = await lookup(body)
                assert refused.status_code == 400, refused.text
                assert reference not in refused.text

            for keypair, known in ((stranger, True), (old, False)):
                nothing = await lookup(_lookup_body(keypair))
                assert nothing.json()["credits"] == []
                assert nothing.json()["owner_known"] is known

            # An outage never reads as "no credits".
            chain.get_coldkey_for_hotkey.side_effect = ChainConnectionError("down")
            assert (await lookup(_lookup_body(new))).status_code == 503
            _set_owners(chain, owners)

            found = await lookup(_lookup_body(new))
            assert found.status_code == 200, found.text
            assert found.headers["cache-control"] == "no-store"
            assert found.json()["hotkey_registered"] is True
            (credit,) = found.json()["credits"]
            assert (credit["original_agent_name"], credit["state"]) == (
                "old-agent",
                "unspent",
            )
            assert credit["original_agent_version"] == 1
            assert credit["proof"]["block_hash"] == reference

            data, files = _form(new, reference)
            data |= {f"payment_{key}": value for key, value in credit["proof"].items()}
            done = await client.post("/api/v1/upload/agent", data=data, files=files)
            assert done.json()["payment_disposition"] == "credit_consumed", done.text

            # A lost answer: the same upload again returns the same agent.
            data, files = _form(new, reference)
            again = await client.post("/api/v1/upload/agent", data=data, files=files)
            assert again.json()["agent_id"] == done.json()["agent_id"]

            (credit,) = (await lookup(_lookup_body(new))).json()["credits"]
            assert (credit["state"], credit["proof"]) == ("spent", None)
            assert credit["used_by_agent_name"] == "new-agent"

            data, files = _form(new, reference, name="another")
            used = await client.post("/api/v1/upload/agent", data=data, files=files)
            assert used.json()["error_code"] == ERROR_CODE_PAYMENT_REPLAYED
            assert "already used" in used.json()["message"]
            # Another owner gets one answer, whatever became of the credit.
            for keypair in (stranger, old):
                data, files = _form(keypair, reference)
                for refused in (
                    await client.post("/api/v1/upload/agent", data=data, files=files),
                    await client.post("/api/v1/upload/check", json=_check_body(data)),
                ):
                    assert refused.status_code == 402, refused.text
                    assert "another coldkey" in refused.json()["message"]
            assert "ditto credits" in used.json()["message"]


async def test_no_payment_is_quoted_while_the_owner_has_a_credit():
    miner = bittensor.Keypair.create_from_uri("//Alice")
    async with _running_app(block_hash=_new_block_hash(82)) as app:
        app.state.config = replace(app.state.config, admin_api_token=_TOKEN)
        chain = await app.dependency_overrides[get_chain_client]()
        _set_owners(chain, {miner.ss58_address: _COLDKEY})
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, raise_app_exceptions=False),
            base_url="http://test",
        ) as client:

            async def check(**extra: object) -> dict:
                response = await client.post(
                    "/api/v1/upload/check", json=_unpaid_check(miner, **extra)
                )
                assert response.status_code == 200, response.text
                return response.json()

            reference = await _credit(
                client, await _old_upload(app, miner.ss58_address)
            )
            # What a CLI from before this feature sends.
            old_cli = await check()
            assert old_cli["error_codes"] == [ERROR_CODE_UPLOAD_CREDIT_AVAILABLE]
            assert "`git pull && uv sync`" in old_cli["messages"][0]
            assert old_cli["admission_token"] is None
            assert old_cli["payment_amount_rao"] is None
            # A bad signature learns nothing about credits.
            forged = await check(signature="ab" * 64)
            assert ERROR_CODE_UPLOAD_CREDIT_AVAILABLE not in forged["error_codes"]

            chosen = await check(pay_without_credit=True)
            assert chosen["ok"] is True
            assert chosen["payment_amount_rao"] > 0

            # The miner did not pay after all and uses the credit: the unpaid
            # reservation does not stand in the way.
            data, _files = _form(miner, reference)
            with_credit = await client.post(
                "/api/v1/upload/check",
                json=_check_body(data) | {"reserve_submission_slot": True},
            )
            assert with_credit.json()["payment_required"] is False, with_credit.text
            data, files = _form(miner, reference)
            data["admission_token"] = with_credit.json()["admission_token"]
            done = await client.post("/api/v1/upload/agent", data=data, files=files)
            assert done.json()["payment_disposition"] == "credit_consumed", done.text

            # A spent credit stops nobody from paying.
            after = await check(sha256=_TAR_SHA, allow_identical_rescore=True)
            assert ERROR_CODE_UPLOAD_CREDIT_AVAILABLE not in after["error_codes"]


async def test_two_uploads_at_once_share_one_credit_only_once():
    miner = bittensor.Keypair.create_from_uri("//Alice")
    async with _running_app(block_hash=_new_block_hash(83)) as app:
        app.state.config = replace(app.state.config, admin_api_token=_TOKEN)
        chain = await app.dependency_overrides[get_chain_client]()
        _set_owners(chain, {miner.ss58_address: _COLDKEY})
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, raise_app_exceptions=False),
            base_url="http://test",
        ) as client:
            original = await _old_upload(app, miner.ss58_address)
            reference = await _credit(client, original)

            async def upload(name: str) -> httpx.Response:
                data, files = _form(miner, reference, name=name)
                return await client.post("/api/v1/upload/agent", data=data, files=files)

            answers = await asyncio.gather(upload("first"), upload("second"))
            # The loser is refused by the credit's row lock or, before that, by the
            # owner's cooldown. It is never a second agent and never a crash.
            codes = sorted(answer.status_code for answer in answers)
            assert codes[0] == 200 and codes[1] in {402, 429}, [
                answer.text for answer in answers
            ]
        async with app.state.session_maker() as session:
            new = (
                await session.scalars(select(Agent).where(Agent.agent_id != original))
            ).all()
            assert len(new) == 1


async def test_a_refused_upload_leaves_the_credit_unspent():
    miner = bittensor.Keypair.create_from_uri("//Alice")
    async with _running_app(block_hash=_new_block_hash(84)) as app:
        app.state.config = replace(app.state.config, admin_api_token=_TOKEN)
        chain = await app.dependency_overrides[get_chain_client]()
        _set_owners(chain, {miner.ss58_address: _COLDKEY})
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, raise_app_exceptions=False),
            base_url="http://test",
        ) as client:
            reference = await _credit(
                client, await _old_upload(app, miner.ss58_address)
            )
            data, files = _form(miner, reference)
            files["agent_tar"] = ("agent.tar.gz", b"wrong bytes", "application/gzip")
            refused = await client.post("/api/v1/upload/agent", data=data, files=files)
            assert refused.status_code == 400, refused.text

            found = await client.post(
                "/api/v1/upload/credits", json=_lookup_body(miner)
            )
            assert found.json()["credits"][0]["state"] == "unspent"
