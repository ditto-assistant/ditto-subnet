"""An operator-granted credit pays for a real upload, whatever the fee is now."""

from __future__ import annotations

import time
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import bittensor
import httpx
from sqlalchemy import select, update

from ditto.api_models.readmission import readmission_signature_payload
from ditto.api_server.dependencies import get_chain_client, get_payment_verifier
from ditto.api_server.middleware.error_envelope import (
    ERROR_CODE_PAYMENT_RECOVERY_EXPIRED,
    ERROR_CODE_PAYMENT_REPLAYED,
)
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
_HEADERS = {"Authorization": f"Bearer {_TOKEN}", "X-Admin-Actor": "operator"}
_OLD_FEE_RAO = 1_000


def _set_owners(chain, owners: dict[str, str]) -> None:
    async def owner(hotkey: str, block_hash: str) -> str:
        assert block_hash == "0xhead"
        if hotkey not in owners:
            raise ExtrinsicNotFoundError("no Owner entry")
        return owners[hotkey]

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
