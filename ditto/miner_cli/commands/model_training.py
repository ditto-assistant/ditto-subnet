"""``ditto model-training``: SN118 Data + Methodology + Weights competition (shadow).

Miners submit an inert declarative multi-stage training recipe (``recipe.json``)
plus curated JSONL dataset(s) committed on chain as ``dmt1:<manifest_sha256>``.
Ditto's trusted GPU trainer replays the recipe on top of the season's rolling
King model, verifies KL drift, recitation, and paired statistical improvement,
and publicly releases crowned winners' datasets and recipes while keeping
non-crowned submissions private.

Contract: ``docs/research/cpm/model-training-competition-v1.md``.

Subcommands:
* ``init-recipe DIR``: scaffold a starter ``recipe.json`` + sample ``data/sft.jsonl``.
* ``manifest DIR``: hash recipe + datasets and write ``training-manifest.json``.
  For ``--kind recipe_data_weights``, ``--checkpoint-log FILE.jsonl`` commits a
  Proof-of-Learning checkpoint chain (Lane 1 spot-checks) and
  ``--attestation FILE.json`` embeds a ``ditto-training-attestation-v1`` receipt
  from Ditto's attested training sandbox (Lane 2: no retraining).
* ``validate DIR``: run local offline schema, bounds, and canonical-hash checks.
* ``commit --manifest PATH``: commit ``dmt1:<manifest_sha256>`` on chain.
* ``submit --repo OWNER/NAME --revision SHA --manifest PATH``: sign and submit.
* ``status`` / ``board`` / ``releases``: inspect status, board, and crowned library.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import time
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from ditto.miner_cli.api_client import ApiClient
from ditto.miner_cli.errors import MinerCliError
from ditto.miner_cli.network import resolve_network
from ditto.miner_cli.wallet import load_wallet, resolve_wallet_names

SIGNATURE_DOMAIN = "ditto-model-training-v1"
COMMITMENT_PREFIX = "dmt1:"
MANIFEST_SCHEMA = "ditto-model-training-manifest-v1"
MANIFEST_FILENAME = "training-manifest.json"
RECIPE_SCHEMA = "ditto-training-recipe-v1"
RECIPE_FILENAME = "recipe.json"
TRACK = "model_training"
ALLOWED_LICENSES = ("apache-2.0", "mit")
ALLOWED_ROLES = ("executor", "cpm", "docpointer", "tools_head")
ALLOWED_KINDS = ("recipe_data", "recipe_data_weights")
ALLOWED_METHODS = ("sft", "dpo", "grpo")
DEFAULT_NETUID = 118
CHUNK_BYTES = 1 << 20
MAX_MANIFEST_BYTES = 128 << 10
ADAPTER_CONFIG_FILE = "adapter_config.json"
ADAPTER_MODEL_FILE = "adapter_model.safetensors"
ATTESTATION_SCHEMA = "ditto-training-attestation-v1"
MAX_CHECKPOINTS = 32

_HF_REPO = re.compile(
    r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,95}/[A-Za-z0-9][A-Za-z0-9_.-]{0,95}$"
)
_REVISION = re.compile(r"^[0-9a-f]{40}$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
FORBIDDEN_SUFFIXES = (
    ".py",
    ".pyc",
    ".pyo",
    ".so",
    ".dylib",
    ".sh",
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


class ModelTrainingError(MinerCliError):
    """A model-training CLI command refused its input or could not complete."""


def build_signature_payload(
    *,
    hotkey: str,
    hf_repo: str,
    revision: str,
    manifest_sha256: str,
    ts: int,
    nonce: UUID | str,
) -> bytes:
    return (
        f"{SIGNATURE_DOMAIN}:{hotkey}:{hf_repo}:{revision}:"
        f"{manifest_sha256}:{ts}:{nonce}"
    ).encode("ascii")


def commitment_value(manifest_sha256: str) -> str:
    if not _SHA256.fullmatch(manifest_sha256):
        raise ModelTrainingError("manifest_sha256 must be 64 lowercase hex digits")
    return f"{COMMITMENT_PREFIX}{manifest_sha256}"


def sha256_bytes(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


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


def file_set_sha256(entries: dict[str, str]) -> str:
    """Order-invariant digest of ``path -> sha256`` pairs (matches Platform)."""
    lines = "".join(f"{path}\t{entries[path]}\n" for path in sorted(entries))
    return hashlib.sha256(lines.encode("utf-8")).hexdigest()


def load_checkpoint_log(root: Path, log_path: Path) -> list[dict[str, Any]]:
    """Read a JSONL checkpoint log: one object per committed checkpoint.

    Each line needs ``step``, ``stage``, ``path`` (a ``.safetensors`` file under
    the bundle), ``loss``, ``data_seed`` and ``batch_offset``. The last entry must
    be the submitted ``adapter_model.safetensors`` at the recipe's final step.
    """
    entries: list[dict[str, Any]] = []
    for line_no, raw_line in enumerate(
        log_path.read_text(encoding="utf-8").splitlines(), start=1
    ):
        if not raw_line.strip():
            continue
        try:
            obj = json.loads(raw_line)
        except json.JSONDecodeError as exc:
            raise ModelTrainingError(f"{log_path}:{line_no}: {exc}") from exc
        if not isinstance(obj, dict):
            raise ModelTrainingError(f"{log_path}:{line_no}: expected an object")
        missing = {"step", "stage", "path", "loss", "data_seed", "batch_offset"} - set(
            obj
        )
        if missing:
            raise ModelTrainingError(f"{log_path}:{line_no}: missing {sorted(missing)}")
        path = str(obj["path"])
        if not path.endswith(".safetensors"):
            raise ModelTrainingError(f"{log_path}:{line_no}: path must be .safetensors")
        _, digest = _hash_file(_safe_bundle_path(root, path))
        entries.append(
            {
                "step": int(obj["step"]),
                "stage": str(obj["stage"]),
                "path": path,
                "sha256": digest,
                "loss": float(obj["loss"]),
                "data_seed": int(obj["data_seed"]),
                "batch_offset": int(obj["batch_offset"]),
            }
        )
    if not entries or len(entries) > MAX_CHECKPOINTS:
        raise ModelTrainingError(
            f"checkpoint log must have 1-{MAX_CHECKPOINTS} entries"
        )
    entries.sort(key=lambda e: e["step"])
    if entries[-1]["path"] != ADAPTER_MODEL_FILE:
        raise ModelTrainingError(
            f"the last checkpoint must be {ADAPTER_MODEL_FILE} at the final step"
        )
    return entries


def scaffold_starter_bundle(
    root: Path, *, role: str = "executor", base_id: str = "qwen3.5-2b"
) -> tuple[Path, Path]:
    """Create a starter ``recipe.json`` + ``data/sft_train.jsonl`` in ``root``."""
    root.mkdir(parents=True, exist_ok=True)
    data_dir = root / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    recipe_path = root / RECIPE_FILENAME
    dataset_path = data_dir / "sft_train.jsonl"
    if recipe_path.exists():
        raise ModelTrainingError(f"{recipe_path} already exists")
    starter_recipe = {
        "schema": RECIPE_SCHEMA,
        "target_role": role,
        "base_id": base_id,
        "parent_king_id": "base",
        "stages": [
            {
                "name": "stage-1-sft",
                "method": "sft",
                "dataset_file": "data/sft_train.jsonl",
                "steps": 200,
                "learning_rate": 5e-5,
                "warmup_ratio": 0.05,
                "lr_schedule": "cosine",
                "batch_size": 16,
                "max_seq_len": 6144,
                "lora_rank": 32,
                "lora_alpha": 64,
                "lora_dropout": 0.05,
                "target_modules": [
                    "q_proj",
                    "k_proj",
                    "v_proj",
                    "o_proj",
                    "gate_proj",
                    "up_proj",
                    "down_proj",
                ],
                "loss_weighting": "assistant_only",
                "kl_coef": 0.0,
                "beta": 0.1,
                "seed": 42,
            }
        ],
        "methodology_notes": (
            "Describe your data curation, filtering, and multi-stage recipe here."
        ),
    }
    recipe_path.write_text(
        json.dumps(starter_recipe, indent=2) + "\n", encoding="utf-8"
    )
    if not dataset_path.exists():
        sample = {
            "messages": [
                {"role": "user", "content": "Summarize how to verify a recipe bundle."},
                {
                    "role": "assistant",
                    "content": (
                        "Run `ditto model-training validate <dir>` to check "
                        "JSONL rows, bounds, and canonical hashes before committing."
                    ),
                },
            ]
        }
        dataset_path.write_text(json.dumps(sample) + "\n", encoding="utf-8")
    return recipe_path, dataset_path


def _safe_bundle_path(root: Path, rel_path: str) -> Path:
    if rel_path.startswith("/") or "\\" in rel_path or ".." in rel_path.split("/"):
        raise ModelTrainingError(f"path {rel_path!r} escapes bundle root")
    root_resolved = root.resolve()
    target = (root_resolved / rel_path).resolve()
    if not target.is_relative_to(root_resolved):
        raise ModelTrainingError(f"path {rel_path!r} resolves outside bundle root")
    return target


def build_manifest(
    root: Path,
    *,
    role: str,
    base_id: str,
    kind: str,
    license_id: str,
    attestation: str,
    checkpoint_log: Path | None = None,
    sandbox_attestation: Path | None = None,
) -> tuple[Path, str]:
    """Hash recipe + dataset files in ``root`` and write ``training-manifest.json``."""
    if kind != "recipe_data_weights" and (
        checkpoint_log is not None or sandbox_attestation is not None
    ):
        raise ModelTrainingError(
            "--checkpoint-log and --attestation require --kind recipe_data_weights"
        )
    if role not in ALLOWED_ROLES:
        raise ModelTrainingError(f"target_role must be one of {ALLOWED_ROLES}")
    if kind not in ALLOWED_KINDS:
        raise ModelTrainingError(f"kind must be one of {ALLOWED_KINDS}")
    if license_id.lower() not in ALLOWED_LICENSES:
        raise ModelTrainingError(f"license must be one of {ALLOWED_LICENSES}")
    recipe_path = root / RECIPE_FILENAME
    if not recipe_path.is_file():
        raise ModelTrainingError(f"missing {RECIPE_FILENAME} in {root}")

    recipe_obj = json.loads(recipe_path.read_text(encoding="utf-8"))
    stage_files = sorted(
        {
            str(stage["dataset_file"])
            for stage in recipe_obj.get("stages", [])
            if isinstance(stage, dict) and stage.get("dataset_file")
        }
    )
    if not stage_files:
        raise ModelTrainingError(
            "recipe.json must list at least one stage dataset_file"
        )

    rel_paths = [RECIPE_FILENAME, *stage_files]
    if kind == "recipe_data_weights":
        for extra in (ADAPTER_CONFIG_FILE, ADAPTER_MODEL_FILE):
            if not (root / extra).is_file():
                raise ModelTrainingError(f"kind {kind} requires {extra} in {root}")
            rel_paths.append(extra)
    checkpoints: list[dict[str, Any]] | None = None
    if checkpoint_log is not None:
        checkpoints = load_checkpoint_log(root, checkpoint_log)
        for entry in checkpoints:
            if entry["path"] not in rel_paths:
                rel_paths.append(entry["path"])

    files_entries: list[dict[str, Any]] = []
    for rel in rel_paths:
        if any(rel.lower().endswith(sfx) for sfx in FORBIDDEN_SUFFIXES):
            raise ModelTrainingError(f"forbidden file format: {rel}")
        fp = _safe_bundle_path(root, rel)
        if not fp.is_file():
            raise ModelTrainingError(f"referenced file not found: {rel}")
        size, digest = _hash_file(fp)
        files_entries.append({"path": rel, "sha256": digest, "bytes": size})

    manifest: dict[str, Any] = {
        "schema": MANIFEST_SCHEMA,
        "track": TRACK,
        "target_role": role,
        "base_id": base_id,
        "kind": kind,
        "recipe_file": RECIPE_FILENAME,
        "files": files_entries,
        "license": license_id.lower(),
        "data_provenance_attestation": attestation,
    }
    if checkpoints is not None:
        prev = 0
        gap = 1
        for entry in checkpoints:
            gap = max(gap, entry["step"] - prev)
            prev = entry["step"]
        manifest["checkpoints"] = {"every_n_steps": gap, "entries": checkpoints}
    if sandbox_attestation is not None:
        envelope = json.loads(sandbox_attestation.read_text(encoding="utf-8"))
        # Accept either the bare envelope or the sandbox run result wrapping it.
        envelope = envelope.get("attestation", envelope)
        if not isinstance(envelope, dict) or not isinstance(
            envelope.get("receipt"), dict
        ):
            raise ModelTrainingError("attestation file must contain receipt+signature")
        manifest["attestation"] = {
            "receipt": envelope["receipt"],
            "signature": envelope.get("signature"),
        }
        _check_attestation_binding(manifest, stage_files)
    raw = (json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode("utf-8")
    if len(raw) > MAX_MANIFEST_BYTES:
        raise ModelTrainingError(f"manifest exceeds {MAX_MANIFEST_BYTES} bytes")
    out_path = root / MANIFEST_FILENAME
    out_path.write_bytes(raw)
    return out_path, sha256_bytes(raw)


def _check_attestation_binding(
    manifest: dict[str, Any], dataset_paths: list[str]
) -> None:
    """Local check that a sandbox receipt names exactly these bundle files.

    Platform also verifies the Ed25519 signature against its trusted keys; this
    only catches a receipt paired with the wrong recipe, data or adapter.
    """
    envelope = manifest.get("attestation") or {}
    receipt = envelope.get("receipt") or {}
    if receipt.get("schema") != ATTESTATION_SCHEMA:
        raise ModelTrainingError(
            f"attestation receipt schema must be {ATTESTATION_SCHEMA}"
        )
    by_path = {f["path"]: f["sha256"] for f in manifest.get("files", [])}
    recipe_path = manifest.get("recipe_file", RECIPE_FILENAME)
    # Exactly the recipe's stage datasets, as Platform binds them.
    datasets = {p: str(by_path.get(p)) for p in dataset_paths}
    expected = {
        "recipe_sha256": by_path.get(recipe_path),
        "dataset_sha256": file_set_sha256(datasets),
        "adapter_config_sha256": by_path.get(ADAPTER_CONFIG_FILE),
        "adapter_model_sha256": by_path.get(ADAPTER_MODEL_FILE),
    }
    for field, want in expected.items():
        if receipt.get(field) != want:
            raise ModelTrainingError(
                f"attestation {field} does not match this bundle; publish the "
                "exact files the attested sandbox produced"
            )


def validate_bundle_dir(root: Path) -> dict[str, Any]:
    """Offline pre-flight validation of manifest, recipe, and JSONL datasets."""
    manifest_path = root / MANIFEST_FILENAME
    if not manifest_path.is_file():
        raise ModelTrainingError(f"missing {MANIFEST_FILENAME} in {root}")
    raw = manifest_path.read_bytes()
    manifest_digest = sha256_bytes(raw)
    manifest = json.loads(raw.decode("utf-8"))
    if manifest.get("schema") != MANIFEST_SCHEMA:
        raise ModelTrainingError(
            f"unexpected manifest schema {manifest.get('schema')!r}"
        )

    files = manifest.get("files")
    if not isinstance(files, list) or not files:
        raise ModelTrainingError("manifest must contain a non-empty files array")
    manifest_paths: set[str] = set()
    for entry in files:
        if (
            not isinstance(entry, dict)
            or not isinstance(entry.get("path"), str)
            or not isinstance(entry.get("bytes"), int)
            or isinstance(entry.get("bytes"), bool)
            or not isinstance(entry.get("sha256"), str)
        ):
            raise ModelTrainingError(
                "each manifest files entry must have string path, int bytes, "
                "and string sha256"
            )
        rel = entry["path"]
        if any(rel.lower().endswith(sfx) for sfx in FORBIDDEN_SUFFIXES):
            raise ModelTrainingError(f"forbidden file format in manifest: {rel!r}")
        fp = _safe_bundle_path(root, rel)
        if not fp.is_file():
            raise ModelTrainingError(f"missing file {rel!r}")
        size, digest = _hash_file(fp)
        if size != entry["bytes"] or digest != entry["sha256"]:
            raise ModelTrainingError(
                f"checksum/size drift for {rel!r}; regenerate manifest"
            )
        manifest_paths.add(rel)

    if manifest.get("kind") == "recipe_data_weights":
        for required_adapter in (ADAPTER_CONFIG_FILE, ADAPTER_MODEL_FILE):
            if required_adapter not in manifest_paths:
                raise ModelTrainingError(
                    f"kind recipe_data_weights requires {required_adapter} in manifest"
                )
    chain = manifest.get("checkpoints")
    if chain is not None:
        entries = chain.get("entries") if isinstance(chain, dict) else None
        if not isinstance(entries, list) or not 1 <= len(entries) <= MAX_CHECKPOINTS:
            raise ModelTrainingError(
                f"checkpoints.entries must have 1-{MAX_CHECKPOINTS} entries"
            )
        for entry in entries:
            if not isinstance(entry, dict):
                raise ModelTrainingError("each checkpoints entry must be a JSON object")
            if entry.get("path") not in manifest_paths:
                raise ModelTrainingError(
                    f"checkpoint {entry.get('path')!r} must be listed in manifest files"
                )
        if entries[-1].get("path") != ADAPTER_MODEL_FILE:
            raise ModelTrainingError(
                f"the last checkpoint must be {ADAPTER_MODEL_FILE}"
            )

    recipe_file = manifest.get("recipe_file")
    if not isinstance(recipe_file, str) or not recipe_file:
        raise ModelTrainingError("manifest must specify a string recipe_file")
    if recipe_file not in manifest_paths:
        raise ModelTrainingError(
            f"manifest recipe_file {recipe_file!r} must be listed in manifest files"
        )
    recipe_path = _safe_bundle_path(root, recipe_file)
    try:
        recipe = json.loads(recipe_path.read_text(encoding="utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ModelTrainingError(
            f"invalid recipe JSON in {recipe_file!r}: {exc}"
        ) from exc
    if not isinstance(recipe, dict) or recipe.get("schema") != RECIPE_SCHEMA:
        got_schema = recipe.get("schema") if isinstance(recipe, dict) else None
        raise ModelTrainingError(f"unexpected recipe schema {got_schema!r}")
    stages = recipe.get("stages")
    if not isinstance(stages, list) or not (1 <= len(stages) <= 8):
        raise ModelTrainingError("recipe must have 1-8 stages")

    total_examples = 0
    ex_hashes: set[str] = set()
    for idx, st in enumerate(stages):
        if not isinstance(st, dict):
            raise ModelTrainingError(f"stage {idx} must be a JSON object")
        method = st.get("method")
        if method not in ALLOWED_METHODS:
            raise ModelTrainingError(f"unsupported stage method {method!r}")
        ds_rel = st.get("dataset_file")
        if not isinstance(ds_rel, str) or ds_rel not in manifest_paths:
            raise ModelTrainingError(
                f"stage dataset_file {ds_rel!r} must be listed in manifest files"
            )
        ds_path = _safe_bundle_path(root, ds_rel)
        try:
            with ds_path.open("r", encoding="utf-8") as fh:
                for line_no, raw_line in enumerate(fh, start=1):
                    line = raw_line.strip()
                    if not line:
                        continue
                    try:
                        obj = json.loads(line)
                    except json.JSONDecodeError as exc:
                        raise ModelTrainingError(
                            f"{ds_rel}:{line_no}: invalid JSON: {exc}"
                        ) from exc
                    if not isinstance(obj, dict):
                        raise ModelTrainingError(
                            f"{ds_rel}:{line_no}: expected JSON object"
                        )
                    total_examples += 1
                    ex_hashes.add(
                        hashlib.sha256(
                            json.dumps(
                                obj, sort_keys=True, separators=(",", ":")
                            ).encode("utf-8")
                        ).hexdigest()
                    )
        except UnicodeDecodeError as exc:
            raise ModelTrainingError(f"{ds_rel}: invalid UTF-8: {exc}") from exc
    if total_examples == 0:
        raise ModelTrainingError("dataset contains 0 examples")
    if manifest.get("attestation") is not None:
        _check_attestation_binding(
            manifest,
            sorted({str(st["dataset_file"]) for st in stages if isinstance(st, dict)}),
        )
    ds_h = hashlib.sha256()
    for h in sorted(ex_hashes):
        ds_h.update(h.encode("ascii") + b"\n")
    return {
        "manifest_sha256": manifest_digest,
        "commitment": commitment_value(manifest_digest),
        "stages": len(stages),
        "total_steps": sum(int(s.get("steps", 0)) for s in stages),
        "examples": total_examples,
        "unique_examples": len(ex_hashes),
        "canonical_dataset_sha256": ds_h.hexdigest(),
    }


def _load_wallet(args: argparse.Namespace) -> tuple[str, Any]:
    coldkey_name, hotkey_name = resolve_wallet_names(
        coldkey_name=getattr(args, "coldkey_name", None),
        hotkey_name=getattr(args, "hotkey_name", None),
        interactive=sys.stdin.isatty() and not getattr(args, "yes", False),
    )
    handle, wallet = load_wallet(coldkey_name=coldkey_name, hotkey_name=hotkey_name)
    return str(handle.hotkey_ss58), wallet


def _add_wallet_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--wallet.name",
        "--wallet-name",
        "--coldkey",
        dest="coldkey_name",
        default=os.environ.get("WALLET_NAME"),
    )
    parser.add_argument(
        "--wallet.hotkey",
        "--wallet-hotkey",
        "--hotkey",
        dest="hotkey_name",
        default=os.environ.get("HOTKEY_NAME"),
    )
    parser.add_argument("-y", "--yes", action="store_true")


def add_subparser(
    subparsers: argparse._SubParsersAction[argparse.ArgumentParser],
    *,
    parents: list[argparse.ArgumentParser],
) -> None:
    p = subparsers.add_parser(
        "model-training",
        help="SN118 Data + Methodology + Weights training competition (shadow)",
        parents=parents,
    )
    sub = p.add_subparsers(dest="mt_command", required=True)

    p_init = sub.add_parser("init-recipe", help="Scaffold a starter recipe + dataset")
    p_init.add_argument("dir", type=Path)
    p_init.add_argument("--role", default="executor", choices=ALLOWED_ROLES)
    p_init.add_argument("--base", default="qwen3.5-2b")

    p_man = sub.add_parser("manifest", help="Generate training-manifest.json")
    p_man.add_argument("dir", type=Path)
    p_man.add_argument("--role", default="executor", choices=ALLOWED_ROLES)
    p_man.add_argument("--base", default="qwen3.5-2b")
    p_man.add_argument("--kind", default="recipe_data", choices=ALLOWED_KINDS)
    p_man.add_argument("--license", default="apache-2.0", choices=ALLOWED_LICENSES)
    p_man.add_argument(
        "--provenance",
        "--attestation-text",
        dest="provenance",
        default="",
        help="data_provenance_attestation text",
    )
    p_man.add_argument(
        "--checkpoint-log",
        type=Path,
        help="JSONL Proof-of-Learning checkpoint log (recipe_data_weights)",
    )
    p_man.add_argument(
        "--attestation",
        dest="sandbox_attestation",
        type=Path,
        help="ditto-training-attestation-v1 receipt JSON from an attested sandbox run",
    )

    p_val = sub.add_parser(
        "validate", help="Offline validate recipe + datasets + manifest"
    )
    p_val.add_argument("dir", type=Path)

    p_commit = sub.add_parser(
        "commit", help="Write on-chain dmt1:<manifest_sha256> commitment"
    )
    p_commit.add_argument("--manifest", type=Path, required=True)
    _add_wallet_args(p_commit)
    p_commit.add_argument("--network", default="finney")
    p_commit.add_argument("--netuid", type=int, default=DEFAULT_NETUID)

    p_sub = sub.add_parser("submit", help="Sign and submit a committed training bundle")
    p_sub.add_argument("--repo", required=True)
    p_sub.add_argument("--revision", required=True)
    p_sub.add_argument("--manifest", type=Path, required=True)
    _add_wallet_args(p_sub)
    p_sub.add_argument("--network", default="finney")

    p_stat = sub.add_parser("status", help="List your model_training submissions")
    p_stat.add_argument("--ss58", dest="ss58", help="Hotkey SS58 address to list")
    _add_wallet_args(p_stat)
    p_stat.add_argument("--network", default="finney")
    p_stat.add_argument("--limit", type=int, default=20)

    p_board = sub.add_parser(
        "board", help="Show the current model_training shadow board"
    )
    p_board.add_argument("--network", default="finney")

    p_rel = sub.add_parser(
        "releases", help="List publicly released crowned datasets & recipes"
    )
    p_rel.add_argument("--network", default="finney")
    p_rel.add_argument("--limit", type=int, default=20)

    p.set_defaults(func=run)


def run(args: argparse.Namespace) -> int:
    cmd = args.mt_command
    if cmd == "init-recipe":
        recipe_path, dataset_path = scaffold_starter_bundle(
            args.dir, role=args.role, base_id=args.base
        )
        print(f"Created {recipe_path} and {dataset_path}")
        return 0
    if cmd == "manifest":
        out_path, digest = build_manifest(
            args.dir,
            role=args.role,
            base_id=args.base,
            kind=args.kind,
            license_id=args.license,
            attestation=args.provenance,
            checkpoint_log=args.checkpoint_log,
            sandbox_attestation=args.sandbox_attestation,
        )
        print(f"Wrote {out_path}")
        print(f"manifest_sha256: {digest}")
        print(f"commitment:      {commitment_value(digest)}")
        return 0
    if cmd == "validate":
        summary = validate_bundle_dir(args.dir)
        print(json.dumps(summary, indent=2))
        return 0
    if cmd == "commit":
        raw = args.manifest.read_bytes()
        digest = sha256_bytes(raw)
        commit_str = commitment_value(digest)
        hotkey, wallet = _load_wallet(args)
        import bittensor

        net = resolve_network(args.network)
        subtensor = bittensor.Subtensor(network=net.subtensor_network)
        subtensor.set_commitment(wallet=wallet, netuid=args.netuid, data=commit_str)
        print(f"Committed {commit_str} for {hotkey}")
        return 0

    network = resolve_network(getattr(args, "network", "finney"))
    base_url = getattr(args, "api_url", None) or network.api_url
    with ApiClient(base_url=base_url) as api:
        if cmd == "submit":
            if not _HF_REPO.fullmatch(args.repo):
                raise ModelTrainingError(f"invalid Hugging Face repo id: {args.repo!r}")
            if not _REVISION.fullmatch(args.revision):
                raise ModelTrainingError(
                    "revision must be a 40-character lowercase hex commit SHA"
                )
            raw = args.manifest.read_bytes()
            raw_text = raw.decode("utf-8")
            digest = sha256_bytes(raw)
            hotkey, wallet = _load_wallet(args)
            ts = int(time.time())
            nonce = uuid4()
            sig = wallet.hotkey.sign(
                build_signature_payload(
                    hotkey=hotkey,
                    hf_repo=args.repo,
                    revision=args.revision,
                    manifest_sha256=digest,
                    ts=ts,
                    nonce=nonce,
                )
            ).hex()
            resp = api.post_model_training_submission(
                {
                    "hotkey": hotkey,
                    "hf_repo": args.repo,
                    "revision": args.revision,
                    "manifest_raw": raw_text,
                    "manifest_sha256": digest,
                    "ts": ts,
                    "nonce": str(nonce),
                    "signature": sig,
                }
            )
            print(json.dumps(resp, indent=2))
            return 0
        if cmd == "status":
            hotkey = args.ss58
            if not hotkey:
                hotkey, _ = _load_wallet(args)
            print(
                json.dumps(
                    api.list_model_training_submissions(
                        hotkey=hotkey, limit=args.limit
                    ),
                    indent=2,
                )
            )
            return 0
        if cmd == "board":
            print(json.dumps(api.get_model_training_board(), indent=2))
            return 0
        if cmd == "releases":
            print(
                json.dumps(api.list_model_training_releases(limit=args.limit), indent=2)
            )
            return 0
    raise ModelTrainingError(f"unknown subcommand: {cmd}")
