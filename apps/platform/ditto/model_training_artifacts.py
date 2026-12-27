"""Static screening, recipe validation, and canonical hashing for ``model_training``.

Screens miner-submitted Hugging Face revisions containing an inert declarative
recipe (``recipe.json``) and JSONL training dataset(s) before they ever reach
the trusted GPU trainer.

Invariants enforced here:
- Exact byte verification of ``training-manifest.json`` against ``manifest_sha256``.
- Zero executable, pickle, or script files anywhere in the pinned revision.
- Declarative ``recipe.json`` strictly checked against ``ModelTrainingSettings``
  (stage count, total steps, LoRA rank, max_seq_len, base allowlist & target
  modules, dataset file references).
- Every JSONL dataset validated line-by-line for valid JSON objects and method-
  appropriate fields (``sft``: ``messages`` or ``prompt``/``completion``;
  ``dpo``: ``prompt`` + ``chosen`` + ``rejected``; ``grpo``: ``prompt`` +
  verifier/ground-truth metadata), capped at ``max_examples`` and
  ``max_dataset_bytes``.
- Canonical content hashes (``canonical_recipe_sha256``,
  ``canonical_dataset_sha256``, ``canonical_bundle_sha256``) invariant to JSON
  key ordering, formatting, and JSONL line shuffling.
- Public-release-aware overlap calculation: example hashes present in ANY
  previously crowned public release are excluded from copy overlap against
  unreleased submissions (preventing false positives when miners build on top
  of prior crowned winners).
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from pydantic import ValidationError

from ditto.api_models.model_training import (
    ALLOWED_LICENSES,
    MANIFEST_FILENAME,
    MAX_MANIFEST_BYTES,
    MAX_RECIPE_BYTES,
    ModelTrainingBase,
    ModelTrainingManifest,
    ModelTrainingSettings,
    TrainingRecipe,
)
from ditto.model_training_verification import (
    AttestationRejected,
    check_checkpoint_chain,
)

FORBIDDEN_SUFFIXES = (
    ".py",
    ".pyc",
    ".pyo",
    ".pyd",
    ".so",
    ".dylib",
    ".dll",
    ".exe",
    ".sh",
    ".bash",
    ".zsh",
    ".pkl",
    ".pickle",
    ".bin",
    ".pt",
    ".pth",
    ".ckpt",
    ".joblib",
    ".npy",
    ".npz",
    ".h5",
    ".msgpack",
    ".onnx",
)

ALLOWED_WEIGHT_SUFFIXES = (".safetensors",)
ALLOWED_DATA_SUFFIXES = (".json", ".jsonl")
CHUNK_BYTES = 1 << 20


class ArtifactRejected(Exception):
    """Terminal miner-side validation failure; submission is rejected."""

    def __init__(self, code: str, detail: str) -> None:
        super().__init__(f"{code}: {detail}")
        self.code = code
        self.detail = detail


class ArtifactUnavailable(Exception):
    """Retryable upstream/host failure (network, 5xx, disk headroom)."""


class BundleFetcher(Protocol):
    """Fetch pinned files from a remote repository (HF / Hippius / test double)."""

    def list_files(self, hf_repo: str, revision: str) -> list[str]: ...

    def download_file(
        self,
        hf_repo: str,
        revision: str,
        path: str,
        dest: Path,
        *,
        max_bytes: int,
    ) -> tuple[int, str]: ...


@dataclass(frozen=True)
class BundleScreenResult:
    recipe: TrainingRecipe
    canonical_recipe_sha256: str
    canonical_dataset_sha256: str
    canonical_bundle_sha256: str
    example_count: int
    example_hashes: frozenset[str]
    stage_count: int
    total_steps: int
    dataset_bytes: int
    total_bytes: int
    detail: dict[str, Any]


def parse_manifest(
    raw_text: str,
    *,
    expected_sha256: str,
    settings: ModelTrainingSettings,
) -> tuple[ModelTrainingManifest, ModelTrainingBase]:
    """Parse and statically check ``training-manifest.json`` against settings."""
    raw_bytes = raw_text.encode("utf-8")
    if len(raw_bytes) > MAX_MANIFEST_BYTES:
        raise ArtifactRejected(
            "manifest_too_large",
            f"manifest exceeds {MAX_MANIFEST_BYTES} bytes",
        )
    actual_sha = hashlib.sha256(raw_bytes).hexdigest()
    if actual_sha != expected_sha256:
        raise ArtifactRejected(
            "manifest_sha256_mismatch",
            f"expected {expected_sha256}, got {actual_sha}",
        )
    try:
        payload = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        raise ArtifactRejected("invalid_manifest_json", str(exc)) from exc
    if not isinstance(payload, dict):
        raise ArtifactRejected(
            "invalid_manifest", "manifest root must be a JSON object"
        )
    try:
        manifest = ModelTrainingManifest.model_validate(payload)
    except ValidationError as exc:
        raise ArtifactRejected("invalid_manifest", exc.errors()[0]["msg"]) from exc

    if manifest.license.lower() not in ALLOWED_LICENSES:
        raise ArtifactRejected(
            "disallowed_license",
            f"license {manifest.license!r} not in {ALLOWED_LICENSES}",
        )
    base = settings.base(manifest.base_id)
    if base is None:
        raise ArtifactRejected(
            "base_not_allowlisted", f"base_id {manifest.base_id!r} is not allowlisted"
        )
    if base.target_role != manifest.target_role:
        raise ArtifactRejected(
            "role_mismatch",
            f"base {base.base_id!r} targets {base.target_role!r}, "
            f"not {manifest.target_role!r}",
        )
    if manifest.total_bytes() > settings.max_total_bytes:
        raise ArtifactRejected(
            "bundle_too_large",
            f"total_bytes {manifest.total_bytes()} exceeds {settings.max_total_bytes}",
        )
    if manifest.dataset_bytes() > settings.max_dataset_bytes:
        raise ArtifactRejected(
            "dataset_too_large",
            f"dataset_bytes {manifest.dataset_bytes()} exceeds "
            f"{settings.max_dataset_bytes}",
        )
    for entry in manifest.files:
        _check_allowed_file_path(
            entry.path, allow_weights=(manifest.kind == "recipe_data_weights")
        )
    return manifest, base


def _check_allowed_file_path(path: str, *, allow_weights: bool) -> None:
    lower = path.lower()
    if any(lower.endswith(sfx) for sfx in FORBIDDEN_SUFFIXES):
        raise ArtifactRejected("forbidden_file", f"disallowed file format: {path}")
    if lower.endswith(ALLOWED_DATA_SUFFIXES):
        return
    if allow_weights and lower.endswith(ALLOWED_WEIGHT_SUFFIXES):
        return
    raise ArtifactRejected(
        "unsupported_file_type",
        f"file {path!r} is not an allowed manifest/recipe/dataset file",
    )


def parse_and_validate_recipe(
    raw_bytes: bytes,
    *,
    manifest: ModelTrainingManifest,
    base: ModelTrainingBase,
    settings: ModelTrainingSettings,
) -> tuple[TrainingRecipe, str]:
    """Validate declarative ``recipe.json`` and return canonical recipe hash."""
    if len(raw_bytes) > MAX_RECIPE_BYTES:
        raise ArtifactRejected(
            "recipe_too_large", f"recipe exceeds {MAX_RECIPE_BYTES} bytes"
        )
    try:
        payload = json.loads(raw_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ArtifactRejected("invalid_recipe_json", str(exc)) from exc
    if not isinstance(payload, dict):
        raise ArtifactRejected("invalid_recipe", "recipe root must be a JSON object")
    try:
        recipe = TrainingRecipe.model_validate(payload)
    except ValidationError as exc:
        raise ArtifactRejected("invalid_recipe", exc.errors()[0]["msg"]) from exc

    if recipe.base_id != manifest.base_id:
        raise ArtifactRejected(
            "recipe_base_mismatch",
            f"recipe base_id {recipe.base_id!r} != "
            f"manifest base_id {manifest.base_id!r}",
        )
    if recipe.target_role != manifest.target_role:
        raise ArtifactRejected(
            "recipe_role_mismatch",
            f"recipe target_role {recipe.target_role!r} != "
            f"manifest {manifest.target_role!r}",
        )
    if len(recipe.stages) > settings.max_stages:
        raise ArtifactRejected(
            "too_many_stages",
            f"recipe has {len(recipe.stages)} stages, max is {settings.max_stages}",
        )
    if recipe.total_steps() > settings.max_total_steps:
        raise ArtifactRejected(
            "too_many_steps",
            f"recipe total_steps {recipe.total_steps()} exceeds "
            f"{settings.max_total_steps}",
        )

    manifest_paths = {f.path for f in manifest.files}
    allowed_targets = set(base.lora_target_modules)
    for stage in recipe.stages:
        if stage.dataset_file not in manifest_paths:
            raise ArtifactRejected(
                "missing_stage_dataset",
                f"stage {stage.name!r} references {stage.dataset_file!r} "
                "not in manifest",
            )
        if stage.lora_rank > settings.max_lora_rank:
            raise ArtifactRejected(
                "lora_rank_exceeded",
                f"stage {stage.name!r} lora_rank {stage.lora_rank} > "
                f"{settings.max_lora_rank}",
            )
        if stage.max_seq_len > settings.max_seq_len:
            raise ArtifactRejected(
                "seq_len_exceeded",
                f"stage {stage.name!r} max_seq_len {stage.max_seq_len} > "
                f"{settings.max_seq_len}",
            )
        bad_targets = sorted(set(stage.target_modules) - allowed_targets)
        if bad_targets:
            raise ArtifactRejected(
                "invalid_lora_targets",
                f"stage {stage.name!r} targets {bad_targets} not in base allowlist",
            )

    canonical_recipe = {
        "schema": recipe.schema_id,
        "target_role": recipe.target_role,
        "base_id": recipe.base_id,
        "parent_king_id": recipe.parent_king_id,
        "stages": [
            {
                "name": s.name,
                "method": s.method,
                "dataset_file": s.dataset_file,
                "steps": s.steps,
                "learning_rate": s.learning_rate,
                "warmup_ratio": s.warmup_ratio,
                "lr_schedule": s.lr_schedule,
                "batch_size": s.batch_size,
                "max_seq_len": s.max_seq_len,
                "lora_rank": s.lora_rank,
                "lora_alpha": s.lora_alpha,
                "lora_dropout": s.lora_dropout,
                "target_modules": sorted(s.target_modules),
                "loss_weighting": s.loss_weighting,
                "kl_coef": s.kl_coef,
                "beta": s.beta,
                "seed": s.seed,
            }
            for s in recipe.stages
        ],
    }
    encoded = json.dumps(
        canonical_recipe, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    return recipe, hashlib.sha256(encoded).hexdigest()


def _validate_example_for_method(
    obj: dict[str, Any], method: str, line_no: int
) -> None:
    if method == "sft":
        msgs = obj.get("messages")
        has_messages = (
            isinstance(msgs, list)
            and len(msgs) >= 2
            and all(
                isinstance(m, dict)
                and isinstance(m.get("role"), str)
                and bool(m["role"].strip())
                and (
                    isinstance(m.get("content"), (str, list))
                    or isinstance(m.get("tool_calls"), list)
                )
                for m in msgs
            )
        )
        has_pair = isinstance(obj.get("prompt"), str) and isinstance(
            obj.get("completion"), str
        )
        if not (has_messages or has_pair):
            raise ArtifactRejected(
                "invalid_sft_example",
                f"line {line_no}: SFT example needs valid 'messages' (>=2) "
                "or 'prompt'+'completion'",
            )
    elif method == "dpo":
        if not (
            isinstance(obj.get("prompt"), (str, list))
            and isinstance(obj.get("chosen"), (str, list))
            and isinstance(obj.get("rejected"), (str, list))
        ):
            raise ArtifactRejected(
                "invalid_dpo_example",
                f"line {line_no}: DPO example requires 'prompt', 'chosen', "
                "and 'rejected'",
            )
    elif method == "grpo":
        if not (
            isinstance(obj.get("prompt"), (str, list))
            and any(k in obj for k in ("verifier", "ground_truth"))
        ):
            raise ArtifactRejected(
                "invalid_grpo_example",
                f"line {line_no}: GRPO example requires 'prompt' and "
                "verifier/ground-truth metadata",
            )


def _safe_bundle_path(root: Path, rel_path: str) -> Path:
    """Resolve ``rel_path`` under ``root``, rejecting traversal outside ``root``."""
    if rel_path.startswith("/") or "\\" in rel_path or ".." in rel_path.split("/"):
        raise ArtifactRejected("invalid_path", f"path {rel_path!r} escapes bundle root")
    root_resolved = root.resolve()
    target = (root_resolved / rel_path).resolve()
    if not target.is_relative_to(root_resolved):
        raise ArtifactRejected(
            "path_traversal", f"path {rel_path!r} resolves outside bundle root"
        )
    return target


def screen_local_bundle(
    root: Path,
    *,
    manifest: ModelTrainingManifest,
    base: ModelTrainingBase,
    settings: ModelTrainingSettings,
    repo_files: list[str] | None = None,
) -> BundleScreenResult:
    """Screen already-downloaded bundle files on disk and compute canonical digests."""
    if repo_files is not None:
        for path in repo_files:
            lower = path.lower()
            if any(lower.endswith(sfx) for sfx in FORBIDDEN_SUFFIXES):
                raise ArtifactRejected(
                    "forbidden_repo_file",
                    f"repository contains disallowed file {path!r}",
                )

    # Verify manifest file types, sizes, and SHA-256 on disk.
    allow_weights = manifest.kind == "recipe_data_weights"
    manifest_paths: set[str] = set()
    for entry in manifest.files:
        _check_allowed_file_path(entry.path, allow_weights=allow_weights)
        file_path = _safe_bundle_path(root, entry.path)
        if not file_path.is_file():
            raise ArtifactRejected("missing_file", f"{entry.path!r} not found")
        size, digest = _hash_file(file_path)
        if size != entry.bytes:
            raise ArtifactRejected(
                "file_size_mismatch",
                f"{entry.path!r}: expected {entry.bytes} bytes, got {size}",
            )
        if digest != entry.sha256:
            raise ArtifactRejected(
                "file_sha256_mismatch",
                f"{entry.path!r}: expected {entry.sha256}, got {digest}",
            )
        manifest_paths.add(entry.path)

    if manifest.recipe_file not in manifest_paths:
        raise ArtifactRejected(
            "recipe_not_in_manifest",
            f"recipe_file {manifest.recipe_file!r} is not listed in manifest.files",
        )
    recipe_path = _safe_bundle_path(root, manifest.recipe_file)
    recipe, canonical_recipe_sha = parse_and_validate_recipe(
        recipe_path.read_bytes(),
        manifest=manifest,
        base=base,
        settings=settings,
    )

    if manifest.checkpoints is not None:
        try:
            check_checkpoint_chain(manifest.checkpoints, recipe=recipe)
        except AttestationRejected as exc:
            raise ArtifactRejected(exc.code, exc.detail) from exc

    example_hashes: set[str] = set()
    total_examples = 0
    stage_counts: dict[str, int] = {}
    for stage in recipe.stages:
        ds_path = _safe_bundle_path(root, stage.dataset_file)
        stage_n = 0
        try:
            with ds_path.open("r", encoding="utf-8") as fh:
                for line_no, raw_line in enumerate(fh, start=1):
                    line = raw_line.strip()
                    if not line:
                        continue
                    try:
                        obj = json.loads(line)
                    except json.JSONDecodeError as exc:
                        raise ArtifactRejected(
                            "invalid_jsonl",
                            f"{stage.dataset_file}:{line_no}: {exc}",
                        ) from exc
                    if not isinstance(obj, dict):
                        raise ArtifactRejected(
                            "invalid_jsonl_row",
                            f"{stage.dataset_file}:{line_no}: "
                            "row must be a JSON object",
                        )
                    _validate_example_for_method(obj, stage.method, line_no)
                    total_examples += 1
                    stage_n += 1
                    if total_examples > settings.max_examples:
                        raise ArtifactRejected(
                            "too_many_examples",
                            "example count exceeds max_examples "
                            f"({settings.max_examples})",
                        )
                    canon = json.dumps(
                        obj, sort_keys=True, separators=(",", ":")
                    ).encode("utf-8")
                    example_hashes.add(hashlib.sha256(canon).hexdigest())
        except UnicodeDecodeError as exc:
            raise ArtifactRejected(
                "invalid_utf8",
                f"{stage.dataset_file}: invalid UTF-8: {exc}",
            ) from exc
        if stage_n == 0:
            raise ArtifactRejected(
                "empty_dataset",
                f"stage {stage.name!r} dataset {stage.dataset_file!r} has 0 examples",
            )
        stage_counts[stage.name] = stage_n

    ds_hasher = hashlib.sha256()
    for ex_hash in sorted(example_hashes):
        ds_hasher.update(ex_hash.encode("ascii"))
        ds_hasher.update(b"\n")
    canonical_dataset_sha = ds_hasher.hexdigest()
    canonical_bundle_sha = hashlib.sha256(
        f"{canonical_recipe_sha}:{canonical_dataset_sha}".encode("ascii")
    ).hexdigest()

    return BundleScreenResult(
        recipe=recipe,
        canonical_recipe_sha256=canonical_recipe_sha,
        canonical_dataset_sha256=canonical_dataset_sha,
        canonical_bundle_sha256=canonical_bundle_sha,
        example_count=total_examples,
        example_hashes=frozenset(example_hashes),
        stage_count=len(recipe.stages),
        total_steps=recipe.total_steps(),
        dataset_bytes=manifest.dataset_bytes(),
        total_bytes=manifest.total_bytes(),
        detail={
            "stage_counts": stage_counts,
            "unique_examples": len(example_hashes),
            "total_examples": total_examples,
            "methods": [s.method for s in recipe.stages],
        },
    )


def compute_dataset_overlap(
    candidate_hashes: frozenset[str],
    other_unreleased_hashes: frozenset[str],
    *,
    public_released_hashes: frozenset[str] = frozenset(),
) -> float:
    """Fraction of non-public candidate examples copied from an unreleased submission.

    Examples that appeared in ANY previously crowned public release are excluded
    from the candidate and other sets so building on prior winners never triggers
    a false-positive copy rejection (SN118 Nov-16 public provenance invariant).
    """
    cand_novel = candidate_hashes - public_released_hashes
    if not cand_novel:
        return 0.0
    other_novel = other_unreleased_hashes - public_released_hashes
    if not other_novel:
        return 0.0
    return len(cand_novel & other_novel) / len(cand_novel)


def _hash_file(path: Path) -> tuple[int, str]:
    h = hashlib.sha256()
    total = 0
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(CHUNK_BYTES)
            if not chunk:
                break
            total += len(chunk)
            h.update(chunk)
    return total, h.hexdigest()


class HuggingFaceBundleFetcher:
    """Download pinned revision files from Hugging Face Hub with strict byte caps."""

    def __init__(
        self, *, endpoint: str | None = None, token: str | None = None
    ) -> None:
        self._endpoint = endpoint
        self._token = token

    def list_files(self, hf_repo: str, revision: str) -> list[str]:
        try:
            from huggingface_hub import HfApi

            api = HfApi(endpoint=self._endpoint, token=self._token)
            return list(api.list_repo_files(repo_id=hf_repo, revision=revision))
        except Exception as exc:  # noqa: BLE001
            raise ArtifactUnavailable(f"list_repo_files failed: {exc}") from exc

    def download_file(
        self,
        hf_repo: str,
        revision: str,
        path: str,
        dest: Path,
        *,
        max_bytes: int,
    ) -> tuple[int, str]:
        from huggingface_hub import HfApi, hf_hub_download

        api = HfApi(endpoint=self._endpoint, token=self._token)
        try:
            info = api.model_info(
                repo_id=hf_repo, revision=revision, files_metadata=True
            )
        except Exception as exc:  # noqa: BLE001
            raise ArtifactUnavailable(
                f"file metadata lookup for {path!r} failed: {exc}"
            ) from exc
        remote_size = next(
            (s.size for s in (info.siblings or []) if s.rfilename == path), None
        )
        if remote_size is None:
            raise ArtifactUnavailable(f"size metadata unavailable for {path!r}")
        if remote_size > max_bytes:
            raise ArtifactRejected(
                "file_exceeds_limit",
                f"{path!r} is {remote_size} bytes, exceeds {max_bytes}",
            )
        try:
            cached = Path(
                hf_hub_download(
                    repo_id=hf_repo,
                    revision=revision,
                    filename=path,
                    endpoint=self._endpoint,
                    token=self._token,
                )
            )
        except Exception as exc:  # noqa: BLE001
            raise ArtifactUnavailable(f"download {path!r} failed: {exc}") from exc

        dest.parent.mkdir(parents=True, exist_ok=True)
        h = hashlib.sha256()
        total = 0
        with cached.open("rb") as src, dest.open("wb") as out:
            while True:
                chunk = src.read(CHUNK_BYTES)
                if not chunk:
                    break
                total += len(chunk)
                if total > max_bytes:
                    raise ArtifactRejected(
                        "file_exceeds_limit",
                        f"{path!r} exceeded {max_bytes} bytes during download",
                    )
                h.update(chunk)
                out.write(chunk)
        return total, h.hexdigest()


def fetch_and_screen_bundle(
    fetcher: BundleFetcher,
    *,
    hf_repo: str,
    revision: str,
    manifest: ModelTrainingManifest,
    manifest_sha256: str,
    base: ModelTrainingBase,
    settings: ModelTrainingSettings,
    work_dir: Path,
) -> BundleScreenResult:
    """Download pinned manifest + bundle files into ``work_dir`` and screen them."""
    repo_files = fetcher.list_files(hf_repo, revision)
    manifest_dest = work_dir / MANIFEST_FILENAME
    _, remote_manifest_sha = fetcher.download_file(
        hf_repo,
        revision,
        MANIFEST_FILENAME,
        manifest_dest,
        max_bytes=MAX_MANIFEST_BYTES,
    )
    if remote_manifest_sha != manifest_sha256:
        raise ArtifactRejected(
            "remote_manifest_mismatch",
            f"remote {MANIFEST_FILENAME} sha {remote_manifest_sha} "
            f"!= {manifest_sha256}",
        )
    for entry in manifest.files:
        fetcher.download_file(
            hf_repo,
            revision,
            entry.path,
            _safe_bundle_path(work_dir, entry.path),
            max_bytes=entry.bytes,
        )
    return screen_local_bundle(
        work_dir,
        manifest=manifest,
        base=base,
        settings=settings,
        repo_files=repo_files,
    )
