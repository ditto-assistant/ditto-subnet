"""Unit tests for model_training verification lanes (DITTO-3938)."""

from __future__ import annotations

import hashlib
from typing import Any
from uuid import UUID

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from pydantic import ValidationError

from ditto.api_models.model_training import (
    ADAPTER_CONFIG_FILE,
    ADAPTER_MODEL_FILE,
    ModelTrainingManifest,
    ModelTrainingSettings,
    ModelTrainingSpotCheckSegmentResult,
    TrainingAttestation,
    TrainingCheckpointChain,
    TrainingRecipe,
    audit_draw,
    file_set_sha256,
    verification_allows_crown,
)
from ditto.model_training_verification import (
    AttestationRejected,
    canonical_receipt_bytes,
    check_checkpoint_chain,
    evaluate_spot_check,
    sample_spot_check_segments,
    signed_message,
    verify_training_attestation,
)

# Shared with backend/pkg/services/trainingattest (golden vector): an Ed25519
# key from a fixed 32-byte seed, a fixed receipt, and its expected signature.
GOLDEN_SEED = bytes(range(32))
GOLDEN_RECEIPT: dict[str, object] = {
    "schema": "ditto-training-attestation-v1",
    "issuer": "ditto-compute-router",
    "kid": "dta-2026-12",
    "run_id": "dta-run-0001",
    "hotkey": "5FHneW46xGXgs5mUiveU4sbTyGBzmstUspZC92UhjJM694ty",
    "issued_at": 1_765_600_000,
    "expires_at": 1_766_204_800,
    "container_image_digest": "sha256:" + "1" * 64,
    "gpu_sku": "NVIDIA H200",
    "base_id": "qwen3.5-2b",
    "base_revision": "15852e8c163646a192a3572f9f7b7a05a170e1c9",
    "parent_king_id": "base",
    "recipe_sha256": "2" * 64,
    "dataset_sha256": "3" * 64,
    "adapter_config_sha256": "4" * 64,
    "adapter_model_sha256": "5" * 64,
    "weights_sha256": "6" * 64,
    "network_isolated": True,
    "trainer_version": "dta-trainer/1.0.0",
    "total_steps": 150,
    "wall_seconds": 1834,
}
GOLDEN_PUBLIC_KEY = "03a107bff3ce10be1d70dd18e74bc09967e4d6309ba50d5f1ddc8664125531b8"
GOLDEN_SIGNATURE = (
    "471016b16492de4f148063c781fe2393a9680130926b479cd4974f1939c148f6"
    "c98034e936e36c0779ebc64fa208dae2368608d5ac383d10daa37d314e251808"
)

HOTKEY = "5FHneW46xGXgs5mUiveU4sbTyGBzmstUspZC92UhjJM694ty"
IMAGE = "sha256:" + "a" * 64


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


RECIPE_BYTES = b'{"schema": "ditto-training-recipe-v1"}'
DATA_BYTES = b'{"messages": []}\n'
CFG_BYTES = b'{"r": 32}'
MODEL_BYTES = b"adapter-weights"
CKPT_BYTES = b"checkpoint-50"


def _recipe(steps: int = 100) -> TrainingRecipe:
    return TrainingRecipe.model_validate(
        {
            "schema": "ditto-training-recipe-v1",
            "target_role": "executor",
            "base_id": "qwen3.5-2b",
            "parent_king_id": "base",
            "stages": [
                {
                    "name": "sft",
                    "method": "sft",
                    "dataset_file": "data/sft.jsonl",
                    "steps": steps,
                    "learning_rate": 5e-5,
                    "target_modules": ["q_proj"],
                }
            ],
        }
    )


def _manifest(
    *,
    attestation: dict[str, Any] | None = None,
    checkpoints: dict[str, Any] | None = None,
    kind: str = "recipe_data_weights",
) -> ModelTrainingManifest:
    files = [
        {"path": "recipe.json", "sha256": _sha(RECIPE_BYTES), "bytes": 10},
        {"path": "data/sft.jsonl", "sha256": _sha(DATA_BYTES), "bytes": 10},
    ]
    if kind == "recipe_data_weights":
        files += [
            {"path": ADAPTER_CONFIG_FILE, "sha256": _sha(CFG_BYTES), "bytes": 10},
            {"path": ADAPTER_MODEL_FILE, "sha256": _sha(MODEL_BYTES), "bytes": 10},
            {
                "path": "ckpt/step-50.safetensors",
                "sha256": _sha(CKPT_BYTES),
                "bytes": 10,
            },
        ]
    return ModelTrainingManifest.model_validate(
        {
            "schema": "ditto-model-training-manifest-v1",
            "target_role": "executor",
            "base_id": "qwen3.5-2b",
            "kind": kind,
            "files": files,
            "license": "apache-2.0",
            "attestation": attestation,
            "checkpoints": checkpoints,
        }
    )


def _settings(key: Ed25519PrivateKey, **overrides: Any) -> ModelTrainingSettings:
    pub = key.public_key().public_bytes_raw().hex()
    data: dict[str, Any] = {
        "mode": "shadow",
        "attested_sandbox_enabled": True,
        "attestation_public_keys": [
            {"kid": "k1", "issuer": "ditto-compute-router", "public_key": pub}
        ],
        "attestation_image_allowlist": [IMAGE],
    }
    data.update(overrides)
    return ModelTrainingSettings.model_validate(data)


def _receipt(**overrides: object) -> dict[str, object]:
    receipt: dict[str, object] = {
        "schema": "ditto-training-attestation-v1",
        "issuer": "ditto-compute-router",
        "kid": "k1",
        "run_id": "dta-run-abcdef01",
        "hotkey": HOTKEY,
        "issued_at": 1_000,
        "expires_at": 10_000,
        "container_image_digest": IMAGE,
        "gpu_sku": "NVIDIA H200",
        "base_id": "qwen3.5-2b",
        "base_revision": "15852e8c163646a192a3572f9f7b7a05a170e1c9",
        "parent_king_id": "base",
        "recipe_sha256": _sha(RECIPE_BYTES),
        "dataset_sha256": file_set_sha256({"data/sft.jsonl": _sha(DATA_BYTES)}),
        "adapter_config_sha256": _sha(CFG_BYTES),
        "adapter_model_sha256": _sha(MODEL_BYTES),
        "weights_sha256": file_set_sha256(
            {
                ADAPTER_CONFIG_FILE: _sha(CFG_BYTES),
                ADAPTER_MODEL_FILE: _sha(MODEL_BYTES),
            }
        ),
        "network_isolated": True,
        "trainer_version": "dta-trainer/1.0.0",
        "total_steps": 100,
        "wall_seconds": 600,
    }
    receipt.update(overrides)
    return receipt


def _signed(key: Ed25519PrivateKey, receipt: dict[str, object]) -> dict[str, Any]:
    return {"receipt": receipt, "signature": key.sign(signed_message(receipt)).hex()}


def _verify(
    key: Ed25519PrivateKey,
    attestation: dict[str, Any],
    *,
    settings: ModelTrainingSettings | None = None,
    hotkey: str = HOTKEY,
    at_ts: int = 2_000,
) -> str:
    manifest = _manifest(attestation=attestation)
    assert manifest.attestation is not None
    settings = settings or _settings(key)
    base = settings.base("qwen3.5-2b")
    assert base is not None
    return verify_training_attestation(
        manifest.attestation,
        manifest=manifest,
        recipe=_recipe(),
        base=base,
        settings=settings,
        hotkey=hotkey,
        at_ts=at_ts,
    ).run_id


def test_new_lanes_default_off_and_attested_requires_keys() -> None:
    settings = ModelTrainingSettings()
    assert settings.optimistic_eval_enabled is False
    assert settings.attested_sandbox_enabled is False
    assert settings.attestation_public_keys == []
    with pytest.raises(ValidationError, match="attested_sandbox_enabled requires"):
        ModelTrainingSettings(attested_sandbox_enabled=True)
    # Revisions written before DITTO-3938 still parse with the lanes off.
    legacy = ModelTrainingSettings.model_validate({"mode": "shadow"})
    assert legacy.verification_mode == "spot_check_then_full_crown"


def test_golden_receipt_signature_matches_backend_signer() -> None:
    key = Ed25519PrivateKey.from_private_bytes(GOLDEN_SEED)
    assert key.public_key().public_bytes_raw().hex() == GOLDEN_PUBLIC_KEY
    message = signed_message(GOLDEN_RECEIPT)
    assert message.startswith(b"ditto-training-attestation-v1\n{")
    assert key.sign(message).hex() == GOLDEN_SIGNATURE


def test_file_set_digest_is_order_invariant_and_crown_gate() -> None:
    a = file_set_sha256({"b.jsonl": "1" * 64, "a.jsonl": "2" * 64})
    b = file_set_sha256({"a.jsonl": "2" * 64, "b.jsonl": "1" * 64})
    assert a == b == _sha(f"a.jsonl\t{'2' * 64}\nb.jsonl\t{'1' * 64}\n".encode())
    assert verification_allows_crown("verified")
    assert verification_allows_crown("not_required")
    assert not verification_allows_crown("pending")
    assert not verification_allows_crown("skipped")


def test_audit_draw_is_deterministic_secret_seeded_and_uniform() -> None:
    sub = UUID("00000000-0000-0000-0000-000000000001")
    first = audit_draw(season=3, submission_id=sub, season_secret="ab" * 32)
    assert first == audit_draw(season=3, submission_id=sub, season_secret="ab" * 32)
    assert first != audit_draw(season=3, submission_id=sub, season_secret="cd" * 32)
    draws = [
        audit_draw(season=1, submission_id=UUID(int=i), season_secret="ef" * 32)
        for i in range(2_000)
    ]
    assert all(0.0 <= d < 1.0 for d in draws)
    share = sum(d < 0.05 for d in draws) / len(draws)
    assert 0.03 < share < 0.07


def test_canonical_receipt_refuses_values_go_would_encode_differently() -> None:
    assert canonical_receipt_bytes({"b": 1, "a": "x"}) == b'{"a":"x","b":1}'
    bad_receipts: list[dict[str, object]] = [
        {"score": 0.5},
        {"nested": {"a": 1}},
        {"note": "café"},
        {"html": "<b>"},
        {"Upper": "x"},
        {"big": 1 << 60},
    ]
    for bad in bad_receipts:
        with pytest.raises(AttestationRejected, match="attestation_malformed"):
            canonical_receipt_bytes(bad)


def test_valid_attestation_verifies_against_pinned_bundle() -> None:
    key = Ed25519PrivateKey.generate()
    assert _verify(key, _signed(key, _receipt())) == "dta-run-abcdef01"


@pytest.mark.parametrize(
    ("overrides", "code"),
    [
        ({"container_image_digest": "sha256:" + "b" * 64}, "image_not_allowlisted"),
        ({"network_isolated": False}, "not_isolated"),
        ({"hotkey": "5DAAnrj7VHTznn2AWBemMuyBwZWs6FNFjdyVXUeYum3PTXFy"}, "hotkey"),
        ({"weights_sha256": "0" * 64}, "weights_mismatch"),
        ({"dataset_sha256": "0" * 64}, "dataset_mismatch"),
        ({"recipe_sha256": "0" * 64}, "recipe_mismatch"),
        ({"total_steps": 99}, "steps_mismatch"),
        ({"base_revision": "0" * 40}, "base_mismatch"),
        ({"parent_king_id": "00000000-0000-0000-0000-000000000009"}, "parent"),
        ({"expires_at": 1_500}, "expired"),
        ({"kid": "unknown"}, "untrusted_key"),
        ({"issuer": "someone-else"}, "untrusted_key"),
        ({"schema": "ditto-training-attestation-v0"}, "schema"),
    ],
)
def test_attestation_rejections(overrides: dict[str, object], code: str) -> None:
    key = Ed25519PrivateKey.generate()
    with pytest.raises(AttestationRejected, match=code):
        _verify(key, _signed(key, _receipt(**overrides)))


def test_attestation_signature_tampering_and_key_retirement() -> None:
    key = Ed25519PrivateKey.generate()
    signed = _signed(key, _receipt())
    signed["receipt"] = {**signed["receipt"], "wall_seconds": 1}
    with pytest.raises(AttestationRejected, match="bad_signature"):
        _verify(key, signed)
    other = Ed25519PrivateKey.generate()
    with pytest.raises(AttestationRejected, match="bad_signature"):
        _verify(key, _signed(other, _receipt()))
    retired = _settings(
        key,
        attestation_public_keys=[
            {
                "kid": "k1",
                "issuer": "ditto-compute-router",
                "public_key": key.public_key().public_bytes_raw().hex(),
                "not_after": 500,
            }
        ],
    )
    with pytest.raises(AttestationRejected, match="key_retired"):
        _verify(key, _signed(key, _receipt()), settings=retired)


def test_unknown_signed_receipt_field_is_covered_but_ignored() -> None:
    key = Ed25519PrivateKey.generate()
    assert _verify(key, _signed(key, _receipt(future_field="x"))) == "dta-run-abcdef01"


def test_manifest_lane_blocks_are_bound_to_weights_kind() -> None:
    chain: dict[str, Any] = {
        "every_n_steps": 50,
        "entries": [
            {
                "step": 50,
                "stage": "sft",
                "path": "ckpt/step-50.safetensors",
                "sha256": _sha(CKPT_BYTES),
                "loss": 1.2,
                "data_seed": 42,
                "batch_offset": 800,
            },
            {
                "step": 100,
                "stage": "sft",
                "path": ADAPTER_MODEL_FILE,
                "sha256": _sha(MODEL_BYTES),
                "loss": 0.9,
                "data_seed": 42,
                "batch_offset": 1600,
            },
        ],
    }
    manifest = _manifest(checkpoints=chain)
    assert manifest.checkpoints is not None
    check_checkpoint_chain(manifest.checkpoints, recipe=_recipe(100))
    with pytest.raises(AttestationRejected, match="last checkpoint step"):
        check_checkpoint_chain(manifest.checkpoints, recipe=_recipe(150))
    with pytest.raises(ValidationError, match="apply only"):
        _manifest(checkpoints=chain, kind="recipe_data")
    wrong_tail = {**chain, "entries": chain["entries"][:1]}
    with pytest.raises(ValidationError, match="last checkpoint must be"):
        _manifest(checkpoints=wrong_tail)
    gap = {**chain, "every_n_steps": 40}
    with pytest.raises(ValidationError, match="exceeds every_n_steps"):
        _manifest(checkpoints=gap)


def _chain(steps: list[int]) -> TrainingCheckpointChain:
    return TrainingCheckpointChain.model_validate(
        {
            "every_n_steps": 1_000,
            "entries": [
                {
                    "step": s,
                    "stage": "sft",
                    "path": f"ckpt/step-{s}.safetensors",
                    "sha256": _sha(str(s).encode()),
                    "loss": 1.0,
                    "data_seed": 1,
                    "batch_offset": s,
                }
                for s in steps
            ],
        }
    )


def test_spot_check_segments_are_secret_seeded_and_bounded() -> None:
    chain = _chain([50, 100, 150, 200, 450, 500])
    sub = UUID(int=7)
    picked = sample_spot_check_segments(
        chain,
        season=2,
        submission_id=sub,
        season_secret="ab" * 32,
        count=3,
        max_segment_steps=100,
    )
    again = sample_spot_check_segments(
        chain,
        season=2,
        submission_id=sub,
        season_secret="ab" * 32,
        count=3,
        max_segment_steps=100,
    )
    assert picked == again
    assert len(picked) == 3
    assert all(seg.end_step - seg.start_step <= 100 for seg in picked)
    # 200->450 is too long to replay and is never offered.
    assert all((seg.start_step, seg.end_step) != (200, 450) for seg in picked)
    first = sample_spot_check_segments(
        _chain([50]),
        season=1,
        submission_id=sub,
        season_secret=None,
        count=3,
        max_segment_steps=100,
    )
    assert [(s.start_step, s.end_step, s.start_path) for s in first] == [(0, 50, None)]
    assert (
        sample_spot_check_segments(
            _chain([500]),
            season=1,
            submission_id=sub,
            season_secret=None,
            count=3,
            max_segment_steps=100,
        )
        == []
    )


def test_evaluate_spot_check_thresholds_and_protocol() -> None:
    settings = ModelTrainingSettings()
    leased = sample_spot_check_segments(
        _chain([50, 100]),
        season=1,
        submission_id=UUID(int=1),
        season_secret="ab" * 32,
        count=2,
        max_segment_steps=100,
    )

    def result(
        start: int, end: int, **kw: float
    ) -> ModelTrainingSpotCheckSegmentResult:
        data = {"cosine": 0.999, "rel_l2": 0.01, "loss_delta": 0.01, **kw}
        return ModelTrainingSpotCheckSegmentResult(
            start_step=start, end_step=end, **data
        )

    good = [result(s.start_step, s.end_step) for s in leased]
    assert evaluate_spot_check(leased, good, settings=settings) == (True, [])
    bad = [result(leased[0].start_step, leased[0].end_step, cosine=0.5), *good[1:]]
    passed, failures = evaluate_spot_check(leased, bad, settings=settings)
    assert passed is False
    assert "cosine" in failures[0]
    with pytest.raises(ValueError, match="exactly the leased segments"):
        evaluate_spot_check(leased, good[:1], settings=settings)


def test_attestation_wire_model_requires_hex_signature() -> None:
    with pytest.raises(ValidationError):
        TrainingAttestation.model_validate({"receipt": {}, "signature": "zz"})
