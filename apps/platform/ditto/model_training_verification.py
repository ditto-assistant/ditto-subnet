"""Lane 1 / Lane 2 verification primitives for ``model_training`` (DITTO-3938).

Pure functions, no database:

* ``canonical_receipt_bytes`` / ``verify_training_attestation``: Ed25519
  ``ditto-training-attestation-v1`` receipts from Ditto's training control plane
  (``backend/pkg/services/trainingattest``). The signature covers
  ``ATTESTATION_SIGNATURE_DOMAIN`` followed by the canonical JSON of the raw
  receipt object, so a field this Platform does not know yet is still signed
  but never trusted.
* ``sample_spot_check_segments``: secret-seeded Proof-of-Learning segment choice.
* ``evaluate_spot_check``: the per-segment trajectory gate.

Contract: ``docs/research/cpm/model-training-competition-v1.md`` section 9.
"""

from __future__ import annotations

import json
import re
import secrets
from dataclasses import dataclass
from uuid import UUID

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from pydantic import ValidationError

from ditto.api_models.model_training import (
    ADAPTER_CONFIG_FILE,
    ADAPTER_MODEL_FILE,
    ATTESTATION_SCHEMA,
    ATTESTATION_SIGNATURE_DOMAIN,
    POL_SEGMENT_DOMAIN,
    ModelTrainingBase,
    ModelTrainingManifest,
    ModelTrainingSettings,
    ModelTrainingSpotCheckSegment,
    ModelTrainingSpotCheckSegmentResult,
    TrainingAttestation,
    TrainingAttestationReceipt,
    TrainingCheckpointChain,
    TrainingRecipe,
    file_set_sha256,
    unit_draw,
)

# Receipt values are restricted so Python ``json.dumps`` and Go
# ``encoding/json`` produce identical bytes: a flat object, ASCII strings
# without characters either encoder escapes differently, and integers within
# the JSON-safe range (no floats).
_RECEIPT_KEY = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_RECEIPT_STRING = re.compile(r"^[A-Za-z0-9 ._:/@+=-]{0,256}$")
_MAX_RECEIPT_FIELDS = 64
_MAX_SAFE_INT = (1 << 53) - 1
# Receipts may be issued slightly ahead of Platform's clock.
ISSUED_AT_SKEW_SECONDS = 300


class AttestationRejected(Exception):
    """A receipt that must not be trusted; the code is stable for miners."""

    def __init__(self, code: str, detail: str) -> None:
        super().__init__(f"{code}: {detail}")
        self.code = code
        self.detail = detail


def canonical_receipt_bytes(receipt: dict[str, object]) -> bytes:
    """Canonical JSON for a raw receipt, refusing values outside the safe subset."""
    if not receipt or len(receipt) > _MAX_RECEIPT_FIELDS:
        raise AttestationRejected(
            "attestation_malformed", "receipt must have 1-64 fields"
        )
    for key, value in receipt.items():
        if not _RECEIPT_KEY.fullmatch(key):
            raise AttestationRejected(
                "attestation_malformed", f"receipt key {key!r} is not canonical"
            )
        if isinstance(value, bool):
            continue
        if isinstance(value, int):
            if abs(value) > _MAX_SAFE_INT:
                raise AttestationRejected(
                    "attestation_malformed", f"receipt {key} is out of range"
                )
            continue
        if isinstance(value, str):
            if not _RECEIPT_STRING.fullmatch(value):
                raise AttestationRejected(
                    "attestation_malformed",
                    f"receipt {key} has characters outside the canonical set",
                )
            continue
        raise AttestationRejected(
            "attestation_malformed",
            f"receipt {key} must be a string, integer, or boolean",
        )
    return json.dumps(
        receipt, sort_keys=True, separators=(",", ":"), ensure_ascii=True
    ).encode("ascii")


def signed_message(receipt: dict[str, object]) -> bytes:
    """Exact bytes an issuer signs for ``receipt``."""
    return ATTESTATION_SIGNATURE_DOMAIN + canonical_receipt_bytes(receipt)


def verify_receipt_signature(
    attestation: TrainingAttestation, *, settings: ModelTrainingSettings
) -> TrainingAttestationReceipt:
    """Check the signature, issuer key, and schema; return the parsed receipt."""
    message = signed_message(attestation.receipt)
    try:
        receipt = TrainingAttestationReceipt.model_validate(attestation.receipt)
    except ValidationError as exc:
        raise AttestationRejected(
            "attestation_malformed", exc.errors()[0]["msg"]
        ) from exc
    if receipt.schema_id != ATTESTATION_SCHEMA:
        raise AttestationRejected(
            "attestation_schema", f"receipt schema must be {ATTESTATION_SCHEMA!r}"
        )
    key = settings.attestation_key(receipt.kid)
    if key is None:
        raise AttestationRejected(
            "attestation_untrusted_key", f"kid {receipt.kid!r} is not trusted"
        )
    if key.issuer != receipt.issuer:
        raise AttestationRejected(
            "attestation_untrusted_key",
            f"kid {receipt.kid!r} belongs to issuer {key.issuer!r}",
        )
    if key.not_after is not None and receipt.issued_at > key.not_after:
        raise AttestationRejected(
            "attestation_key_retired",
            f"kid {receipt.kid!r} was retired before this receipt was issued",
        )
    try:
        Ed25519PublicKey.from_public_bytes(bytes.fromhex(key.public_key)).verify(
            bytes.fromhex(attestation.signature), message
        )
    except (InvalidSignature, ValueError) as exc:
        raise AttestationRejected(
            "attestation_bad_signature", "Ed25519 signature does not verify"
        ) from exc
    return receipt


@dataclass(frozen=True)
class VerifiedAttestation:
    receipt: TrainingAttestationReceipt
    run_id: str


def verify_training_attestation(
    attestation: TrainingAttestation,
    *,
    manifest: ModelTrainingManifest,
    recipe: TrainingRecipe,
    base: ModelTrainingBase,
    settings: ModelTrainingSettings,
    hotkey: str,
    at_ts: int,
) -> VerifiedAttestation:
    """Verify a receipt against the pinned, byte-verified bundle it attests.

    Every manifest digest used here was already checked against the bytes at
    the pinned Hugging Face / Hippius revision during screening, so a receipt
    that matches them attests the exact files Platform would evaluate.
    """
    receipt = verify_receipt_signature(attestation, settings=settings)
    if receipt.container_image_digest not in settings.attestation_image_allowlist:
        raise AttestationRejected(
            "attestation_image_not_allowlisted",
            f"trainer image {receipt.container_image_digest} is not allowlisted",
        )
    if receipt.network_isolated is not True:
        raise AttestationRejected(
            "attestation_not_isolated", "training sandbox was not network-isolated"
        )
    if receipt.expires_at <= receipt.issued_at:
        raise AttestationRejected(
            "attestation_malformed", "expires_at must be after issued_at"
        )
    if receipt.issued_at > at_ts + ISSUED_AT_SKEW_SECONDS:
        raise AttestationRejected(
            "attestation_not_yet_valid", "receipt was issued in the future"
        )
    if at_ts > receipt.expires_at:
        raise AttestationRejected(
            "attestation_expired", "receipt expired before submission"
        )
    if receipt.hotkey != hotkey:
        raise AttestationRejected(
            "attestation_hotkey_mismatch", "receipt was issued for another hotkey"
        )
    if receipt.base_id != manifest.base_id or receipt.base_revision != base.revision:
        raise AttestationRejected(
            "attestation_base_mismatch",
            "receipt base does not match the allowlisted base revision",
        )
    if receipt.parent_king_id != recipe.parent_king_id:
        raise AttestationRejected(
            "attestation_parent_mismatch",
            "receipt parent_king_id does not match recipe.json",
        )
    if receipt.total_steps != recipe.total_steps():
        raise AttestationRejected(
            "attestation_steps_mismatch",
            f"receipt total_steps {receipt.total_steps} != recipe "
            f"{recipe.total_steps()}",
        )
    if receipt.recipe_sha256 != manifest.file_sha256(manifest.recipe_file):
        raise AttestationRejected(
            "attestation_recipe_mismatch", "receipt recipe_sha256 != recipe.json"
        )
    dataset_entries: dict[str, str] = {}
    for stage in recipe.stages:
        sha = manifest.file_sha256(stage.dataset_file)
        if sha is None:
            raise AttestationRejected(
                "attestation_dataset_mismatch",
                f"{stage.dataset_file!r} is missing from the manifest",
            )
        dataset_entries[stage.dataset_file] = sha
    if receipt.dataset_sha256 != file_set_sha256(dataset_entries):
        raise AttestationRejected(
            "attestation_dataset_mismatch",
            "receipt dataset_sha256 != the recipe's dataset files",
        )
    if (
        receipt.adapter_config_sha256 != manifest.file_sha256(ADAPTER_CONFIG_FILE)
        or receipt.adapter_model_sha256 != manifest.file_sha256(ADAPTER_MODEL_FILE)
        or receipt.weights_sha256 != manifest.weights_sha256()
    ):
        raise AttestationRejected(
            "attestation_weights_mismatch",
            "receipt adapter digests != the submitted adapter files",
        )
    return VerifiedAttestation(receipt=receipt, run_id=receipt.run_id)


def check_checkpoint_chain(
    chain: TrainingCheckpointChain, *, recipe: TrainingRecipe
) -> None:
    """Static checks a committed chain must pass against its recipe."""
    stage_names = {s.name for s in recipe.stages}
    for entry in chain.entries:
        if entry.stage not in stage_names:
            raise AttestationRejected(
                "invalid_checkpoint_chain",
                f"checkpoint step {entry.step} names unknown stage {entry.stage!r}",
            )
    if chain.entries[-1].step != recipe.total_steps():
        raise AttestationRejected(
            "invalid_checkpoint_chain",
            f"last checkpoint step {chain.entries[-1].step} != recipe total_steps "
            f"{recipe.total_steps()}",
        )


def sample_spot_check_segments(
    chain: TrainingCheckpointChain,
    *,
    season: int,
    submission_id: UUID,
    season_secret: str | None,
    count: int,
    max_segment_steps: int,
) -> list[ModelTrainingSpotCheckSegment]:
    """Choose up to ``count`` committed segments to replay.

    Candidates are consecutive checkpoint pairs no longer than
    ``max_segment_steps``; the first segment starts from step 0 (a fresh LoRA on
    the King). With the season secret the choice is reproducible after the
    secret is revealed; without it (a season opened before DITTO-3938) the
    choice falls back to the OS CSPRNG, which is still unpredictable.
    """
    candidates: list[ModelTrainingSpotCheckSegment] = []
    prev_step = 0
    prev_path: str | None = None
    prev_sha: str | None = None
    for entry in chain.entries:
        if entry.step - prev_step <= max_segment_steps:
            candidates.append(
                ModelTrainingSpotCheckSegment(
                    index=len(candidates),
                    stage=entry.stage,
                    start_step=prev_step,
                    end_step=entry.step,
                    start_path=prev_path,
                    start_sha256=prev_sha,
                    end_path=entry.path,
                    end_sha256=entry.sha256,
                    committed_loss=entry.loss,
                )
            )
        prev_step, prev_path, prev_sha = entry.step, entry.path, entry.sha256
    if not candidates:
        return []
    picked: list[int] = []
    rng = secrets.SystemRandom()
    attempt = 0
    while len(picked) < min(count, len(candidates)) and attempt < 64 * count:
        if season_secret is not None:
            draw = unit_draw(
                POL_SEGMENT_DOMAIN, season, submission_id, season_secret, attempt
            )
        else:
            draw = rng.random()
        idx = int(draw * len(candidates))
        if idx not in picked:
            picked.append(idx)
        attempt += 1
    return [candidates[i] for i in sorted(picked)]


def evaluate_spot_check(
    leased: list[ModelTrainingSpotCheckSegment],
    results: list[ModelTrainingSpotCheckSegmentResult],
    *,
    settings: ModelTrainingSettings,
) -> tuple[bool, list[str]]:
    """Return whether every replayed segment stayed on the committed trajectory.

    Raises ``ValueError`` when the results do not cover exactly the leased
    segments (a scorer protocol error, not a miner fault).
    """
    want = {(s.start_step, s.end_step) for s in leased}
    got = {(r.start_step, r.end_step) for r in results}
    if want != got or len(results) != len(leased):
        raise ValueError("spot-check results must cover exactly the leased segments")
    failures: list[str] = []
    for r in results:
        span = f"{r.start_step}->{r.end_step}"
        if r.cosine < settings.pol_min_cosine:
            failures.append(f"{span} cosine {r.cosine:.4f} < {settings.pol_min_cosine}")
        if r.rel_l2 > settings.pol_max_rel_l2:
            failures.append(f"{span} rel_l2 {r.rel_l2:.4f} > {settings.pol_max_rel_l2}")
        if r.loss_delta > settings.pol_max_loss_delta:
            failures.append(
                f"{span} loss_delta {r.loss_delta:.4f} > {settings.pol_max_loss_delta}"
            )
    return not failures, failures
