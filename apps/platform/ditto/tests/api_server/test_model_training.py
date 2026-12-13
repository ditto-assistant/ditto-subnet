"""Tests for model_training wire models, static screening, and crown gate."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from uuid import uuid4

import pytest
from pydantic import ValidationError

from ditto.api_models.model_training import (
    AdminModelTrainingSettingsRequest,
    ModelTrainingLedgerEntry,
    ModelTrainingLedgerResponse,
    ModelTrainingSettings,
    commitment_value,
    is_crown_eligible,
    model_training_settings_confirmation,
    season_seeds,
    signature_payload,
    training_composite_score,
)
from ditto.api_models.track_share_settings import (
    KNOWN_TRACKS,
    PAYABLE_TRACKS,
    TrackShareSettings,
)
from ditto.model_training_artifacts import (
    ArtifactRejected,
    compute_dataset_overlap,
    parse_manifest,
    screen_local_bundle,
)


def _make_bundle(
    tmp_path: Path, *, rows: list[dict], extra_file: str | None = None
) -> tuple[str, str]:
    (tmp_path / "data").mkdir(parents=True, exist_ok=True)
    ds_path = tmp_path / "data" / "sft.jsonl"
    ds_bytes = "".join(json.dumps(r) + "\n" for r in rows).encode("utf-8")
    ds_path.write_bytes(ds_bytes)

    recipe = {
        "schema": "ditto-training-recipe-v1",
        "target_role": "executor",
        "base_id": "qwen3.5-2b",
        "parent_king_id": "base",
        "stages": [
            {
                "name": "sft-real",
                "method": "sft",
                "dataset_file": "data/sft.jsonl",
                "steps": 120,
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
        "methodology_notes": "Clean real-account SFT stage.",
    }
    recipe_bytes = json.dumps(recipe, indent=2).encode("utf-8")
    (tmp_path / "recipe.json").write_bytes(recipe_bytes)

    files = [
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
    ]
    if extra_file:
        p = tmp_path / extra_file
        p.write_bytes(b"print('hi')\n")
        files.append(
            {
                "path": extra_file,
                "sha256": hashlib.sha256(b"print('hi')\n").hexdigest(),
                "bytes": len(b"print('hi')\n"),
            }
        )

    manifest = {
        "schema": "ditto-model-training-manifest-v1",
        "track": "model_training",
        "target_role": "executor",
        "base_id": "qwen3.5-2b",
        "kind": "recipe_data",
        "recipe_file": "recipe.json",
        "files": files,
        "license": "apache-2.0",
        "data_provenance_attestation": (
            "Synthetic + verified DittoBench v19 trajectories."
        ),
    }
    manifest_raw = json.dumps(manifest, sort_keys=True)
    manifest_sha = hashlib.sha256(manifest_raw.encode("utf-8")).hexdigest()
    (tmp_path / "training-manifest.json").write_text(manifest_raw, encoding="utf-8")
    return manifest_raw, manifest_sha


def test_model_training_track_is_known_but_not_payable() -> None:
    assert "model_training" in KNOWN_TRACKS
    assert "model_training" not in PAYABLE_TRACKS
    with pytest.raises(ValidationError, match="no shipped validator pays"):
        TrackShareSettings(track_shares_bps={"memory": 9000, "model_training": 1000})
    # Zero share is allowed
    ok = TrackShareSettings(track_shares_bps={"memory": 10000, "model_training": 0})
    assert ok.track_shares_bps == {"memory": 10000, "model_training": 0}


def test_wire_models_ignore_unknown_fields() -> None:
    settings = ModelTrainingSettings.model_validate(
        {"mode": "shadow", "future_flag": True}
    )
    assert settings.mode == "shadow"
    ledger = ModelTrainingLedgerResponse.model_validate(
        {
            "mode": "future_mode",
            "unknown_key": 123,
            "entries": [
                {
                    "hotkey": "5FHneW46xGXgs5mUiveU4sbTyGBzmstUspZC92UhjJM694ty",
                    "submission_id": str(uuid4()),
                    "score": 0.72,
                    "eligible": True,
                    "commitment_block": 100,
                    "season": 1,
                    "extra_metric": 0.99,
                }
            ],
        }
    )
    assert ledger.mode == "future_mode"
    assert len(ledger.entries) == 1
    assert isinstance(ledger.entries[0], ModelTrainingLedgerEntry)


def test_admin_settings_requires_whole_object_and_exact_confirmation() -> None:
    base = ModelTrainingSettings()
    full_dict = base.model_dump(mode="python")
    full_dict["mode"] = "shadow"
    req = AdminModelTrainingSettingsRequest(
        expected_revision=0,
        settings=ModelTrainingSettings.model_validate(full_dict),
        reason="Enable shadow model_training track",
        actor="peyton@omniaura.ai",
        confirmation=model_training_settings_confirmation("shadow"),
    )
    assert req.settings.mode == "shadow"

    with pytest.raises(ValidationError, match="missing settings fields"):
        AdminModelTrainingSettingsRequest(
            expected_revision=0,
            settings=ModelTrainingSettings(mode="shadow"),
            reason="Partial policy should fail",
            actor="peyton@omniaura.ai",
            confirmation="APPLY MODEL TRAINING COMPETITION SHADOW",
        )


def test_commitment_signature_and_deterministic_seeds() -> None:
    sha = "a" * 64
    assert commitment_value(sha) == f"dmt1:{sha}"
    payload = signature_payload(
        hotkey="5FHneW46xGXgs5mUiveU4sbTyGBzmstUspZC92UhjJM694ty",
        hf_repo="alice/exec-recipe-v1",
        revision="b" * 40,
        manifest_sha256=sha,
        ts=1_700_000_000,
        nonce="00000000-0000-0000-0000-000000000001",
    )
    assert payload.startswith(b"ditto-model-training-v1:")
    s1 = season_seeds(1, "0x" + "1" * 64)
    s2 = season_seeds(1, "0x" + "1" * 64)
    assert s1 == s2 and len(s1) == 3


def test_static_screening_and_canonical_order_invariance(tmp_path: Path) -> None:
    settings = ModelTrainingSettings(mode="shadow")
    rows_a = [
        {
            "messages": [
                {"role": "user", "content": "q1"},
                {"role": "assistant", "content": "a1"},
            ]
        },
        {
            "messages": [
                {"role": "user", "content": "q2"},
                {"role": "assistant", "content": "a2"},
            ]
        },
    ]
    rows_b = list(reversed(rows_a))

    dir_a = tmp_path / "a"
    raw_a, sha_a = _make_bundle(dir_a, rows=rows_a)
    man_a, base_a = parse_manifest(raw_a, expected_sha256=sha_a, settings=settings)
    res_a = screen_local_bundle(
        dir_a,
        manifest=man_a,
        base=base_a,
        settings=settings,
        repo_files=["training-manifest.json", "recipe.json", "data/sft.jsonl"],
    )

    dir_b = tmp_path / "b"
    raw_b, sha_b = _make_bundle(dir_b, rows=rows_b)
    man_b, base_b = parse_manifest(raw_b, expected_sha256=sha_b, settings=settings)
    res_b = screen_local_bundle(
        dir_b,
        manifest=man_b,
        base=base_b,
        settings=settings,
        repo_files=["training-manifest.json", "recipe.json", "data/sft.jsonl"],
    )

    # Shuffled JSONL produces the exact same canonical dataset & bundle hashes.
    assert res_a.canonical_recipe_sha256 == res_b.canonical_recipe_sha256
    assert res_a.canonical_dataset_sha256 == res_b.canonical_dataset_sha256
    assert res_a.canonical_bundle_sha256 == res_b.canonical_bundle_sha256
    assert res_a.example_count == 2


def test_screening_rejects_python_scripts_in_repo(tmp_path: Path) -> None:
    settings = ModelTrainingSettings(mode="shadow")
    rows = [{"prompt": "hi", "completion": "hello"}]
    raw, sha = _make_bundle(tmp_path, rows=rows)
    man, base = parse_manifest(raw, expected_sha256=sha, settings=settings)
    with pytest.raises(ArtifactRejected, match="forbidden_repo_file"):
        screen_local_bundle(
            tmp_path,
            manifest=man,
            base=base,
            settings=settings,
            repo_files=[
                "training-manifest.json",
                "recipe.json",
                "data/sft.jsonl",
                "train.py",
            ],
        )


def test_dataset_overlap_excludes_public_crowned_releases() -> None:
    public_winner = frozenset({"h1", "h2", "h3"})
    unreleased_other = frozenset({"h1", "h2", "h3", "secret_a"})
    # Building on public_winner + own novel example has 0% unreleased copy overlap.
    miner_bundle = frozenset({"h1", "h2", "h3", "mine_1"})
    assert (
        compute_dataset_overlap(
            miner_bundle,
            unreleased_other,
            public_released_hashes=public_winner,
        )
        == 0.0
    )
    # Copying unreleased "secret_a" is caught cleanly (100% non-public overlap).
    copier = frozenset({"h1", "h2", "secret_a"})
    assert (
        compute_dataset_overlap(
            copier,
            unreleased_other,
            public_released_hashes=public_winner,
        )
        == 1.0
    )


def test_crown_gate_checks_margin_z_kl_and_recitation() -> None:
    assert training_composite_score(0.80, 0.60) == pytest.approx(0.70)
    common = {
        "king_score": 0.60,
        "crown_margin": 0.015,
        "min_crown_z": 1.96,
        "min_kl_tok": 0.0014,
        "max_kl_tok": 0.25,
        "max_recitation_share": 0.05,
    }
    assert is_crown_eligible(
        score=0.64, paired_z=2.4, kl_tok=0.04, recitation_share=0.01, **common
    )
    # Fails KL too low (no-op copy)
    assert not is_crown_eligible(
        score=0.64, paired_z=2.4, kl_tok=0.0005, recitation_share=0.01, **common
    )
    # Fails recitation cap
    assert not is_crown_eligible(
        score=0.64, paired_z=2.4, kl_tok=0.04, recitation_share=0.08, **common
    )
    # Fails paired_z
    assert not is_crown_eligible(
        score=0.64, paired_z=1.2, kl_tok=0.04, recitation_share=0.01, **common
    )
    # Fails margin
    assert not is_crown_eligible(
        score=0.61, paired_z=3.0, kl_tok=0.04, recitation_share=0.01, **common
    )
