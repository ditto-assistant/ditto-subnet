"""Tests for ``ditto model-training`` miner CLI offline bundle workflow."""

from __future__ import annotations

from pathlib import Path

import pytest

from ditto.miner_cli.commands.model_training import (
    ModelTrainingError,
    build_manifest,
    commitment_value,
    scaffold_starter_bundle,
    validate_bundle_dir,
)


def test_init_manifest_and_validate_roundtrip(tmp_path: Path) -> None:
    bundle_dir = tmp_path / "exec-recipe"
    recipe_path, ds_path = scaffold_starter_bundle(
        bundle_dir, role="executor", base_id="qwen3.5-2b"
    )
    assert recipe_path.is_file()
    assert ds_path.is_file()

    manifest_path, digest = build_manifest(
        bundle_dir,
        role="executor",
        base_id="qwen3.5-2b",
        kind="recipe_data",
        license_id="apache-2.0",
        attestation="Synthetic test dataset",
    )
    assert manifest_path.is_file()
    assert commitment_value(digest) == f"dmt1:{digest}"

    summary = validate_bundle_dir(bundle_dir)
    assert summary["manifest_sha256"] == digest
    assert summary["stages"] == 1
    assert summary["examples"] == 1

    # Tampering with dataset invalidates manifest checksum
    ds_path.write_text(
        '{"messages":[{"role":"user","content":"x"},{"role":"assistant","content":"y"}]}\n'
    )
    with pytest.raises(ModelTrainingError, match="checksum/size drift"):
        validate_bundle_dir(bundle_dir)


def test_cli_parser_registers_model_training_without_flag_clash() -> None:
    from ditto.miner_cli.__main__ import _build_parser

    parser = _build_parser()
    parsed = parser.parse_args(
        [
            "model-training",
            "status",
            "--ss58",
            "5GrwvaEF5zXb26Fz9rcQpDWS57CtERHpNehXCPcNoHGKutQY",
        ]
    )
    assert parsed.mt_command == "status"
    assert parsed.ss58 == "5GrwvaEF5zXb26Fz9rcQpDWS57CtERHpNehXCPcNoHGKutQY"


def test_recipe_data_weights_requires_both_adapter_files(tmp_path: Path) -> None:
    bundle_dir = tmp_path / "weights-bundle"
    scaffold_starter_bundle(bundle_dir, role="executor", base_id="qwen3.5-2b")
    (bundle_dir / "adapter_config.json").write_text('{"r": 16}\n')
    # Missing adapter_model.safetensors must fail closed.
    with pytest.raises(ModelTrainingError, match="adapter_model.safetensors"):
        build_manifest(
            bundle_dir,
            role="executor",
            base_id="qwen3.5-2b",
            kind="recipe_data_weights",
            license_id="apache-2.0",
            attestation="Synthetic test dataset",
        )


def _weights_bundle(tmp_path: Path) -> Path:
    bundle_dir = tmp_path / "lane-bundle"
    scaffold_starter_bundle(bundle_dir, role="executor", base_id="qwen3.5-2b")
    (bundle_dir / "adapter_config.json").write_text('{"r": 32}\n')
    (bundle_dir / "adapter_model.safetensors").write_bytes(b"final-adapter")
    (bundle_dir / "ckpt").mkdir()
    (bundle_dir / "ckpt" / "step-100.safetensors").write_bytes(b"ckpt-100")
    return bundle_dir


def test_checkpoint_log_commits_pol_chain(tmp_path: Path) -> None:
    import json

    bundle_dir = _weights_bundle(tmp_path)
    log = tmp_path / "checkpoints.jsonl"
    log.write_text(
        "\n".join(
            json.dumps(e)
            for e in (
                {
                    "step": 200,
                    "stage": "stage-1-sft",
                    "path": "adapter_model.safetensors",
                    "loss": 0.8,
                    "data_seed": 42,
                    "batch_offset": 3200,
                },
                {
                    "step": 100,
                    "stage": "stage-1-sft",
                    "path": "ckpt/step-100.safetensors",
                    "loss": 1.2,
                    "data_seed": 42,
                    "batch_offset": 1600,
                },
            )
        )
        + "\n"
    )
    manifest_path, _ = build_manifest(
        bundle_dir,
        role="executor",
        base_id="qwen3.5-2b",
        kind="recipe_data_weights",
        license_id="apache-2.0",
        attestation="Synthetic test dataset",
        checkpoint_log=log,
    )
    manifest = json.loads(manifest_path.read_text())
    chain = manifest["checkpoints"]
    assert [e["step"] for e in chain["entries"]] == [100, 200]
    assert chain["every_n_steps"] == 100
    assert "ckpt/step-100.safetensors" in {f["path"] for f in manifest["files"]}
    validate_bundle_dir(bundle_dir)

    with pytest.raises(ModelTrainingError, match="require --kind recipe_data_weights"):
        build_manifest(
            bundle_dir,
            role="executor",
            base_id="qwen3.5-2b",
            kind="recipe_data",
            license_id="apache-2.0",
            attestation="",
            checkpoint_log=log,
        )


def test_sandbox_attestation_must_name_this_bundle(tmp_path: Path) -> None:
    import hashlib
    import json

    from ditto.miner_cli.commands.model_training import file_set_sha256

    bundle_dir = _weights_bundle(tmp_path)

    def sha(rel: str) -> str:
        return hashlib.sha256((bundle_dir / rel).read_bytes()).hexdigest()

    receipt = {
        "schema": "ditto-training-attestation-v1",
        "recipe_sha256": sha("recipe.json"),
        "dataset_sha256": file_set_sha256(
            {"data/sft_train.jsonl": sha("data/sft_train.jsonl")}
        ),
        "adapter_config_sha256": sha("adapter_config.json"),
        "adapter_model_sha256": sha("adapter_model.safetensors"),
    }
    att = tmp_path / "attestation.json"
    att.write_text(json.dumps({"attestation": {"receipt": receipt, "signature": "ab"}}))
    manifest_path, _ = build_manifest(
        bundle_dir,
        role="executor",
        base_id="qwen3.5-2b",
        kind="recipe_data_weights",
        license_id="apache-2.0",
        attestation="",
        sandbox_attestation=att,
    )
    assert json.loads(manifest_path.read_text())["attestation"]["receipt"] == receipt

    # Retraining locally after the sandbox run changes the adapter bytes.
    (bundle_dir / "adapter_model.safetensors").write_bytes(b"different")
    with pytest.raises(ModelTrainingError, match="adapter_model_sha256"):
        build_manifest(
            bundle_dir,
            role="executor",
            base_id="qwen3.5-2b",
            kind="recipe_data_weights",
            license_id="apache-2.0",
            attestation="",
            sandbox_attestation=att,
        )


def test_validate_rejects_malformed_checkpoint_entries(tmp_path: Path) -> None:
    import json

    bundle_dir = _weights_bundle(tmp_path)
    build_manifest(
        bundle_dir,
        role="executor",
        base_id="qwen3.5-2b",
        kind="recipe_data_weights",
        license_id="apache-2.0",
        attestation="",
    )
    manifest_path = bundle_dir / "training-manifest.json"
    manifest = json.loads(manifest_path.read_text())
    for entries, match in (
        (["not-an-object"], "JSON object"),
        ([{"path": "adapter_model.safetensors"}] * 33, "1-32 entries"),
    ):
        manifest["checkpoints"] = {"every_n_steps": 50, "entries": entries}
        manifest_path.write_text(json.dumps(manifest))
        with pytest.raises(ModelTrainingError, match=match):
            validate_bundle_dir(bundle_dir)
