"""Build the public generator starter-kit feature corpus (``guc1``).

Usage (from ``apps/platform``)::

    uv run python scripts/build_generator_public_items.py --repo ../..

Reads only ``HEAD``'s git history (never ``--all``, see SN-465) of
``miners/dittobench-generator-starter-kit`` and ``research/dittobench-datagen``
and writes ``ditto/anticopy/generator_public_items_guc1.bin.gz`` + ``.json``.
"""

from __future__ import annotations

import argparse
import gzip
import importlib.util
import json
import subprocess
import sys
from array import array
from pathlib import Path
from types import ModuleType

OUTPUT = Path(__file__).parents[1] / "ditto" / "anticopy"
MODULE = (
    Path(__file__).parents[1] / "ditto" / "api_server" / "generator_unreleased_copy.py"
)
REPO_PATHS = ("miners/dittobench-generator-starter-kit", "research/dittobench-datagen")


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("generator_unreleased_copy", MODULE)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load {MODULE}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _git(repo: Path, *args: str) -> str:
    return subprocess.check_output(["git", "-C", str(repo), *args], text=True)


def _blobs(repo: Path, paths: tuple[str, ...]) -> dict[str, str]:
    """``blob sha -> one path`` reachable from ``HEAD`` under ``paths``."""
    out: dict[str, str] = {}
    log = _git(repo, "log", "HEAD", "--format=", "--raw", "--no-abbrev", "--", *paths)
    for line in log.splitlines():
        if not line.startswith(":"):
            continue
        meta, _, path = line.partition("\t")
        fields = meta.split()
        if len(fields) >= 4 and set(fields[3]) != {"0"}:
            out.setdefault(fields[3], path.split("\t")[-1])
    for path_line in _git(repo, "ls-tree", "-r", "HEAD", "--", *paths).splitlines():
        meta, _, path = path_line.partition("\t")
        fields = meta.split()
        if len(fields) >= 3 and fields[1] == "blob":
            out.setdefault(fields[2], path)
    return out


def _read_blobs(repo: Path, shas: list[str]) -> dict[str, bytes]:
    proc = subprocess.run(
        ["git", "-C", str(repo), "cat-file", "--batch"],
        input=("\n".join(shas) + "\n").encode(),
        capture_output=True,
        check=True,
    )
    data = proc.stdout
    out: dict[str, bytes] = {}
    pos = 0
    while pos < len(data):
        header_end = data.index(b"\n", pos)
        sha, kind, size = data[pos:header_end].decode().split()
        start = header_end + 1
        out[sha] = data[start : start + int(size)] if kind == "blob" else b""
        pos = start + int(size) + 1
    return out


def collect(repo: Path, paths: tuple[str, ...], guc: ModuleType) -> set[int]:
    blobs = _blobs(repo, paths)
    keys: set[int] = set()
    shas = list(blobs)
    for i in range(0, len(shas), 2000):
        chunk = shas[i : i + 2000]
        for sha, content in _read_blobs(repo, chunk).items():
            # Strip the repo prefix so starter-kit paths look like archive paths.
            raw_path = blobs[sha]
            rel_path = raw_path
            for prefix in paths:
                if raw_path.startswith(prefix + "/"):
                    rel_path = raw_path[len(prefix) + 1 :]
                    break
            for item in guc.extract_file_items(rel_path, content):
                keys.add(item.key)
    return keys


def write_corpus(keys: set[int], *, items_version: str, head_sha: str) -> None:
    OUTPUT.mkdir(parents=True, exist_ok=True)
    sorted_keys = sorted(keys)
    arr = array("q", sorted_keys)
    if array("q", [1]).tobytes()[0] == 1:
        arr.byteswap()
    bin_path = OUTPUT / f"generator_public_items_{items_version}.bin.gz"
    with (
        bin_path.open("wb") as raw_handle,
        gzip.GzipFile(
            filename="", mode="wb", fileobj=raw_handle, compresslevel=9, mtime=0
        ) as handle,
    ):
        handle.write(arr.tobytes())
    manifest_path = OUTPUT / f"generator_public_items_{items_version}.json"
    manifest_path.write_text(
        json.dumps(
            {
                "items_version": items_version,
                "key_count": len(sorted_keys),
                "head_sha": head_sha,
                "paths": list(REPO_PATHS),
            },
            indent=2,
            sort_keys=True,
        )
        + "\n"
    )
    print(f"wrote {len(sorted_keys)} keys to {bin_path}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, default=Path(__file__).parents[3])
    args = parser.parse_args()
    guc = _load()
    head_sha = _git(args.repo, "rev-parse", "HEAD").strip()
    keys = collect(args.repo, REPO_PATHS, guc)
    write_corpus(keys, items_version=guc.ITEMS_VERSION, head_sha=head_sha)


if __name__ == "__main__":
    main()
