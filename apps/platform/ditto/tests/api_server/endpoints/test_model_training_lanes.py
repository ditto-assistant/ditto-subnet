"""Postgres + FastAPI tests for model_training verification lanes (DITTO-3938).

Lane 1 (optimistic eval-first, audit lottery, PoL spot-checks, full-retrain
reproducibility gate, fraud cooldown) and Lane 2 (attested sandbox receipts
that skip retraining, with run_id replay protection).
"""

from __future__ import annotations

import hashlib
import json
import time
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ditto.api_models.model_training import (
    ADAPTER_CONFIG_FILE,
    ADAPTER_MODEL_FILE,
    REJECT_SUBMISSION_CONFIRMATION,
    ROTATE_SEASON_CONFIRMATION,
    ModelTrainingSettings,
    commitment_value,
    file_set_sha256,
    model_training_settings_confirmation,
    signature_payload,
    training_composite_score,
)
from ditto.api_server.model_training_competition import screen_next
from ditto.db.models import (
    MinerDittoLink,
    ModelTrainingPenalty,
    ModelTrainingRun,
    ModelTrainingSubmission,
)
from ditto.model_training_verification import signed_message
from ditto.tests.api_server.endpoints.test_model_training_endpoints import (
    _ADMIN,
    _MINER,
    _SCORER,
    _FakeBundleFetcher,
    _FakeChain,
    fake_chain,  # noqa: F401  (pytest fixture)
)

_WORK = (
    "/api/v1/model-training-scorer/work?scorer_id=gpu-1&scorer_version=0.2&gpu_sku=H200"
)
_IMAGE = "sha256:" + "c" * 64
_KING = (0.60, 0.50)
_WINNER = (0.78, 0.72)
_LOSER = (0.55, 0.45)
_STEPS = 150


def _json_bytes(obj: object) -> bytes:
    return json.dumps(obj, indent=2).encode("utf-8")


def _bundle(
    *,
    checkpoints: bool = False,
    signer: Ed25519PrivateKey | None = None,
    run_id: str = "dta-run-00000001",
    provenance: str = "synthetic trajectories",
) -> tuple[dict[str, bytes], str, str]:
    ds = (
        json.dumps(
            {
                "messages": [
                    {"role": "user", "content": "Find my open Jira tickets."},
                    {"role": "assistant", "content": "Searching Jira now."},
                ]
            }
        )
        + "\n"
    ).encode("utf-8")
    recipe = _json_bytes(
        {
            "schema": "ditto-training-recipe-v1",
            "target_role": "executor",
            "base_id": "qwen3.5-2b",
            "parent_king_id": "base",
            "stages": [
                {
                    "name": "sft-exec",
                    "method": "sft",
                    "dataset_file": "data/sft.jsonl",
                    "steps": _STEPS,
                    "learning_rate": 5e-5,
                    "target_modules": ["q_proj", "v_proj"],
                }
            ],
        }
    )
    cfg = _json_bytes({"r": 32, "lora_alpha": 64})
    model = b"submitted-adapter-weights"
    files: dict[str, bytes] = {
        "recipe.json": recipe,
        "data/sft.jsonl": ds,
        ADAPTER_CONFIG_FILE: cfg,
        ADAPTER_MODEL_FILE: model,
    }
    if checkpoints:
        files["ckpt/step-50.safetensors"] = b"ckpt-50"
        files["ckpt/step-100.safetensors"] = b"ckpt-100"

    def sha(b: bytes) -> str:
        return hashlib.sha256(b).hexdigest()

    manifest: dict[str, Any] = {
        "schema": "ditto-model-training-manifest-v1",
        "track": "model_training",
        "target_role": "executor",
        "base_id": "qwen3.5-2b",
        "kind": "recipe_data_weights",
        "recipe_file": "recipe.json",
        "files": [
            {"path": p, "sha256": sha(b), "bytes": len(b)} for p, b in files.items()
        ],
        "license": "apache-2.0",
        "data_provenance_attestation": provenance,
    }
    if checkpoints:
        manifest["checkpoints"] = {
            "every_n_steps": 50,
            "entries": [
                {
                    "step": step,
                    "stage": "sft-exec",
                    "path": path,
                    "sha256": sha(files[path]),
                    "loss": loss,
                    "data_seed": 42,
                    "batch_offset": step * 16,
                }
                for step, path, loss in (
                    (50, "ckpt/step-50.safetensors", 1.4),
                    (100, "ckpt/step-100.safetensors", 1.1),
                    (150, ADAPTER_MODEL_FILE, 0.9),
                )
            ],
        }
    if signer is not None:
        now = int(time.time())
        receipt: dict[str, object] = {
            "schema": "ditto-training-attestation-v1",
            "issuer": "ditto-compute-router",
            "kid": "dta-test",
            "run_id": run_id,
            "hotkey": _MINER.ss58_address,
            "issued_at": now - 60,
            "expires_at": now + 86_400,
            "container_image_digest": _IMAGE,
            "gpu_sku": "NVIDIA H200",
            "base_id": "qwen3.5-2b",
            "base_revision": "15852e8c163646a192a3572f9f7b7a05a170e1c9",
            "parent_king_id": "base",
            "recipe_sha256": sha(recipe),
            "dataset_sha256": file_set_sha256({"data/sft.jsonl": sha(ds)}),
            "adapter_config_sha256": sha(cfg),
            "adapter_model_sha256": sha(model),
            "weights_sha256": file_set_sha256(
                {ADAPTER_CONFIG_FILE: sha(cfg), ADAPTER_MODEL_FILE: sha(model)}
            ),
            "network_isolated": True,
            "trainer_version": "dta-trainer/1.0.0",
            "total_steps": _STEPS,
            "wall_seconds": 900,
        }
        manifest["attestation"] = {
            "receipt": receipt,
            "signature": signer.sign(signed_message(receipt)).hex(),
        }
    raw = json.dumps(manifest, sort_keys=True)
    files["training-manifest.json"] = raw.encode("utf-8")
    return files, raw, sha(raw.encode("utf-8"))


async def _configure(
    client: httpx.AsyncClient, settings: ModelTrainingSettings
) -> None:
    current = (
        await client.get("/api/v1/admin/model-training/settings", headers=_ADMIN)
    ).json()
    resp = await client.post(
        "/api/v1/admin/model-training/settings",
        headers=_ADMIN,
        json={
            "scope": "*",
            "expected_revision": current["effective"]["revision"],
            "settings": settings.model_dump(mode="json"),
            "reason": "Configure verification lanes for test",
            "actor": "peyton@omniaura.ai",
            "confirmation": model_training_settings_confirmation(settings.mode),
        },
    )
    assert resp.status_code == 201, resp.text
    rot = await client.post(
        "/api/v1/admin/model-training/seasons/rotate",
        headers=_ADMIN,
        json={
            "reason": "Open a season for lane tests",
            "actor": "peyton@omniaura.ai",
            "confirmation": ROTATE_SEASON_CONFIRMATION,
        },
    )
    assert rot.status_code == 201, rot.text


async def _link(session_maker: async_sessionmaker[AsyncSession]) -> None:
    async with session_maker() as session:
        session.add(
            MinerDittoLink(
                miner_hotkey=_MINER.ss58_address,
                miner_coldkey="5MinerColdkeyPlaceholderXXXXXXXXXXXXXXXXXXXXX01",
                ditto_user_id="ditto-user-bob",
                ditto_email="bob@example.com",
                linked_via="dashboard",
                credits_spend_enabled=True,
            )
        )
        await session.commit()


async def _submit(
    client: httpx.AsyncClient,
    chain: _FakeChain,
    manifest_raw: str,
    manifest_sha: str,
) -> httpx.Response:
    chain.commitments[_MINER.ss58_address] = (5_999_900, commitment_value(manifest_sha))
    ts = int(time.time())
    nonce = uuid4()
    hf_repo, rev = "miner/weights-lane", "e" * 40
    sig = _MINER.sign(
        signature_payload(
            hotkey=_MINER.ss58_address,
            hf_repo=hf_repo,
            revision=rev,
            manifest_sha256=manifest_sha,
            ts=ts,
            nonce=nonce,
        )
    ).hex()
    return await client.post(
        "/api/v1/model-training/submissions",
        json={
            "hotkey": _MINER.ss58_address,
            "hf_repo": hf_repo,
            "revision": rev,
            "manifest_raw": manifest_raw,
            "manifest_sha256": manifest_sha,
            "ts": ts,
            "nonce": str(nonce),
            "signature": sig,
        },
    )


def _result(
    work: dict[str, Any], scores: tuple[float, float], **extra: Any
) -> dict[str, Any]:
    pub, hold = scores
    comp = training_composite_score(pub, hold)
    return {
        "run_id": work["run_id"],
        "lease_id": work["lease_id"],
        "scorer_id": "gpu-1",
        "scorer_version": "0.2",
        "gpu_sku": "H200",
        "training_score_version": 1,
        "public_score": pub,
        "holdout_score": hold,
        "score": comp,
        "per_seed": [
            {"seed": s, "public_score": pub, "holdout_score": hold, "score": comp}
            for s in work["seeds"]
        ],
        **extra,
    }


_CANDIDATE_EXTRA = {"paired_z": 3.2, "kl_tok": 0.04, "recitation_share": 0.01}


async def _lease(client: httpx.AsyncClient) -> dict[str, Any] | None:
    resp = await client.get(_WORK, headers=_SCORER)
    if resp.status_code == 204:
        return None
    assert resp.status_code == 200, resp.text
    return resp.json()


async def _score_king(client: httpx.AsyncClient) -> None:
    """Score every allowlisted base's King reference run (leased first)."""
    for _ in ModelTrainingSettings().base_allowlist:
        work = await _lease(client)
        assert work is not None and work["kind"] == "reference"
        assert work["work_kind"] == "eval_only"
        res = await client.post(
            "/api/v1/model-training-scorer/results",
            headers=_SCORER,
            json=_result(work, _KING),
        )
        assert res.status_code == 200, res.text


async def _submit_and_screen(
    client: httpx.AsyncClient,
    chain: _FakeChain,
    session_maker: async_sessionmaker[AsyncSession],
    files: dict[str, bytes],
    raw: str,
    sha: str,
) -> dict[str, Any]:
    resp = await _submit(client, chain, raw, sha)
    assert resp.status_code == 201, resp.text
    assert await screen_next(session_maker, fetcher=_FakeBundleFetcher(files))
    return resp.json()["submission"]


async def _submission(
    session_maker: async_sessionmaker[AsyncSession], submission_id: str
) -> ModelTrainingSubmission:
    async with session_maker() as session:
        row = await session.get(ModelTrainingSubmission, submission_id)
        assert row is not None
        return row


@pytest.mark.asyncio
async def test_lane1_non_candidate_is_scored_without_any_training(
    client: httpx.AsyncClient,
    fake_chain: _FakeChain,  # noqa: F811
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    await _configure(
        client,
        ModelTrainingSettings(
            mode="shadow", optimistic_eval_enabled=True, audit_sample_rate=0.0
        ),
    )
    await _link(session_maker)
    files, raw, sha = _bundle()
    sub = await _submit_and_screen(client, fake_chain, session_maker, files, raw, sha)
    await _score_king(client)

    work = await _lease(client)
    assert work is not None
    assert work["work_kind"] == "eval_only"
    assert work["submission"]["verification_lane"] == "optimistic"
    weights = work["submission"]["weights_sha256"]
    # The scorer must confirm which adapter it evaluated.
    missing = await client.post(
        "/api/v1/model-training-scorer/results",
        headers=_SCORER,
        json=_result(work, _LOSER, **_CANDIDATE_EXTRA),
    )
    assert missing.status_code == 422
    res = await client.post(
        "/api/v1/model-training-scorer/results",
        headers=_SCORER,
        json=_result(
            work, _LOSER, evaluated_weights_sha256=weights, **_CANDIDATE_EXTRA
        ),
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["verification_status"] == "skipped"
    assert body["next_work_kind"] is None
    assert body["eligible"] is False
    assert await _lease(client) is None  # zero training GPU spent

    row = await _submission(session_maker, sub["submission_id"])
    assert row.status == "scored"
    assert row.audit_selected is False
    async with session_maker() as session:
        kinds = (
            await session.scalars(
                select(ModelTrainingRun.work_kind).where(
                    ModelTrainingRun.submission_id == row.submission_id
                )
            )
        ).all()
    assert kinds == ["eval_only"]


@pytest.mark.asyncio
async def test_lane1_candidate_spot_check_then_full_retrain_crowns(
    client: httpx.AsyncClient,
    fake_chain: _FakeChain,  # noqa: F811
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    await _configure(
        client,
        ModelTrainingSettings(
            mode="shadow",
            optimistic_eval_enabled=True,
            audit_sample_rate=0.0,
            verification_mode="spot_check_then_full_crown",
            pol_segments=2,
        ),
    )
    await _link(session_maker)
    files, raw, sha = _bundle(checkpoints=True)
    sub = await _submit_and_screen(client, fake_chain, session_maker, files, raw, sha)
    await _score_king(client)

    work = await _lease(client)
    assert work is not None and work["work_kind"] == "eval_only"
    weights = work["submission"]["weights_sha256"]
    res = await client.post(
        "/api/v1/model-training-scorer/results",
        headers=_SCORER,
        json=_result(
            work, _WINNER, evaluated_weights_sha256=weights, **_CANDIDATE_EXTRA
        ),
    )
    assert res.status_code == 200, res.text
    assert res.json()["next_work_kind"] == "verify_spot_check"
    assert res.json()["verification_status"] == "pending"
    # Not crown-eligible until verified, even though it beats the King.
    assert res.json()["eligible"] is False
    board = (await client.get("/api/v1/model-training/board")).json()
    assert board["entries"][0]["eligible"] is False
    assert board["entries"][0]["verification_status"] == "pending"

    spot = await _lease(client)
    assert spot is not None and spot["work_kind"] == "verify_spot_check"
    segments = spot["verification"]["segments"]
    assert len(segments) == 2
    assert spot["verification"]["submitted_weights_sha256"] == weights
    wrong_endpoint = await client.post(
        "/api/v1/model-training-scorer/results",
        headers=_SCORER,
        json=_result(spot, _WINNER),
    )
    assert wrong_endpoint.status_code == 409
    spot_res = await client.post(
        "/api/v1/model-training-scorer/spot-check-results",
        headers=_SCORER,
        json={
            "run_id": spot["run_id"],
            "lease_id": spot["lease_id"],
            "scorer_id": "gpu-1",
            "scorer_version": "0.2",
            "gpu_sku": "H200",
            "segments": [
                {
                    "start_step": seg["start_step"],
                    "end_step": seg["end_step"],
                    "cosine": 0.997,
                    "rel_l2": 0.02,
                    "loss_delta": 0.01,
                }
                for seg in segments
            ],
        },
    )
    assert spot_res.status_code == 200, spot_res.text
    assert spot_res.json()["passed"] is True
    assert spot_res.json()["next_work_kind"] == "verify_full_retrain"

    retrain = await _lease(client)
    assert retrain is not None and retrain["work_kind"] == "verify_full_retrain"
    assert retrain["verification"]["source_score"] == pytest.approx(
        training_composite_score(*_WINNER)
    )
    retrained = (_WINNER[0] - 0.005, _WINNER[1] - 0.005)
    no_probe = await client.post(
        "/api/v1/model-training-scorer/results",
        headers=_SCORER,
        json=_result(retrain, retrained, **_CANDIDATE_EXTRA),
    )
    assert no_probe.status_code == 422
    done = await client.post(
        "/api/v1/model-training-scorer/results",
        headers=_SCORER,
        json=_result(retrain, retrained, probe_kl_tok=0.004, **_CANDIDATE_EXTRA),
    )
    assert done.status_code == 200, done.text
    assert done.json()["verification_status"] == "verified"
    assert done.json()["eligible"] is True
    assert await _lease(client) is None

    board = (await client.get("/api/v1/model-training/board")).json()
    entry = board["entries"][0]
    assert entry["eligible"] is True and entry["rank"] == 1
    # The board ranks the platform-retrained weights' score.
    assert entry["score"] == pytest.approx(training_composite_score(*retrained))

    detail = (
        await client.get(
            f"/api/v1/admin/model-training/submissions/{sub['submission_id']}",
            headers=_ADMIN,
        )
    ).json()
    kinds = sorted(r["work_kind"] for r in detail["runs"])
    assert kinds == ["eval_only", "verify_full_retrain", "verify_spot_check"]
    assert detail["submission"]["verification_status"] == "verified"
    assert detail["coldkey"] == "5MinerColdkeyPlaceholderXXXXXXXXXXXXXXXXXXXXX01"


@pytest.mark.asyncio
async def test_lane1_reproducibility_mismatch_rejects_and_cools_down(
    client: httpx.AsyncClient,
    fake_chain: _FakeChain,  # noqa: F811
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    await _configure(
        client,
        ModelTrainingSettings(
            mode="shadow",
            optimistic_eval_enabled=True,
            audit_sample_rate=0.0,
            verification_mode="full_retrain",
            upload_cooldown_seconds=60,
        ),
    )
    await _link(session_maker)
    files, raw, sha = _bundle()
    sub = await _submit_and_screen(client, fake_chain, session_maker, files, raw, sha)
    await _score_king(client)

    work = await _lease(client)
    assert work is not None
    weights = work["submission"]["weights_sha256"]
    res = await client.post(
        "/api/v1/model-training-scorer/results",
        headers=_SCORER,
        json=_result(
            work, _WINNER, evaluated_weights_sha256=weights, **_CANDIDATE_EXTRA
        ),
    )
    assert res.json()["next_work_kind"] == "verify_full_retrain"

    retrain = await _lease(client)
    assert retrain is not None and retrain["work_kind"] == "verify_full_retrain"
    # Retraining the declared recipe+data lands near the King: the submitted
    # adapter did not come from this dataset.
    bad = await client.post(
        "/api/v1/model-training-scorer/results",
        headers=_SCORER,
        json=_result(retrain, _KING, probe_kl_tok=0.4, **_CANDIDATE_EXTRA),
    )
    assert bad.status_code == 200, bad.text
    assert bad.json()["status"] == "failed"
    assert bad.json()["submission_status"] == "rejected"
    assert bad.json()["verification_status"] == "failed"

    row = await _submission(session_maker, sub["submission_id"])
    assert row.status == "rejected"
    assert row.reject_reason is not None
    assert row.reject_reason.startswith("reproducibility_mismatch")
    async with session_maker() as session:
        penalty = await session.scalar(
            select(ModelTrainingPenalty).where(
                ModelTrainingPenalty.submission_id == row.submission_id
            )
        )
        assert penalty is not None
        assert penalty.coldkey == "5MinerColdkeyPlaceholderXXXXXXXXXXXXXXXXXXXXX01"
        await session.execute(
            update(ModelTrainingSubmission).values(
                created_at=datetime.now(UTC) - timedelta(hours=1)
            )
        )
        await session.commit()

    files2, raw2, sha2 = _bundle(provenance="second try")
    blocked = await _submit(client, fake_chain, raw2, sha2)
    assert blocked.status_code == 403
    assert "reproducibility cooldown" in blocked.text


@pytest.mark.asyncio
async def test_lane2_attested_sandbox_skips_retraining_and_blocks_replay(
    client: httpx.AsyncClient,
    fake_chain: _FakeChain,  # noqa: F811
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    key = Ed25519PrivateKey.generate()
    settings = ModelTrainingSettings.model_validate(
        {
            "mode": "shadow",
            "upload_cooldown_seconds": 60,
            "attested_sandbox_enabled": True,
            "attestation_public_keys": [
                {
                    "kid": "dta-test",
                    "issuer": "ditto-compute-router",
                    "public_key": key.public_key().public_bytes_raw().hex(),
                }
            ],
            "attestation_image_allowlist": [_IMAGE],
        }
    )
    await _configure(client, settings)
    terms = (await client.get("/api/v1/model-training/upload-terms")).json()
    assert terms["attested_sandbox_enabled"] is True
    assert terms["attestation_image_allowlist"] == [_IMAGE]
    await _link(session_maker)

    # A receipt signed by an untrusted key fails fast at submit time.
    _, raw_bad, sha_bad = _bundle(signer=Ed25519PrivateKey.generate())
    refused = await _submit(client, fake_chain, raw_bad, sha_bad)
    assert refused.status_code == 422
    assert "attestation_bad_signature" in refused.text

    files, raw, sha = _bundle(signer=key)
    sub = await _submit_and_screen(client, fake_chain, session_maker, files, raw, sha)
    row = await _submission(session_maker, sub["submission_id"])
    assert row.verification_lane == "attested"
    assert row.verification_status == "verified"
    assert row.attestation_run_id == "dta-run-00000001"
    await _score_king(client)

    work = await _lease(client)
    assert work is not None and work["work_kind"] == "eval_only"
    weights = work["submission"]["weights_sha256"]
    res = await client.post(
        "/api/v1/model-training-scorer/results",
        headers=_SCORER,
        json=_result(
            work, _WINNER, evaluated_weights_sha256=weights, **_CANDIDATE_EXTRA
        ),
    )
    assert res.status_code == 200, res.text
    assert res.json()["eligible"] is True  # crown-eligible on one evaluation
    assert res.json()["next_work_kind"] is None
    assert await _lease(client) is None  # 1.0x GPU: no retrain, no spot-check

    # Replaying the same sandbox run_id after the first is rejected fails.
    reject = await client.post(
        f"/api/v1/admin/model-training/submissions/{sub['submission_id']}/reject",
        headers=_ADMIN,
        json={
            "expected_status": "scored",
            "reason": "Operator test of attestation replay",
            "actor": "peyton@omniaura.ai",
            "confirmation": REJECT_SUBMISSION_CONFIRMATION,
        },
    )
    assert reject.status_code == 200, reject.text
    async with session_maker() as session:
        await session.execute(
            update(ModelTrainingSubmission).values(
                created_at=datetime.now(UTC) - timedelta(hours=1)
            )
        )
        await session.commit()
    files2, raw2, sha2 = _bundle(signer=key, provenance="replayed")
    sub2 = await _submit_and_screen(
        client, fake_chain, session_maker, files2, raw2, sha2
    )
    row2 = await _submission(session_maker, sub2["submission_id"])
    assert row2.status == "rejected"
    assert row2.reject_reason is not None
    assert row2.reject_reason.startswith("attestation_replay")


@pytest.mark.asyncio
async def test_eval_only_is_not_stranded_by_an_abandoned_reference_run(
    client: httpx.AsyncClient,
    fake_chain: _FakeChain,  # noqa: F811
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    await _configure(
        client,
        ModelTrainingSettings(
            mode="shadow", optimistic_eval_enabled=True, audit_sample_rate=0.0
        ),
    )
    await _link(session_maker)
    files, raw, sha = _bundle()
    await _submit_and_screen(client, fake_chain, session_maker, files, raw, sha)
    async with session_maker() as session:
        await session.execute(
            update(ModelTrainingRun)
            .where(ModelTrainingRun.kind == "reference")
            .values(
                status="abandoned",
                finished_at=datetime.now(UTC),
                fault="infra: lease expired past max_attempts",
            )
        )
        await session.commit()
    work = await _lease(client)
    assert work is not None
    assert work["kind"] == "submission" and work["work_kind"] == "eval_only"


@pytest.mark.asyncio
async def test_legacy_weights_manifest_still_leases_retrain_work(
    client: httpx.AsyncClient,
    fake_chain: _FakeChain,  # noqa: F811
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    await _configure(client, ModelTrainingSettings(mode="shadow"))
    await _link(session_maker)
    files, raw, sha = _bundle()
    sub = await _submit_and_screen(client, fake_chain, session_maker, files, raw, sha)
    await _score_king(client)
    # A row admitted before adapter files were required in the manifest.
    async with session_maker() as session:
        row = await session.get(ModelTrainingSubmission, sub["submission_id"])
        assert row is not None
        legacy: dict[str, Any] = dict(row.manifest)
        legacy["files"] = [
            f
            for f in legacy["files"]
            if f["path"] not in (ADAPTER_CONFIG_FILE, ADAPTER_MODEL_FILE)
        ]
        row.manifest = legacy
        await session.commit()
    work = await _lease(client)
    assert work is not None
    assert work["work_kind"] == "train_and_eval"
    assert work["submission"]["weights_sha256"] is None
