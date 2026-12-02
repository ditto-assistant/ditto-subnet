"""DB + HTTP integration tests for the signed first-seen commitment log (SN-521)."""

from __future__ import annotations

import base64
import hashlib
import io
import json
import tarfile
import time
import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import bittensor
import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select, text
from sqlalchemy.exc import DBAPIError

from ditto.api_models.generator import (
    GeneratorCompetitionSettings,
    source_signature_payload,
)
from ditto.api_server import create_api_server
from ditto.api_server.config import FirstSeenLogConfig
from ditto.api_server.dependencies import (
    get_chain_client,
    get_embedder,
    get_payment_verifier,
    get_session,
    get_storage_client,
)
from ditto.api_server.first_seen_authority import FirstSeenLogOrderingAuthority
from ditto.api_server.first_seen_publisher import FirstSeenCheckpointPublisher
from ditto.api_server.payment_verifier import VerifiedPayment
from ditto.db.models import (
    Agent,
    FirstSeenCheckpoint,
    FirstSeenLogEntry,
    GeneratorCompetitionSettingsRevision,
)
from ditto.db.queries.first_seen_log import (
    append_first_seen_entry,
    publish_first_seen_checkpoint,
)
from ditto.db.queries.unreleased_copy import load_context, store_items
from ditto.first_seen_log import (
    FirstSeenCheckpointData,
    FirstSeenInclusionProof,
    FirstSeenSigner,
    verify_checkpoint_chain,
    verify_inclusion_proof,
    verify_ordering,
)
from ditto.tests.api_server.conftest import (
    answer_registration_from_neurons,
    make_api_server_config,
)

_SEED_HEX = "55" * 32
_ADMIN_TOKEN = "synthetic-first-seen-admin-token-0123456789abcdef"
_DEST_ADDRESS = "5GrwvaEF5zXb26Fz9rcQpDWS57CtERHpNehXCPcNoHGKutQY"


def _make_chain_mock(neurons: list[SimpleNamespace]) -> AsyncMock:
    chain = AsyncMock()
    chain.get_recent_neurons = AsyncMock(return_value=neurons)
    answer_registration_from_neurons(chain)
    return chain


def _make_agent_tar(payload_text: str) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name, data in (
            ("Dockerfile", b"FROM python:3.12-slim\n"),
            ("agent.py", payload_text.encode("utf-8")),
        ):
            info = tarfile.TarInfo(name=name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def _make_generator_tar(marker: str) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        files = {
            "go.mod": b"module example.com/synthgen\n\ngo 1.24\n",
            "main.go": (f'package main\nfunc main() {{ _ = "{marker}" }}\n').encode(),
        }
        for name, data in files.items():
            info = tarfile.TarInfo(name=name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def _sign_agent_upload(keypair: bittensor.Keypair, sha256: str) -> tuple[str, int, str]:
    ts = int(time.time())
    nonce = str(uuid.uuid4())
    msg = f"ditto-upload-v2:{keypair.ss58_address}:{sha256}:{ts}:{nonce}".encode(
        "ascii"
    )
    return keypair.sign(msg).hex(), ts, nonce


def _sign_generator_upload(
    keypair: bittensor.Keypair, source_sha256: str
) -> tuple[str, int, str]:
    ts = int(time.time())
    nonce = uuid.uuid4()
    msg = source_signature_payload(
        hotkey=keypair.ss58_address,
        source_sha256=source_sha256,
        timestamp=ts,
        nonce=nonce,
    )
    return keypair.sign(msg).hex(), ts, str(nonce)


def _make_app(
    session_maker,
    *,
    first_seen_enabled: bool,
    chain_mock: AsyncMock,
    payment_verifier_mock: AsyncMock | None = None,
):
    cfg = make_api_server_config(
        admin_api_token=_ADMIN_TOKEN,
        first_seen_log=FirstSeenLogConfig(
            enabled=first_seen_enabled,
            signing_key_hex=_SEED_HEX if first_seen_enabled else None,
            signing_key_source="first_seen_env" if first_seen_enabled else "none",
        ),
    )
    app = create_api_server(cfg)

    async def _override_session():
        async with session_maker() as s:
            yield s

    storage = AsyncMock()
    storage.put_object = AsyncMock(return_value=None)
    embedder = AsyncMock()
    embedder.embed = AsyncMock(return_value=None)
    embedder.model_tag = "null"

    app.dependency_overrides[get_session] = _override_session
    app.dependency_overrides[get_chain_client] = lambda: chain_mock
    app.dependency_overrides[get_storage_client] = lambda: storage
    app.dependency_overrides[get_embedder] = lambda: embedder
    if payment_verifier_mock is not None:
        app.dependency_overrides[get_payment_verifier] = lambda: payment_verifier_mock
    return app


async def test_db_append_only_triggers_forbid_update_delete_truncate(
    session_maker,
) -> None:
    signer = FirstSeenSigner.from_seeds(_SEED_HEX)
    now = datetime(2026, 12, 1, 14, 0, 0, tzinfo=UTC)
    async with session_maker() as session, session.begin():
        entry = await append_first_seen_entry(
            session,
            signer=signer,
            artifact_id=uuid.uuid4(),
            lane="agent",
            source_sha256="a" * 64,
            tree_sha256="b" * 64,
            owner_key="5SyntheticTriggerOwner00000000000000000000000001",
            uploaded_at=now,
        )
        cp = await publish_first_seen_checkpoint(session, signer=signer, now=now)
        assert entry.seq == 1
        assert cp is not None and cp.checkpoint_id == 1

    mutations = (
        "UPDATE first_seen_log_entries SET source_sha256 = repeat('f', 64) "
        "WHERE seq = 1",
        "DELETE FROM first_seen_log_entries WHERE seq = 1",
        "TRUNCATE first_seen_log_entries",
        "UPDATE first_seen_checkpoints SET merkle_root = repeat('f', 64) "
        "WHERE checkpoint_id = 1",
        "DELETE FROM first_seen_checkpoints WHERE checkpoint_id = 1",
        "TRUNCATE first_seen_checkpoints",
    )
    for sql in mutations:
        async with session_maker() as session:
            with pytest.raises(DBAPIError, match="append-only"):
                await session.execute(text(sql))
                await session.commit()


async def test_flag_off_uploads_and_publisher_are_strict_noops(
    session_maker,
) -> None:
    kp_a = bittensor.Keypair.create_from_uri("//FirstSeenFlagOffA")
    kp_cold = bittensor.Keypair.create_from_uri("//FirstSeenFlagOffCold")
    chain = _make_chain_mock(
        [SimpleNamespace(hotkey=kp_a.ss58_address, coldkey=kp_cold.ss58_address, uid=1)]
    )
    verifier = AsyncMock()
    verifier.verify_payment = AsyncMock(
        return_value=VerifiedPayment(
            block_hash="0x" + "11" * 32,
            extrinsic_index=1,
            miner_hotkey=kp_a.ss58_address,
            miner_coldkey=kp_cold.ss58_address,
            amount_rao=1_000_000_000,
            tao_usd_rate=None,
            dest_address=_DEST_ADDRESS,
            block_timestamp=datetime.now(UTC),
        )
    )
    # Enable generator lane so upload_submission accepts.
    async with session_maker() as session, session.begin():
        session.add(
            GeneratorCompetitionSettingsRevision(
                parent_revision=0,
                scope="*",
                settings=GeneratorCompetitionSettings(mode="shadow").model_dump(),
                checksum="0" * 64,
                reason="enable generator shadow for test",
                actor="test@omniaura.ai",
                created_at=datetime.now(UTC),
            )
        )

    app = _make_app(
        session_maker,
        first_seen_enabled=False,
        chain_mock=chain,
        payment_verifier_mock=verifier,
    )
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        # Agent upload with flag OFF.
        tar_bytes = _make_agent_tar("print('flag off')\n")
        sha = hashlib.sha256(tar_bytes).hexdigest()
        sig, ts, nonce = _sign_agent_upload(kp_a, sha)
        resp = await client.post(
            "/api/v1/upload/agent",
            files={"agent_tar": ("agent.tar.gz", tar_bytes, "application/gzip")},
            data={
                "hotkey": kp_a.ss58_address,
                "sha256": sha,
                "name": "synth-agent-off",
                "signature": sig,
                "signature_timestamp": str(ts),
                "signature_nonce": nonce,
                "payment_block_hash": "0x" + "11" * 32,
                "payment_block_number": "100",
                "payment_extrinsic_index": "1",
            },
        )
        assert resp.status_code == 200, resp.text

        # Generator upload with flag OFF.
        gen_bytes = _make_generator_tar("flag-off-gen")
        gen_sha = hashlib.sha256(gen_bytes).hexdigest()
        g_sig, g_ts, g_nonce = _sign_generator_upload(kp_a, gen_sha)
        g_resp = await client.post(
            "/api/v1/generator/submissions",
            json={
                "hotkey": kp_a.ss58_address,
                "source_sha256": gen_sha,
                "source_base64": base64.b64encode(gen_bytes).decode("ascii"),
                "signature": g_sig,
                "signature_timestamp": g_ts,
                "signature_nonce": g_nonce,
            },
        )
        assert g_resp.status_code == 200, g_resp.text

        # Public checkpoints endpoint reports enabled=false and zero rows.
        pub = await client.get("/api/v1/public/first-seen/checkpoints")
        assert pub.status_code == 200
        pub_json = pub.json()
        assert pub_json["enabled"] is False
        assert pub_json["count"] == 0
        assert pub_json["checkpoints"] == []

    # Publisher tick is also a strict no-op when disabled.
    publisher = FirstSeenCheckpointPublisher(
        session_maker=session_maker, config=FirstSeenLogConfig(enabled=False)
    )
    assert await publisher.tick() is None

    async with session_maker() as session:
        assert (
            await session.scalar(select(func.count()).select_from(FirstSeenLogEntry))
            == 0
        )
        assert (
            await session.scalar(select(func.count()).select_from(FirstSeenCheckpoint))
            == 0
        )


async def test_end_to_end_agent_and_generator_commit_checkpoint_and_offline_verify(
    session_maker,
) -> None:
    kp_a = bittensor.Keypair.create_from_uri("//FirstSeenEndToEndA")
    kp_b = bittensor.Keypair.create_from_uri("//FirstSeenEndToEndB")
    kp_cold_a = bittensor.Keypair.create_from_uri("//FirstSeenColdA")
    kp_cold_b = bittensor.Keypair.create_from_uri("//FirstSeenColdB")
    chain = _make_chain_mock(
        [
            SimpleNamespace(
                hotkey=kp_a.ss58_address, coldkey=kp_cold_a.ss58_address, uid=1
            ),
            SimpleNamespace(
                hotkey=kp_b.ss58_address, coldkey=kp_cold_b.ss58_address, uid=2
            ),
        ]
    )
    verifier = AsyncMock()
    verifier.verify_payment = AsyncMock(
        return_value=VerifiedPayment(
            block_hash="0x" + "22" * 32,
            extrinsic_index=2,
            miner_hotkey=kp_a.ss58_address,
            miner_coldkey=kp_cold_a.ss58_address,
            amount_rao=1_000_000_000,
            tao_usd_rate=None,
            dest_address=_DEST_ADDRESS,
            block_timestamp=datetime.now(UTC),
        )
    )
    async with session_maker() as session, session.begin():
        session.add(
            GeneratorCompetitionSettingsRevision(
                parent_revision=0,
                scope="*",
                settings=GeneratorCompetitionSettings(mode="shadow").model_dump(),
                checksum="0" * 64,
                reason="enable generator shadow for e2e first-seen test",
                actor="test@omniaura.ai",
                created_at=datetime.now(UTC),
            )
        )

    app = _make_app(
        session_maker,
        first_seen_enabled=True,
        chain_mock=chain,
        payment_verifier_mock=verifier,
    )
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        # 1. Agent upload (seq=1)
        tar_bytes = _make_agent_tar("print('committed-agent')\n")
        agent_sha = hashlib.sha256(tar_bytes).hexdigest()
        sig, ts, nonce = _sign_agent_upload(kp_a, agent_sha)
        a_resp = await client.post(
            "/api/v1/upload/agent",
            files={"agent_tar": ("agent.tar.gz", tar_bytes, "application/gzip")},
            data={
                "hotkey": kp_a.ss58_address,
                "sha256": agent_sha,
                "name": "synth-agent-e2e",
                "signature": sig,
                "signature_timestamp": str(ts),
                "signature_nonce": nonce,
                "payment_block_hash": "0x" + "22" * 32,
                "payment_block_number": "200",
                "payment_extrinsic_index": "2",
            },
        )
        assert a_resp.status_code == 200, a_resp.text
        agent_id = a_resp.json()["agent_id"]

        # Before checkpoint publication, admin proof reports checkpoint_pending=True.
        headers = {"Authorization": f"Bearer {_ADMIN_TOKEN}"}
        pending = await client.get(
            f"/api/v1/admin/first-seen/proof?artifact_id={agent_id}",
            headers=headers,
        )
        assert pending.status_code == 200
        assert pending.json()["first_seen"]["checkpoint_pending"] is True
        assert pending.json()["first_seen"]["verified"] is False

        # 2. Generator upload (seq=2)
        gen_bytes = _make_generator_tar("committed-generator")
        gen_sha = hashlib.sha256(gen_bytes).hexdigest()
        g_sig, g_ts, g_nonce = _sign_generator_upload(kp_b, gen_sha)
        g_resp = await client.post(
            "/api/v1/generator/submissions",
            json={
                "hotkey": kp_b.ss58_address,
                "source_sha256": gen_sha,
                "source_base64": base64.b64encode(gen_bytes).decode("ascii"),
                "signature": g_sig,
                "signature_timestamp": g_ts,
                "signature_nonce": g_nonce,
            },
        )
        assert g_resp.status_code == 200, g_resp.text
        gen_id = g_resp.json()["submission_id"]
        gen_tree_sha = g_resp.json()["tree_sha256"]

        # 3. Publish signed Merkle checkpoint.
        publisher = FirstSeenCheckpointPublisher(
            session_maker=session_maker,
            config=app.state.config.first_seen_log,
        )
        cp = await publisher.tick()
        assert cp is not None
        assert cp.checkpoint_id == 1
        assert cp.tree_size == 2
        # Second tick without new uploads is a no-op.
        assert await publisher.tick() is None

        # 4. Public read returns ONLY signed checkpoints + public keys (no raw keys).
        pub_resp = await client.get("/api/v1/public/first-seen/checkpoints")
        assert pub_resp.status_code == 200
        pub_body = pub_resp.json()
        assert pub_body["enabled"] is True
        assert pub_body["count"] == 1
        pub_text = json.dumps(pub_body)
        for raw_key in (
            kp_a.ss58_address,
            kp_b.ss58_address,
            kp_cold_a.ss58_address,
            kp_cold_b.ss58_address,
        ):
            assert raw_key not in pub_text
        trusted_keys = pub_body["signer_public_keys"]
        assert len(trusted_keys) == 1
        assert (
            verify_checkpoint_chain(
                [FirstSeenCheckpointData.from_dict(c) for c in pub_body["checkpoints"]],
                trusted_public_keys=trusted_keys,
            ).ok
            is True
        )

        cp_single = await client.get("/api/v1/public/first-seen/checkpoints/1")
        assert cp_single.status_code == 200
        assert cp_single.json()["merkle_root"] == cp.merkle_root
        assert (
            await client.get("/api/v1/public/first-seen/checkpoints/999")
        ).status_code == 404

        # 5. Admin proof endpoint enforces auth and selector validation.
        assert (
            await client.get(f"/api/v1/admin/first-seen/proof?artifact_id={agent_id}")
        ).status_code in (401, 403)
        assert (
            await client.get("/api/v1/admin/first-seen/proof", headers=headers)
        ).status_code == 422
        assert (
            await client.get(
                f"/api/v1/admin/first-seen/proof?artifact_id={agent_id}&source_sha256={agent_sha}",
                headers=headers,
            )
        ).status_code == 422

        # 6. Fetch proofs by source_sha256 (agent) and tree_sha256 (generator)
        #    and verify inclusion + ordering completely OFFLINE.
        proof_a_resp = await client.get(
            f"/api/v1/admin/first-seen/proof?source_sha256={agent_sha}&checkpoint_id=1",
            headers=headers,
        )
        proof_b_resp = await client.get(
            f"/api/v1/admin/first-seen/proof?tree_sha256={gen_tree_sha}&checkpoint_id=1",
            headers=headers,
        )
        assert proof_a_resp.status_code == 200
        assert proof_b_resp.status_code == 200

        body_a = proof_a_resp.json()
        body_b = proof_b_resp.json()
        # No raw hotkeys or coldkeys ever leak in admin proof payloads either.
        combined_text = json.dumps([body_a, body_b])
        for raw_key in (
            kp_a.ss58_address,
            kp_b.ss58_address,
            kp_cold_a.ss58_address,
            kp_cold_b.ss58_address,
        ):
            assert raw_key not in combined_text

        assert body_a["first_seen"]["verified"] is True
        assert body_a["first_seen"]["leaf"]["lane"] == "agent"
        assert body_a["first_seen"]["leaf"]["artifact_id"] == agent_id
        assert body_a["first_seen"]["leaf"]["tree_sha256"] is not None

        assert body_b["first_seen"]["verified"] is True
        assert body_b["first_seen"]["leaf"]["lane"] == "generator"
        assert body_b["first_seen"]["leaf"]["artifact_id"] == gen_id

        proof_a = FirstSeenInclusionProof.from_dict(body_a["first_seen"])
        proof_b = FirstSeenInclusionProof.from_dict(body_b["first_seen"])
        assert (
            verify_inclusion_proof(proof_a, trusted_public_keys=trusted_keys).ok is True
        )
        assert (
            verify_inclusion_proof(proof_b, trusted_public_keys=trusted_keys).ok is True
        )

        order = verify_ordering(proof_a, proof_b, trusted_public_keys=trusted_keys)
        assert order.ok is True
        assert order.strictly_before is True
        assert order.basis == "same_checkpoint"
        assert order.earlier_seq == 1
        assert order.later_seq == 2


async def test_unreleased_copy_load_context_and_generator_authority_integration(
    session_maker,
) -> None:
    signer = FirstSeenSigner.from_seeds(_SEED_HEX)
    t_early = datetime(2026, 12, 1, 15, 0, 0, tzinfo=UTC)
    t_late = t_early + timedelta(seconds=10)
    a1_id = uuid.uuid4()
    a2_id = uuid.uuid4()
    shared_keys = [(i << 3) for i in range(1, 50)]

    async with session_maker() as session, session.begin():
        # a1 has a LATER created_at (clock skew) but LOWER first_seen seq=1!
        session.add(
            Agent(
                agent_id=a1_id,
                miner_hotkey="5SyntheticSkewHotkeyA000000000000000000000000001",
                name="skew-a",
                version=1,
                sha256="1" * 64,
                size_bytes=123,
                created_at=t_late,
            )
        )
        session.add(
            Agent(
                agent_id=a2_id,
                miner_hotkey="5SyntheticSkewHotkeyB000000000000000000000000002",
                name="skew-b",
                version=1,
                sha256="2" * 64,
                size_bytes=123,
                created_at=t_early,
            )
        )
        await session.flush()
        await store_items(session, agent_id=a1_id, keys=shared_keys)
        await store_items(session, agent_id=a2_id, keys=shared_keys)
        await append_first_seen_entry(
            session,
            signer=signer,
            artifact_id=a1_id,
            lane="agent",
            source_sha256="1" * 64,
            tree_sha256="a" * 64,
            owner_key="5SyntheticSkewColdA00000000000000000000000000001",
            uploaded_at=t_late,
        )
        await append_first_seen_entry(
            session,
            signer=signer,
            artifact_id=a2_id,
            lane="agent",
            source_sha256="2" * 64,
            tree_sha256="b" * 64,
            owner_key="5SyntheticSkewColdB00000000000000000000000000002",
            uploaded_at=t_early,
        )

        # Generator lane entries for SN-520 shared authority test.
        g1_id = uuid.uuid4()
        g2_id = uuid.uuid4()
        await append_first_seen_entry(
            session,
            signer=signer,
            artifact_id=g1_id,
            lane="generator",
            source_sha256="3" * 64,
            tree_sha256="c" * 64,
            owner_key="5SyntheticGenOwnerA00000000000000000000000000001",
            uploaded_at=t_late,
        )
        await append_first_seen_entry(
            session,
            signer=signer,
            artifact_id=g2_id,
            lane="generator",
            source_sha256="4" * 64,
            tree_sha256="d" * 64,
            owner_key="5SyntheticGenOwnerB00000000000000000000000000002",
            uploaded_at=t_early,
        )

    async with session_maker() as session:
        a2 = await session.get(Agent, a2_id)
        assert a2 is not None
        ctx_off = await load_context(session, a2, use_first_seen_authority=False)
        assert ctx_off is not None
        assert ctx_off.others == []

        ctx_on = await load_context(session, a2, use_first_seen_authority=True)
        assert ctx_on is not None
        assert len(ctx_on.others) == 1
        assert ctx_on.others[0].agent_id == a1_id
        assert ctx_on.others[0].first_seen_seq == 1
        assert ctx_on.candidate.first_seen_seq == 2

        # Generator authority interface (SN-520).
        auth_off = FirstSeenLogOrderingAuthority(enabled=False)
        dec_off = await auth_off.is_strictly_before(
            session,
            lane="generator",
            earlier_id=g1_id,
            earlier_uploaded_at=t_late,
            later_id=g2_id,
            later_uploaded_at=t_early,
        )
        assert dec_off.basis == "db_timestamp"
        assert dec_off.strictly_before is False

        auth_on = FirstSeenLogOrderingAuthority(enabled=True)
        dec_on = await auth_on.is_strictly_before(
            session,
            lane="generator",
            earlier_id=g1_id,
            earlier_uploaded_at=t_late,
            later_id=g2_id,
            later_uploaded_at=t_early,
        )
        assert dec_on.basis == "first_seen_log"
        assert dec_on.strictly_before is True
        assert dec_on.earlier_seq == 3
        assert dec_on.later_seq == 4


async def test_idle_checkpoint_batch_proof_and_backfill_chronology(
    session_maker,
) -> None:
    """Regression coverage for PR #3675 review findings:
    1. Idle checkpoint ticks do not scan all first_seen_log_entries rows.
    2. Multi-entry proof lookup scans leaf hashes once for all matches.
    3. Backfilled entries appended after live uploads never reverse chronology
       in unreleased_copy (both earlier selection and own_history suppression).
    4. eligible_sources uses a SQL subquery rather than binding logged IDs.
    """
    from sqlalchemy import event

    from ditto.api_server.unreleased_copy import evaluate
    from ditto.db.queries.unreleased_copy import eligible_sources

    signer = FirstSeenSigner.from_seeds(_SEED_HEX)
    t0 = datetime(2026, 12, 1, 10, 0, 0, tzinfo=UTC)
    t_mid = t0 + timedelta(hours=1)
    t_live = t0 + timedelta(hours=2)

    shared_sha = "a" * 64
    live_cand_id = uuid.uuid4()
    other_source_id = uuid.uuid4()
    own_historical_id = uuid.uuid4()
    shared_keys = [(i << 3) for i in range(1, 50)]

    async with session_maker() as session, session.begin():
        for aid, hk, name, created in (
            (
                own_historical_id,
                "5SyntheticOwnHistoryHK0000000000000000000000000001",
                "own-v1",
                t0,
            ),
            (
                other_source_id,
                "5SyntheticOtherSrcHK000000000000000000000000000002",
                "other-v1",
                t_mid,
            ),
            (
                live_cand_id,
                "5SyntheticOwnHistoryHK0000000000000000000000000001",
                "own-v2",
                t_live,
            ),
        ):
            session.add(
                Agent(
                    agent_id=aid,
                    miner_hotkey=hk,
                    name=name,
                    version=1,
                    sha256=shared_sha,
                    size_bytes=200,
                    created_at=created,
                )
            )
        await session.flush()
        for aid in (own_historical_id, other_source_id, live_cand_id):
            await store_items(session, agent_id=aid, keys=shared_keys)

        # Live upload lands FIRST in the log (seq=1), then historical rows are
        # backfilled AFTER it (seq=2, seq=3) with backfilled=True.
        await append_first_seen_entry(
            session,
            signer=signer,
            artifact_id=live_cand_id,
            lane="agent",
            source_sha256=shared_sha,
            tree_sha256="b" * 64,
            owner_key="5SyntheticOwnCold00000000000000000000000000000001",
            uploaded_at=t_live,
            backfilled=False,
        )
        await append_first_seen_entry(
            session,
            signer=signer,
            artifact_id=other_source_id,
            lane="agent",
            source_sha256=shared_sha,
            tree_sha256="b" * 64,
            owner_key="5SyntheticOtherCold000000000000000000000000000002",
            uploaded_at=t_mid,
            backfilled=True,
        )
        await append_first_seen_entry(
            session,
            signer=signer,
            artifact_id=own_historical_id,
            lane="agent",
            source_sha256=shared_sha,
            tree_sha256="b" * 64,
            owner_key="5SyntheticOwnCold00000000000000000000000000000001",
            uploaded_at=t0,
            backfilled=True,
        )
        cp = await publish_first_seen_checkpoint(session, signer=signer, now=t_live)
        assert cp is not None and cp.tree_size == 3

    # 1. Idle checkpoint poll checks max(seq) and does NOT scan all entries.
    sql_log: list[str] = []

    def _capture(_conn, _cursor, statement, _params, _ctx, _many):
        sql_log.append(statement)

    async with session_maker() as session:
        sync_engine = session.get_bind()
        event.listen(sync_engine, "before_cursor_execute", _capture)
        try:
            async with session.begin():
                assert (
                    await publish_first_seen_checkpoint(session, signer=signer) is None
                )
        finally:
            event.remove(sync_engine, "before_cursor_execute", _capture)

    assert not any("first_seen_log_entries.leaf_hash" in q for q in sql_log), (
        f"idle checkpoint scanned leaf hashes: {sql_log}"
    )

    # 2. Multi-entry proof lookup scans leaf_hash ONCE for all 3 matching rows.
    sql_log.clear()
    app = _make_app(
        session_maker,
        first_seen_enabled=True,
        chain_mock=_make_chain_mock([]),
    )
    async with session_maker() as session:
        sync_engine = session.get_bind()
        event.listen(sync_engine, "before_cursor_execute", _capture)
        try:
            async with AsyncClient(
                transport=ASGITransport(app=app), base_url="http://test"
            ) as client:
                resp = await client.get(
                    f"/api/v1/admin/first-seen/proof?source_sha256={shared_sha}",
                    headers={"Authorization": f"Bearer {_ADMIN_TOKEN}"},
                )
        finally:
            event.remove(sync_engine, "before_cursor_execute", _capture)

    assert resp.status_code == 200
    body = resp.json()
    assert body["total_matches"] == 3
    assert len(body["matches"]) == 3
    assert all(m["verified"] is True for m in body["matches"])
    assert [m["leaf"]["backfilled"] for m in body["matches"]] == [False, True, True]
    leaf_scans = [
        q for q in sql_log if q.startswith("SELECT first_seen_log_entries.leaf_hash ")
    ]
    assert len(leaf_scans) == 1

    # 3. Backfilled rows (seq=2, seq=3) do NOT get treated as newer than live
    #    cand (seq=1): both earlier selection AND own_history suppression still
    #    respect upload chronology, so own_historical_id (t0) suppresses
    #    other_source_id (t_mid) for live_cand_id (t_live)!
    sql_log.clear()
    async with session_maker() as session:
        sync_engine = session.get_bind()
        event.listen(sync_engine, "before_cursor_execute", _capture)
        try:
            live_agent = await session.get(Agent, live_cand_id)
            assert live_agent is not None
            sources = await eligible_sources(
                session, live_agent, use_first_seen_authority=True
            )
            ctx = await load_context(session, live_agent, use_first_seen_authority=True)
        finally:
            event.remove(sync_engine, "before_cursor_execute", _capture)

    assert set(sources) == {own_historical_id, other_source_id}
    assert ctx is not None
    # Backfilled rows carry first_seen_seq=None so timestamp order governs them.
    by_id = {o.agent_id: o for o in ctx.others}
    assert by_id[own_historical_id].first_seen_seq is None
    assert by_id[other_source_id].first_seen_seq is None
    assert ctx.candidate.first_seen_seq == 1
    full_others = [
        o.__class__(**{**o.__dict__, "keys": frozenset(ctx.overlaps[o.agent_id])})
        for o in ctx.others
    ]
    signal = evaluate(ctx.candidate, full_others, threshold=40.0)
    # Own earlier historical agent (t0 < t_mid) suppresses the overlap!
    assert signal.flagged is False
    # 4. eligible_sources used a SQL NOT EXISTS subquery on first_seen_log_entries.
    assert any(
        "first_seen_log_entries.artifact_id" in q and "NOT (EXISTS (SELECT" in q
        for q in sql_log
    ), f"expected NOT EXISTS subquery in sql_log: {sql_log}"

    # 5. Concurrent backfill no-ops are excluded from the reported appended count.
    import importlib.util
    from pathlib import Path

    script_path = Path(__file__).parents[4] / "scripts" / "backfill_first_seen_log.py"
    spec = importlib.util.spec_from_file_location(
        "backfill_first_seen_log", script_path
    )
    assert spec is not None and spec.loader is not None
    backfill_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(backfill_mod)

    fresh_id = uuid.uuid4()
    legacy_upper_id = uuid.uuid4()
    batch = [
        # Already logged (simulates concurrent live upload / backfill after snapshot).
        (
            t_live,
            "agent",
            live_cand_id,
            shared_sha,
            "b" * 64,
            "5SyntheticOwnCold00000000000000000000000000000001",
        ),
        # Genuinely new historical row.
        (
            t0,
            "agent",
            fresh_id,
            "e" * 64,
            None,
            "5SyntheticFreshCold000000000000000000000000000003",
        ),
        # Legacy row with uppercase SHA-256 hex digest must normalize cleanly.
        (
            t0,
            "agent",
            legacy_upper_id,
            "F" * 64,
            None,
            "5SyntheticLegacyCold00000000000000000000000000004",
        ),
    ]
    async with session_maker() as session, session.begin():
        appended, cp2 = await backfill_mod.apply_backfill_batch(
            session,
            signer=signer,
            batch=batch,
            publish_checkpoint=True,
        )
    assert appended == 2
    assert cp2 is not None and cp2.tree_size == 5
