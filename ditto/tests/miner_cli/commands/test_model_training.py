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
