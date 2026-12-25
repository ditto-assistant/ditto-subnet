"""Security and contract tests for signed validator transcript PUT auth (#454)."""

from __future__ import annotations

import hashlib
from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone
from typing import Any
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID, uuid4

import bittensor
import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ditto.api_models.agent_status import AgentStatus
from ditto.api_server.dependencies import (
    get_chain_client,
    get_session,
    get_storage_client,
)
from ditto.api_server.endpoints import validator as validator_endpoint
from ditto.api_server.endpoints.validator import _transcript_signing_message
from ditto.api_server.middleware.error_envelope import ERROR_CODE_VALIDATOR_AUTH
from ditto.chain.models import NeuronInfo
from ditto.db.models import (
    Agent,
    Score,
    TranscriptMirrorSettingsRevision,
    ValidatorRequestNonce,
)
from ditto.metrics import VALIDATOR_TRANSCRIPT_UPLOADS

_ALICE = bittensor.Keypair.create_from_uri("//Alice")
_BOB = bittensor.Keypair.create_from_uri("//Bob")
_UNPERMITTED = bittensor.Keypair.create_from_uri("//Charlie")
_MINER_HOTKEY = "5DhaT8U7LVwnnJNUU8VL1XEipicatoaDVVq7cHo227gogVZm"
_TRANSCRIPT = b'{"run_id":"run_auth_0","cases":[{"case_id":"c1","response":{}}]}'
_TRANSCRIPT_SHA256 = hashlib.sha256(_TRANSCRIPT).hexdigest()


def _install_db(app: FastAPI, session_maker: async_sessionmaker[AsyncSession]) -> None:
    async def _override() -> AsyncIterator[AsyncSession]:
        async with session_maker() as session:
            yield session

    app.dependency_overrides[get_session] = _override


def _install_chain(app: FastAPI) -> MagicMock:
    chain = MagicMock()
    chain.get_recent_neurons = AsyncMock(
        return_value=[
            NeuronInfo(
                uid=0,
                hotkey=_ALICE.ss58_address,
                coldkey="5ColdAlice",
                stake=100.0,
                validator_permit=True,
            ),
            NeuronInfo(
                uid=1,
                hotkey=_BOB.ss58_address,
                coldkey="5ColdBob",
                stake=100.0,
                validator_permit=True,
            ),
            NeuronInfo(
                uid=2,
                hotkey=_UNPERMITTED.ss58_address,
                coldkey="5ColdCharlie",
                stake=1.0,
                validator_permit=False,
            ),
        ]
    )
    app.dependency_overrides[get_chain_client] = lambda: chain
    return chain


def _install_storage(
    app: FastAPI, *, public_bucket: str | None = None
) -> tuple[MagicMock, dict[tuple[str | None, str], bytes]]:
    objects: dict[tuple[str | None, str], bytes] = {}
    storage = MagicMock()
    storage.public_bucket = public_bucket

    async def exists(*, key: str, bucket: str | None = None) -> bool:
        return (bucket, key) in objects

    async def put(
        *, key: str, body: bytes, content_type: str, bucket: str | None = None
    ) -> None:
        assert content_type == "application/json"
        objects[bucket, key] = body

    storage.object_exists = AsyncMock(side_effect=exists)
    storage.put_object = AsyncMock(side_effect=put)
    app.dependency_overrides[get_storage_client] = lambda: storage
    return storage, objects


async def _seed_scored_agent(
    session_maker: async_sessionmaker[AsyncSession],
    *,
    run_id: str = "run_auth_0",
    transcript_sha256: str = _TRANSCRIPT_SHA256,
    validator_hotkey: str = _ALICE.ss58_address,
    status: AgentStatus = AgentStatus.EVALUATING,
    score_count: int = 1,
) -> UUID:
    agent_id = uuid4()
    now = datetime.now(UTC)
    async with session_maker() as session, session.begin():
        session.add(
            Agent(
                agent_id=agent_id,
                miner_hotkey=_MINER_HOTKEY,
                name="transcript-auth-agent",
                sha256="ab" * 32,
                status=status,
                created_at=now,
            )
        )
        await session.flush()
        hotkeys = [validator_hotkey, _BOB.ss58_address, _UNPERMITTED.ss58_address]
        for idx in range(score_count):
            session.add(
                Score(
                    agent_id=agent_id,
                    validator_hotkey=hotkeys[idx],
                    run_id=run_id if idx == 0 else f"{run_id}_{idx}",
                    bench_version=7,
                    signature="aa" * 64,
                    composite=0.75,
                    tool_mean=0.75,
                    memory_mean=0.75,
                    median_ms=100,
                    n=114,
                    seed=42 + idx,
                    details={"transcript_sha256": transcript_sha256},
                    generated_at=now,
                )
            )
    return agent_id


def _signed_headers(
    agent_id: UUID,
    run_id: str,
    body: bytes,
    *,
    keypair: bittensor.Keypair = _ALICE,
    header_hotkey: str | None = None,
    header_sha256: str | None = None,
    signed_agent_id: UUID | None = None,
    signed_run_id: str | None = None,
    signed_sha256: str | None = None,
    nonce: UUID | None = None,
    requested_at: datetime | None = None,
    raw_requested_at: str | None = None,
) -> dict[str, str]:
    actual_nonce = nonce or uuid4()
    actual_requested_at = requested_at or datetime.now(UTC)
    digest = hashlib.sha256(body).hexdigest()
    hdr_sha = header_sha256 if header_sha256 is not None else digest
    sig_sha = signed_sha256 if signed_sha256 is not None else hdr_sha
    message = _transcript_signing_message(
        validator_hotkey=keypair.ss58_address,
        agent_id=signed_agent_id or agent_id,
        run_id=signed_run_id or run_id,
        transcript_sha256=sig_sha,
        nonce=actual_nonce,
        requested_at=actual_requested_at,
    )
    return {
        "X-Validator-Hotkey": header_hotkey or keypair.ss58_address,
        "X-Validator-Transcript-Sha256": hdr_sha,
        "X-Validator-Transcript-Nonce": str(actual_nonce),
        "X-Validator-Transcript-Requested-At": (
            raw_requested_at
            if raw_requested_at is not None
            else actual_requested_at.isoformat()
        ),
        "X-Validator-Transcript-Signature": keypair.sign(message).hex(),
    }


def test_transcript_signing_message_canonical_parity() -> None:
    """Platform's canonical byte layout matches ditto/validator/signing.py."""
    agent_id = UUID("550e8400-e29b-41d4-a716-446655440000")
    nonce = UUID("7f4d1800-4cf1-4a24-8fd5-2e4cd59942ae")
    # Non-UTC offset must normalize to UTC with microsecond precision.
    eastern = timezone(timedelta(hours=-4))
    requested_at = datetime(2026, 7, 16, 8, 0, 0, 123000, tzinfo=eastern)

    message = _transcript_signing_message(
        validator_hotkey=_ALICE.ss58_address,
        agent_id=agent_id,
        run_id="run_42",
        transcript_sha256=_TRANSCRIPT_SHA256,
        nonce=nonce,
        requested_at=requested_at,
    )

    expected = (
        f"validator-transcript:v1:{_ALICE.ss58_address}:{agent_id}:run_42:"
        f"{_TRANSCRIPT_SHA256}:{nonce}:2026-07-16T12:00:00.123000+00:00"
    ).encode()
    assert message == expected


def _upload_outcome(outcome: str) -> float:
    return VALIDATOR_TRANSCRIPT_UPLOADS.labels(outcome=outcome)._value.get()


def test_transcript_error_responses_declare_the_json_envelope(app: FastAPI) -> None:
    """Every declared error is the shared envelope, including the 422."""
    responses = app.openapi()["paths"][
        "/api/v1/validator/agent/{agent_id}/transcript/{run_id}"
    ]["put"]["responses"]
    for status in ("400", "401", "409", "413", "422", "503"):
        assert responses[status]["content"]["application/json"]["schema"] == {
            "$ref": "#/components/schemas/HttpErrorEnvelope"
        }


class TestTranscriptAuthEnforcement:
    async def test_valid_signed_put_stores_object_records_nonce_and_mirrors(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        _install_db(app, session_maker)
        _install_chain(app)
        storage, objects = _install_storage(app, public_bucket="ditto-public")
        async with session_maker() as session, session.begin():
            current = await session.scalar(
                select(TranscriptMirrorSettingsRevision)
                .order_by(TranscriptMirrorSettingsRevision.revision.desc())
                .limit(1)
            )
            assert current is not None
            session.add(
                TranscriptMirrorSettingsRevision(
                    parent_revision=current.revision,
                    enabled=True,
                    reason="Enable mirror for transcript auth test",
                    actor="test",
                )
            )
        agent_id = await _seed_scored_agent(
            session_maker, status=AgentStatus.SCORED, score_count=3
        )
        nonce = uuid4()

        response = await client.put(
            f"/api/v1/validator/agent/{agent_id}/transcript/run_auth_0",
            content=_TRANSCRIPT,
            headers=_signed_headers(agent_id, "run_auth_0", _TRANSCRIPT, nonce=nonce),
        )

        assert response.status_code == 200, response.text
        assert response.json() == {
            "agent_id": str(agent_id),
            "run_id": "run_auth_0",
            "transcript_sha256": _TRANSCRIPT_SHA256,
            "stored": True,
        }
        key = f"transcripts/{_TRANSCRIPT_SHA256}.json"
        assert objects[None, key] == _TRANSCRIPT
        assert objects["ditto-public", key] == _TRANSCRIPT
        async with session_maker() as session:
            row = await session.get(ValidatorRequestNonce, nonce)
            assert row is not None
            assert row.validator_hotkey == _ALICE.ss58_address
        assert storage.put_object.await_count == 2

    async def test_unsigned_request_rejected_401_in_enforce_mode(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        _install_db(app, session_maker)
        chain = _install_chain(app)
        storage, objects = _install_storage(app)
        agent_id = await _seed_scored_agent(session_maker)

        response = await client.put(
            f"/api/v1/validator/agent/{agent_id}/transcript/run_auth_0",
            content=_TRANSCRIPT,
            headers={"X-Validator-Hotkey": _ALICE.ss58_address},
        )

        assert response.status_code == 401
        assert response.json()["error_code"] == ERROR_CODE_VALIDATOR_AUTH
        chain.get_recent_neurons.assert_not_awaited()
        storage.put_object.assert_not_awaited()
        assert objects == {}

    @pytest.mark.parametrize(
        "dropped_header",
        [
            "X-Validator-Hotkey",
            "X-Validator-Transcript-Sha256",
            "X-Validator-Transcript-Nonce",
            "X-Validator-Transcript-Requested-At",
            "X-Validator-Transcript-Signature",
        ],
    )
    async def test_partially_signed_headers_rejected_401(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
        dropped_header: str,
    ) -> None:
        _install_db(app, session_maker)
        _install_chain(app)
        storage, _ = _install_storage(app)
        agent_id = await _seed_scored_agent(session_maker)
        headers = _signed_headers(agent_id, "run_auth_0", _TRANSCRIPT)
        headers.pop(dropped_header)

        response = await client.put(
            f"/api/v1/validator/agent/{agent_id}/transcript/run_auth_0",
            content=_TRANSCRIPT,
            headers=headers,
        )

        assert response.status_code == 401
        assert response.json()["error_code"] == ERROR_CODE_VALIDATOR_AUTH
        storage.put_object.assert_not_awaited()

    @pytest.mark.parametrize(
        ("field", "bad_value"),
        [
            ("X-Validator-Hotkey", "not-an-ss58"),
            ("X-Validator-Transcript-Sha256", _TRANSCRIPT_SHA256.upper()),
            ("X-Validator-Transcript-Sha256", "not-a-sha256"),
            ("X-Validator-Transcript-Nonce", "not-a-uuid"),
            ("X-Validator-Transcript-Requested-At", "not-a-timestamp"),
            ("X-Validator-Transcript-Requested-At", "2026-07-16T12:00:00"),
            ("X-Validator-Transcript-Signature", "not-hex!"),
        ],
    )
    async def test_malformed_headers_and_naive_timestamp_rejected_401(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
        field: str,
        bad_value: str,
    ) -> None:
        _install_db(app, session_maker)
        _install_chain(app)
        storage, _ = _install_storage(app)
        agent_id = await _seed_scored_agent(session_maker)
        headers = _signed_headers(agent_id, "run_auth_0", _TRANSCRIPT)
        headers[field] = bad_value

        response = await client.put(
            f"/api/v1/validator/agent/{agent_id}/transcript/run_auth_0",
            content=_TRANSCRIPT,
            headers=headers,
        )

        assert response.status_code == 401
        assert response.json()["error_code"] == ERROR_CODE_VALIDATOR_AUTH
        storage.put_object.assert_not_awaited()

    async def test_wrong_signature_and_wrong_hotkey_rejected_401(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        _install_db(app, session_maker)
        _install_chain(app)
        storage, _ = _install_storage(app)
        agent_id = await _seed_scored_agent(session_maker)

        invalid_before = _upload_outcome("invalid_signature")
        stale_before = _upload_outcome("stale_signature")

        # Signed by Bob, claiming Alice's hotkey.
        spoofed = _signed_headers(
            agent_id,
            "run_auth_0",
            _TRANSCRIPT,
            keypair=_BOB,
            header_hotkey=_ALICE.ss58_address,
        )
        r_spoofed = await client.put(
            f"/api/v1/validator/agent/{agent_id}/transcript/run_auth_0",
            content=_TRANSCRIPT,
            headers=spoofed,
        )
        assert r_spoofed.status_code == 401

        # Corrupted signature hex.
        corrupted = _signed_headers(agent_id, "run_auth_0", _TRANSCRIPT)
        corrupted["X-Validator-Transcript-Signature"] = "00" * 64
        r_corrupted = await client.put(
            f"/api/v1/validator/agent/{agent_id}/transcript/run_auth_0",
            content=_TRANSCRIPT,
            headers=corrupted,
        )
        assert r_corrupted.status_code == 401
        assert _upload_outcome("invalid_signature") == invalid_before + 2
        assert _upload_outcome("stale_signature") == stale_before

        # Valid signature from unpermitted validator.
        unpermitted = _signed_headers(
            agent_id, "run_auth_0", _TRANSCRIPT, keypair=_UNPERMITTED
        )
        r_unpermitted = await client.put(
            f"/api/v1/validator/agent/{agent_id}/transcript/run_auth_0",
            content=_TRANSCRIPT,
            headers=unpermitted,
        )
        assert r_unpermitted.status_code == 401
        storage.put_object.assert_not_awaited()

    @pytest.mark.parametrize("delta_seconds", [-180, 180])
    async def test_stale_and_future_timestamps_rejected_409(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
        delta_seconds: int,
    ) -> None:
        _install_db(app, session_maker)
        _install_chain(app)
        storage, _ = _install_storage(app)
        agent_id = await _seed_scored_agent(session_maker)
        ts = datetime.now(UTC) + timedelta(seconds=delta_seconds)
        invalid_before = _upload_outcome("invalid_signature")
        stale_before = _upload_outcome("stale_signature")

        response = await client.put(
            f"/api/v1/validator/agent/{agent_id}/transcript/run_auth_0",
            content=_TRANSCRIPT,
            headers=_signed_headers(
                agent_id, "run_auth_0", _TRANSCRIPT, requested_at=ts
            ),
        )

        assert response.status_code == 409
        assert "stale" in response.json()["message"]
        assert _upload_outcome("stale_signature") == stale_before + 1
        assert _upload_outcome("invalid_signature") == invalid_before
        storage.put_object.assert_not_awaited()

    async def test_replayed_nonce_rejected_409(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        _install_db(app, session_maker)
        _install_chain(app)
        _install_storage(app)
        agent_id = await _seed_scored_agent(session_maker)
        headers = _signed_headers(agent_id, "run_auth_0", _TRANSCRIPT)

        first = await client.put(
            f"/api/v1/validator/agent/{agent_id}/transcript/run_auth_0",
            content=_TRANSCRIPT,
            headers=headers,
        )
        replay = await client.put(
            f"/api/v1/validator/agent/{agent_id}/transcript/run_auth_0",
            content=_TRANSCRIPT,
            headers=headers,
        )

        assert first.status_code == 200
        assert replay.status_code == 409
        assert "already been used" in replay.json()["message"]

    async def test_unbound_signature_for_other_agent_run_or_digest_rejected(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        _install_db(app, session_maker)
        _install_chain(app)
        storage, _ = _install_storage(app)
        agent_id = await _seed_scored_agent(session_maker)

        # Signature bound to a different agent_id.
        diff_agent = _signed_headers(
            agent_id, "run_auth_0", _TRANSCRIPT, signed_agent_id=uuid4()
        )
        r_agent = await client.put(
            f"/api/v1/validator/agent/{agent_id}/transcript/run_auth_0",
            content=_TRANSCRIPT,
            headers=diff_agent,
        )
        assert r_agent.status_code == 401

        # Signature bound to a different run_id.
        diff_run = _signed_headers(
            agent_id, "run_auth_0", _TRANSCRIPT, signed_run_id="run_other"
        )
        r_run = await client.put(
            f"/api/v1/validator/agent/{agent_id}/transcript/run_auth_0",
            content=_TRANSCRIPT,
            headers=diff_run,
        )
        assert r_run.status_code == 401

        # Signature bound to a different transcript_sha256 than the header.
        diff_sig_sha = _signed_headers(
            agent_id,
            "run_auth_0",
            _TRANSCRIPT,
            signed_sha256="11" * 32,
        )
        r_sig_sha = await client.put(
            f"/api/v1/validator/agent/{agent_id}/transcript/run_auth_0",
            content=_TRANSCRIPT,
            headers=diff_sig_sha,
        )
        assert r_sig_sha.status_code == 401
        storage.put_object.assert_not_awaited()

    async def test_body_bytes_mismatching_signed_header_digest_rejected_401(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        _install_db(app, session_maker)
        _install_chain(app)
        storage, _ = _install_storage(app)
        agent_id = await _seed_scored_agent(session_maker)
        nonce = uuid4()
        # Sign the real transcript digest, but transmit different body bytes.
        headers = _signed_headers(agent_id, "run_auth_0", _TRANSCRIPT, nonce=nonce)

        response = await client.put(
            f"/api/v1/validator/agent/{agent_id}/transcript/run_auth_0",
            content=b'{"tampered":true}',
            headers=headers,
        )

        assert response.status_code == 401
        storage.put_object.assert_not_awaited()
        # Nonce was already consumed before body verification, preventing replay.
        async with session_maker() as session:
            assert await session.get(ValidatorRequestNonce, nonce) is not None

    async def test_oversized_content_length_rejected_413_before_reading_or_nonce(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _install_db(app, session_maker)
        _install_chain(app)
        storage, _ = _install_storage(app)
        agent_id = await _seed_scored_agent(session_maker)
        monkeypatch.setattr(validator_endpoint, "TRANSCRIPT_MAX_BYTES", 32)
        nonce = uuid4()
        oversized = b"x" * 64
        headers = _signed_headers(agent_id, "run_auth_0", oversized, nonce=nonce)

        response = await client.put(
            f"/api/v1/validator/agent/{agent_id}/transcript/run_auth_0",
            content=oversized,
            headers=headers,
        )

        assert response.status_code == 413
        storage.put_object.assert_not_awaited()
        async with session_maker() as session:
            assert await session.get(ValidatorRequestNonce, nonce) is None

    async def test_oversized_streaming_body_rejected_413_mid_stream(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _install_db(app, session_maker)
        _install_chain(app)
        storage, _ = _install_storage(app)
        agent_id = await _seed_scored_agent(session_maker)
        monkeypatch.setattr(validator_endpoint, "TRANSCRIPT_MAX_BYTES", 32)

        chunks_yielded = 0

        async def body_stream() -> AsyncIterator[bytes]:
            nonlocal chunks_yielded
            for _ in range(10):
                chunks_yielded += 1
                yield b"a" * 20

        headers = _signed_headers(agent_id, "run_auth_0", b"a" * 200)
        response = await client.put(
            f"/api/v1/validator/agent/{agent_id}/transcript/run_auth_0",
            content=body_stream(),
            headers=headers,
        )

        assert response.status_code == 413
        # Stopped immediately once 2 chunks (40 bytes) crossed the 32-byte cap.
        assert chunks_yielded == 2
        storage.put_object.assert_not_awaited()

    async def test_invalid_content_length_rejected_400(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        _install_db(app, session_maker)
        _install_chain(app)
        _install_storage(app)
        agent_id = await _seed_scored_agent(session_maker)
        headers = _signed_headers(agent_id, "run_auth_0", _TRANSCRIPT)
        headers["Content-Length"] = "not-a-number"

        async def _send() -> httpx.Response:
            return await client.put(
                f"/api/v1/validator/agent/{agent_id}/transcript/run_auth_0",
                content=_TRANSCRIPT,
                headers=headers,
            )

        response = await _send()
        assert response.status_code == 400
        assert "Content-Length" in response.json()["message"]

    async def test_unauthenticated_oversized_request_rejected_401_before_reading_body(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _install_db(app, session_maker)
        _install_chain(app)
        storage, _ = _install_storage(app)
        agent_id = await _seed_scored_agent(session_maker)
        monkeypatch.setattr(validator_endpoint, "TRANSCRIPT_MAX_BYTES", 32)

        chunks_yielded = 0

        async def body_stream() -> AsyncIterator[bytes]:
            nonlocal chunks_yielded
            chunks_yielded += 1
            yield b"z" * 1024

        # Chunked oversized stream without signed headers -> 401 with zero reads.
        stream_response = await client.put(
            f"/api/v1/validator/agent/{agent_id}/transcript/run_auth_0",
            content=body_stream(),
            headers={"X-Validator-Hotkey": _ALICE.ss58_address},
        )
        assert stream_response.status_code == 401
        assert chunks_yielded == 0

        # Non-chunked oversized request without signed headers -> 401 before body.
        sized_response = await client.put(
            f"/api/v1/validator/agent/{agent_id}/transcript/run_auth_0",
            content=b"z" * 1024,
            headers={"X-Validator-Hotkey": _ALICE.ss58_address},
        )
        assert sized_response.status_code == 401
        storage.put_object.assert_not_awaited()

    async def test_empty_body_rejected_400_after_auth(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        _install_db(app, session_maker)
        _install_chain(app)
        storage, _ = _install_storage(app)
        agent_id = await _seed_scored_agent(session_maker)

        response = await client.put(
            f"/api/v1/validator/agent/{agent_id}/transcript/run_auth_0",
            content=b"",
            headers=_signed_headers(agent_id, "run_auth_0", b""),
        )

        assert response.status_code == 400
        assert "empty transcript body" in response.json()["message"]
        storage.put_object.assert_not_awaited()


class TestTranscriptAuthCompatMode:
    async def test_compat_mode_allows_unsigned_legacy_but_verifies_any_proof_headers(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        app.state.config = replace(app.state.config, transcript_auth_mode="compat")
        _install_db(app, session_maker)
        _install_chain(app)
        storage, objects = _install_storage(app)
        agent_id = await _seed_scored_agent(session_maker)

        # Completely unsigned legacy upload succeeds in compat mode.
        legacy = await client.put(
            f"/api/v1/validator/agent/{agent_id}/transcript/run_auth_0",
            content=_TRANSCRIPT,
            headers={"X-Validator-Hotkey": _ALICE.ss58_address},
        )
        assert legacy.status_code == 200, legacy.text
        assert objects[None, f"transcripts/{_TRANSCRIPT_SHA256}.json"] == _TRANSCRIPT

        # Unpermitted hotkey is still rejected in compat mode.
        unpermitted = await client.put(
            f"/api/v1/validator/agent/{agent_id}/transcript/run_auth_0",
            content=_TRANSCRIPT,
            headers={"X-Validator-Hotkey": _UNPERMITTED.ss58_address},
        )
        assert unpermitted.status_code == 401

        # Partial proof header is strictly verified and rejected with 401.
        partial = await client.put(
            f"/api/v1/validator/agent/{agent_id}/transcript/run_auth_0",
            content=_TRANSCRIPT,
            headers={
                "X-Validator-Hotkey": _ALICE.ss58_address,
                "X-Validator-Transcript-Sha256": _TRANSCRIPT_SHA256,
            },
        )
        assert partial.status_code == 401

        # Tampered signature is still rejected with 401.
        tampered: dict[str, Any] = _signed_headers(agent_id, "run_auth_0", _TRANSCRIPT)
        tampered["X-Validator-Transcript-Signature"] = "ff" * 64
        bad_sig = await client.put(
            f"/api/v1/validator/agent/{agent_id}/transcript/run_auth_0",
            content=_TRANSCRIPT,
            headers=tampered,
        )
        assert bad_sig.status_code == 401

        # Valid signed request succeeds and consumes its nonce; replay is rejected 409.
        signed = _signed_headers(agent_id, "run_auth_0", _TRANSCRIPT)
        ok = await client.put(
            f"/api/v1/validator/agent/{agent_id}/transcript/run_auth_0",
            content=_TRANSCRIPT,
            headers=signed,
        )
        replay = await client.put(
            f"/api/v1/validator/agent/{agent_id}/transcript/run_auth_0",
            content=_TRANSCRIPT,
            headers=signed,
        )
        assert ok.status_code == 200
        assert replay.status_code == 409
        assert storage.put_object.await_count == 1
