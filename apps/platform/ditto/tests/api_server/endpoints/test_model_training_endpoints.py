"""End-to-end Postgres + FastAPI integration tests for the ``model_training`` lane."""

from __future__ import annotations

import hashlib
import json
import time
from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import bittensor
import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ditto.api_models.model_training import (
    ROTATE_SEASON_CONFIRMATION,
    ModelTrainingSettings,
    commitment_value,
    model_training_settings_confirmation,
    signature_payload,
    training_composite_score,
)
from ditto.api_server.dependencies import get_chain_client, get_session
from ditto.api_server.model_training_competition import (
    screen_next,
    sync_crowned_releases,
)
from ditto.chain.models import BlockInfo, HotkeyCommitment, NeuronInfo
from ditto.db.models import MinerDittoLink, ModelTrainingSubmission
from ditto.tests.api_server.conftest import answer_registration_from_neurons
from ditto.tests.api_server.endpoints.test_scoring import _KEYPAIR as _VALIDATOR
from ditto.tests.api_server.endpoints.test_scoring import _ledger_headers

_ADMIN_TOKEN = "test-admin-token-at-least-32-characters"
_SCORER_TOKEN = "test-model-training-scorer-token-32-char"
_ADMIN = {"Authorization": f"Bearer {_ADMIN_TOKEN}"}
_SCORER = {"Authorization": f"Bearer {_SCORER_TOKEN}"}
_MINER = bittensor.Keypair.create_from_uri("//Bob")
_BLOCK_HASH = "0x" + "ab" * 32


class _FakeChain:
    def __init__(self) -> None:
        self.commitments: dict[str, tuple[int, str]] = {}
        self.block = BlockInfo(number=6_000_000, hash=_BLOCK_HASH)
        self.mock = MagicMock()
        self.mock.get_recent_neurons = AsyncMock(
            return_value=[
                NeuronInfo(
                    hotkey=_VALIDATOR.ss58_address,
                    coldkey="5ValidatorColdkeyPlaceholderXXXXXXXXXXXXXXXXXXXX",
                    uid=0,
                    stake=1000.0,
                    validator_permit=True,
                ),
                NeuronInfo(
                    hotkey=_MINER.ss58_address,
                    coldkey="5MinerColdkeyPlaceholderXXXXXXXXXXXXXXXXXXXXX01",
                    uid=1,
                    stake=0.0,
                    validator_permit=False,
                ),
            ]
        )
        answer_registration_from_neurons(self.mock)
        self.mock.get_hotkey_commitment = AsyncMock(side_effect=self._commitment)
        self.mock.get_finalized_block = AsyncMock(side_effect=self._block)

    async def _commitment(self, hotkey: str, netuid: int) -> HotkeyCommitment | None:
        found = self.commitments.get(hotkey)
        if found is None:
            return None
        block, value = found
        return HotkeyCommitment(
            hotkey=hotkey,
            netuid=netuid,
            block=block,
            data=value.encode(),
            read_at_block=self.block.number,
        )

    async def _block(self) -> BlockInfo:
        return self.block


class _FakeBundleFetcher:
    def __init__(self, files: dict[str, bytes]) -> None:
        self._files = files

    def list_files(self, hf_repo: str, revision: str) -> list[str]:
        _ = (hf_repo, revision)
        return list(self._files.keys())

    def download_file(
        self,
        hf_repo: str,
        revision: str,
        path: str,
        dest: Path,
        *,
        max_bytes: int,
    ) -> tuple[int, str]:
        _ = (hf_repo, revision, max_bytes)
        data = self._files[path]
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
        return len(data), hashlib.sha256(data).hexdigest()


def _build_bundle_files() -> tuple[dict[str, bytes], str, str]:
    ds_bytes = (
        json.dumps(
            {
                "messages": [
                    {"role": "user", "content": "Check my latest Jira ticket."},
                    {"role": "assistant", "content": "Searching Jira issues now."},
                ]
            }
        )
        + "\n"
    ).encode("utf-8")
    recipe = {
        "schema": "ditto-training-recipe-v1",
        "target_role": "executor",
        "base_id": "qwen3.5-2b",
        "parent_king_id": "base",
        "stages": [
            {
                "name": "sft-exec",
                "method": "sft",
                "dataset_file": "data/sft.jsonl",
                "steps": 150,
                "learning_rate": 5e-5,
                "warmup_ratio": 0.05,
                "lr_schedule": "cosine",
                "batch_size": 16,
                "max_seq_len": 6144,
                "lora_rank": 32,
                "lora_alpha": 64,
                "lora_dropout": 0.05,
                "target_modules": ["q_proj", "k_proj", "v_proj", "o_proj"],
                "loss_weighting": "assistant_only",
                "kl_coef": 0.0,
                "beta": 0.1,
                "seed": 42,
            }
        ],
        "methodology_notes": (
            "Verified tool-use trajectories with strict schema filtering."
        ),
    }
    recipe_bytes = json.dumps(recipe, indent=2).encode("utf-8")
    manifest = {
        "schema": "ditto-model-training-manifest-v1",
        "track": "model_training",
        "target_role": "executor",
        "base_id": "qwen3.5-2b",
        "kind": "recipe_data",
        "recipe_file": "recipe.json",
        "files": [
            {
                "path": "recipe.json",
                "sha256": hashlib.sha256(recipe_bytes).hexdigest(),
                "bytes": len(recipe_bytes),
            },
            {
                "path": "data/sft.jsonl",
                "sha256": hashlib.sha256(ds_bytes).hexdigest(),
                "bytes": len(ds_bytes),
            },
        ],
        "license": "apache-2.0",
        "data_provenance_attestation": "100% synthetic verified trajectories.",
    }
    manifest_raw = json.dumps(manifest, sort_keys=True)
    manifest_bytes = manifest_raw.encode("utf-8")
    manifest_sha = hashlib.sha256(manifest_bytes).hexdigest()
    return (
        {
            "training-manifest.json": manifest_bytes,
            "recipe.json": recipe_bytes,
            "data/sft.jsonl": ds_bytes,
        },
        manifest_raw,
        manifest_sha,
    )


@pytest.fixture
def fake_chain(
    app: FastAPI, session_maker: async_sessionmaker[AsyncSession]
) -> _FakeChain:
    fake = _FakeChain()
    app.state.config = replace(
        app.state.config,
        admin_api_token=_ADMIN_TOKEN,
        model_training_scorer_token=_SCORER_TOKEN,
    )
    app.state.session_maker = session_maker

    async def _session() -> AsyncIterator[AsyncSession]:
        async with session_maker() as session:
            yield session

    async def _chain() -> MagicMock:
        return fake.mock

    app.dependency_overrides[get_session] = _session
    app.dependency_overrides[get_chain_client] = _chain
    return fake


@pytest.mark.asyncio
async def test_full_model_training_shadow_lifecycle_and_crowned_release(
    client: httpx.AsyncClient,
    fake_chain: _FakeChain,
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    # 1. Default mode is off -> upload terms reports accepting_submissions=False.
    terms = (await client.get("/api/v1/model-training/upload-terms")).json()
    assert terms["mode"] == "off"
    assert terms["accepting_submissions"] is False

    # 2. Admin refuses ditto_credits mode while live billing is unconfigured.
    bad_settings = ModelTrainingSettings(mode="shadow").model_dump(mode="json")
    bad_settings["admission_fee_mode"] = "ditto_credits"
    r_bad = await client.post(
        "/api/v1/admin/model-training/settings",
        headers=_ADMIN,
        json={
            "scope": "*",
            "expected_revision": 0,
            "settings": bad_settings,
            "reason": "Attempt enabling credits without billing config",
            "actor": "peyton@omniaura.ai",
            "confirmation": model_training_settings_confirmation("shadow"),
        },
    )
    assert r_bad.status_code == 422

    # 3. Admin enables shadow mode via whole-object CAS.
    good_settings = ModelTrainingSettings(mode="shadow").model_dump(mode="json")
    good_settings["upload_cooldown_seconds"] = 60
    good_settings["embargo_hours"] = 24
    r_set = await client.post(
        "/api/v1/admin/model-training/settings",
        headers=_ADMIN,
        json={
            "scope": "*",
            "expected_revision": 0,
            "settings": good_settings,
            "reason": "Open shadow model_training competition",
            "actor": "peyton@omniaura.ai",
            "confirmation": model_training_settings_confirmation("shadow"),
        },
    )
    assert r_set.status_code == 201
    assert r_set.json()["revision"] == 1

    # 4. Admin opens Season 1.
    r_rot = await client.post(
        "/api/v1/admin/model-training/seasons/rotate",
        headers=_ADMIN,
        json={
            "reason": "Open Season 1 for shadow evaluation",
            "actor": "peyton@omniaura.ai",
            "confirmation": ROTATE_SEASON_CONFIRMATION,
        },
    )
    assert r_rot.status_code == 201
    season1 = r_rot.json()
    assert season1["season"] == 1
    assert len(season1["seeds"]) == 3
    assert len(season1["seed_strings"]) == 3

    # 5. Unlinked hotkey is rejected with 403 because require_ditto_account_link=True.
    files, manifest_raw, manifest_sha = _build_bundle_files()
    hf_repo = "miner/exec-recipe-v1"
    rev = "a" * 40
    fake_chain.commitments[_MINER.ss58_address] = (
        5_999_900,
        commitment_value(manifest_sha),
    )

    def _signed_submit() -> dict[str, Any]:
        ts = int(time.time())
        nonce = uuid4()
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
        return {
            "hotkey": _MINER.ss58_address,
            "hf_repo": hf_repo,
            "revision": rev,
            "manifest_raw": manifest_raw,
            "manifest_sha256": manifest_sha,
            "ts": ts,
            "nonce": str(nonce),
            "signature": sig,
        }

    r_unlinked = await client.post(
        "/api/v1/model-training/submissions", json=_signed_submit()
    )
    assert r_unlinked.status_code == 403
    assert "linked Ditto account" in r_unlinked.text

    # 6. Link the miner's Ditto account and submit cleanly.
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

    r_sub = await client.post(
        "/api/v1/model-training/submissions", json=_signed_submit()
    )
    assert r_sub.status_code == 201
    sub = r_sub.json()["submission"]
    assert sub["status"] == "screening"
    # Non-crowned submissions stay private on public views!
    assert sub["release_status"] == "private"
    assert sub["public_hf_repo"] is None

    # 7. Run static screening outside DB with fake fetcher -> transitions to queued.
    did_screen = await screen_next(session_maker, fetcher=_FakeBundleFetcher(files))
    assert did_screen is True

    # 8. Scorer leases reference runs first, posts King baseline, then scores sub.
    seeds = season1["seeds"]
    work_url = (
        "/api/v1/model-training-scorer/work"
        "?scorer_id=gpu-1&scorer_version=0.1&gpu_sku=H100"
    )
    scored_submission = False
    for _ in range(4):
        w_resp = await client.get(work_url, headers=_SCORER)
        if w_resp.status_code == 204:
            break
        assert w_resp.status_code == 200
        work = w_resp.json()
        if work["kind"] == "reference":
            pub, hold = 0.60, 0.50
            comp = training_composite_score(pub, hold)
            res = await client.post(
                "/api/v1/model-training-scorer/results",
                headers=_SCORER,
                json={
                    "run_id": work["run_id"],
                    "lease_id": work["lease_id"],
                    "scorer_id": "gpu-1",
                    "scorer_version": "0.1",
                    "gpu_sku": "H100",
                    "training_score_version": 1,
                    "public_score": pub,
                    "holdout_score": hold,
                    "score": comp,
                    "per_seed": [
                        {
                            "seed": s,
                            "public_score": pub,
                            "holdout_score": hold,
                            "score": comp,
                        }
                        for s in seeds
                    ],
                },
            )
            assert res.status_code == 200
        else:
            pub, hold = 0.78, 0.72
            comp = training_composite_score(pub, hold)
            res = await client.post(
                "/api/v1/model-training-scorer/results",
                headers=_SCORER,
                json={
                    "run_id": work["run_id"],
                    "lease_id": work["lease_id"],
                    "scorer_id": "gpu-1",
                    "scorer_version": "0.1",
                    "gpu_sku": "H100",
                    "training_score_version": 1,
                    "public_score": pub,
                    "holdout_score": hold,
                    "score": comp,
                    "paired_z": 3.1,
                    "kl_tok": 0.042,
                    "recitation_share": 0.01,
                    "merged_weights_sha256": "f" * 64,
                    "components": {"tool_pass": 0.78, "holdout_pass": 0.72},
                    "per_seed": [
                        {
                            "seed": s,
                            "public_score": pub,
                            "holdout_score": hold,
                            "score": comp,
                        }
                        for s in seeds
                    ],
                },
            )
            assert res.status_code == 200
            assert res.json()["eligible"] is True
            scored_submission = True
    assert scored_submission is True

    # 9. Verify board & validator shadow ledger show rank 1 eligible!
    board = (await client.get("/api/v1/model-training/board")).json()
    assert len(board["entries"]) == 1
    assert board["entries"][0]["rank"] == 1
    assert board["entries"][0]["eligible"] is True
    assert board["entries"][0]["public_hf_repo"] is None  # not yet crowned & released

    ledger_resp = await client.get(
        "/api/v1/scoring/model-training-ledger", headers=_ledger_headers()
    )
    assert ledger_resp.status_code == 200
    ledger = ledger_resp.json()
    assert ledger["count"] == 1
    assert ledger["entries"][0]["eligible"] is True
    assert ledger["entries"][0]["hotkey"] == _MINER.ss58_address

    # 10. Rotate Season 1 -> Season 2 crowns the leader and promotes it to King!
    r_rot2 = await client.post(
        "/api/v1/admin/model-training/seasons/rotate",
        headers=_ADMIN,
        json={
            "reason": "Close season 1 and crown winning recipe",
            "actor": "peyton@omniaura.ai",
            "confirmation": ROTATE_SEASON_CONFIRMATION,
            "promote_leader_to_king": True,
        },
    )
    assert r_rot2.status_code == 201
    season2 = r_rot2.json()
    assert season2["season"] == 2
    assert season2["king_submission_id"] == sub["submission_id"]

    # Still embargoed -> /releases is empty until embargo passes.
    rel_before = (await client.get("/api/v1/model-training/releases")).json()
    assert rel_before["total"] == 0

    # Advance past 24h embargo and release crowned public dataset+recipe.
    async with session_maker() as session:
        released_count = await sync_crowned_releases(
            session, now=datetime.now(UTC) + timedelta(hours=25)
        )
        await session.commit()
    assert released_count == 1

    rel_after = (await client.get("/api/v1/model-training/releases")).json()
    assert rel_after["total"] == 1
    assert rel_after["releases"][0]["hf_repo"] == hf_repo
    assert rel_after["releases"][0]["recipe"]["stages"][0]["method"] == "sft"
    assert rel_after["releases"][0]["crowned_season"] == 1

    # 11. Regression: a rejected embargoed submission must never be released.
    async with session_maker() as session:
        rej = ModelTrainingSubmission(
            submission_id=uuid4(),
            hotkey=_MINER.ss58_address,
            hf_repo="miner/rejected-embargo",
            revision="b" * 40,
            manifest={"schema": "ditto-model-training-manifest-v1"},
            manifest_sha256="c" * 64,
            target_role="executor",
            base_id="qwen3.5-2b",
            kind="recipe_data",
            commitment_block=6_000_001,
            total_bytes=1024,
            dataset_bytes=512,
            status="rejected",
            reject_reason="duplicate_bundle: rejected after embargo",
            release_status="embargoed",
            release_at=datetime.now(UTC) - timedelta(hours=1),
        )
        session.add(rej)
        await session.commit()
        released_rej = await sync_crowned_releases(session, now=datetime.now(UTC))
        await session.commit()
        assert released_rej == 0
        refreshed = await session.get(ModelTrainingSubmission, rej.submission_id)
        assert refreshed is not None
        assert refreshed.release_status == "embargoed"
        assert refreshed.released_at is None


class _FakeLiveCreditExecutor:
    live = True

    def __init__(self, outcome_status: str = "charged") -> None:
        self.outcome_status = outcome_status
        self.calls: list[dict[str, object]] = []

    async def charge(
        self,
        *,
        ditto_user_id: str,
        amount_microusd: int,
        idempotency_key: str,
        submission_id: object,
    ):
        from ditto.api_server.model_training_competition import CreditChargeOutcome

        self.calls.append(
            {
                "ditto_user_id": ditto_user_id,
                "amount_microusd": amount_microusd,
                "idempotency_key": idempotency_key,
                "submission_id": str(submission_id),
            }
        )
        if self.outcome_status == "charged":
            return CreditChargeOutcome(
                status="charged", external_receipt=f"rcpt:{idempotency_key}"
            )
        return CreditChargeOutcome(
            status=self.outcome_status, error_detail="insufficient balance"
        )


@pytest.mark.asyncio
async def test_credit_fee_requires_linked_account_and_settles_before_admitting(
    app: FastAPI,
    client: httpx.AsyncClient,
    fake_chain: _FakeChain,
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    _files, manifest_raw, manifest_sha = _build_bundle_files()
    hf_repo = "miner/credits-test"
    revision = "d" * 40
    fake_chain.commitments[_MINER.ss58_address] = (
        6_100_000,
        commitment_value(manifest_sha),
    )
    executor = _FakeLiveCreditExecutor(outcome_status="charged")
    app.state.model_training_credit_executor = executor

    # Enable ditto_credits fee (requires linked Ditto account).
    s = ModelTrainingSettings(mode="shadow").model_dump(mode="json")
    s["require_ditto_account_link"] = True
    s["admission_fee_mode"] = "ditto_credits"
    s["admission_fee_microusd"] = 5_000_000
    s["upload_cooldown_seconds"] = 60
    r_cfg = await client.post(
        "/api/v1/admin/model-training/settings",
        headers=_ADMIN,
        json={
            "scope": "*",
            "expected_revision": 0,
            "settings": s,
            "reason": "Enable ditto_credits fee test",
            "actor": "peyton@omniaura.ai",
            "confirmation": model_training_settings_confirmation("shadow"),
        },
    )
    assert r_cfg.status_code == 201, r_cfg.text

    def _signed_submit() -> dict[str, object]:
        ts = int(time.time())
        nonce = uuid4()
        sig = _MINER.sign(
            signature_payload(
                hotkey=_MINER.ss58_address,
                hf_repo=hf_repo,
                revision=revision,
                manifest_sha256=manifest_sha,
                ts=ts,
                nonce=nonce,
            )
        ).hex()
        return {
            "hotkey": _MINER.ss58_address,
            "hf_repo": hf_repo,
            "revision": revision,
            "manifest_raw": manifest_raw,
            "manifest_sha256": manifest_sha,
            "ts": ts,
            "nonce": str(nonce),
            "signature": sig,
        }

    # Public submission-terms must expose model_training with fee required=True.
    r_terms = await client.get("/api/v1/public/submission-terms/model_training")
    assert r_terms.status_code == 200, r_terms.text
    assert r_terms.json()["deliverable"]["kind"] == "model_training_bundle"
    assert r_terms.json()["fee"]["required"] is True

    # Unlinked hotkey must be rejected even with require_ditto_account_link=False.
    r_unlinked = await client.post(
        "/api/v1/model-training/submissions", json=_signed_submit()
    )
    assert r_unlinked.status_code == 403

    # Link the hotkey.
    async with session_maker() as session:
        session.add(
            MinerDittoLink(
                miner_hotkey=_MINER.ss58_address,
                miner_coldkey="5MinerColdkeyPlaceholderXXXXXXXXXXXXXXXXXXXXX02",
                ditto_user_id="ditto-user-alice",
                ditto_email="alice@example.com",
                linked_via="dashboard",
                credits_spend_enabled=True,
            )
        )
        await session.commit()

    from sqlalchemy import update

    from ditto.db.models import ModelTrainingCreditCharge

    async def _expire_cooldown() -> None:
        async with session_maker() as session:
            await session.execute(
                update(ModelTrainingSubmission).values(
                    created_at=datetime.now(UTC) - timedelta(seconds=120)
                )
            )
            await session.commit()

    # Failed charge returns 402 and rejects the submission instead of admitting it.
    executor.outcome_status = "failed"
    r_fail = await client.post(
        "/api/v1/model-training/submissions", json=_signed_submit()
    )
    assert r_fail.status_code == 402
    await _expire_cooldown()

    # Uncertain charge returns 503, rejects submission, and marks refund_pending.
    executor.outcome_status = "uncertain"
    r_unc = await client.post(
        "/api/v1/model-training/submissions", json=_signed_submit()
    )
    assert r_unc.status_code == 503
    await _expire_cooldown()

    # Charged outcome returns 201 with settled credit_charge.status == "charged".
    executor.outcome_status = "charged"
    r_ok = await client.post(
        "/api/v1/model-training/submissions", json=_signed_submit()
    )
    assert r_ok.status_code == 201, r_ok.text
    body = r_ok.json()
    assert body["submission"]["status"] == "screening"
    assert body["credit_charge"]["status"] == "charged"
    assert body["credit_charge"]["external_receipt"].startswith("rcpt:")
    assert len(executor.calls) == 3

    async with session_maker() as session:
        from sqlalchemy import select

        statuses = sorted(
            (await session.scalars(select(ModelTrainingCreditCharge.status))).all()
        )
        assert statuses == ["charged", "failed", "refund_pending"]
