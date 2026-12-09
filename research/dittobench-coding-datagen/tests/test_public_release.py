from __future__ import annotations

import json
from pathlib import Path

import pytest
from legacy_pack import legacy_practice_pack

from dittobench_coding_datagen.model import CorpusError
from dittobench_coding_datagen.public_release import (
    build_public_practice_release,
    verify_public_practice_release,
)

ROOT = Path(__file__).parents[1]
PACK = legacy_practice_pack()


def _artifact(output: Path, suffix: str) -> Path:
    return next(output.glob(f"*{suffix}"))


def test_public_practice_release_rejects_tampered_artifacts_and_unsafe_output(
    tmp_path: Path,
) -> None:
    output = tmp_path / "release"
    build_public_practice_release(PACK, output)
    archive = _artifact(output, ".tar.gz")
    descriptor = _artifact(output, ".release.json")
    archive.write_bytes(archive.read_bytes() + b"tampered")
    with pytest.raises(CorpusError, match="does not match archive"):
        verify_public_practice_release(archive=archive, descriptor=descriptor)

    output = tmp_path / "release-with-manifest-drift"
    build_public_practice_release(PACK, output)
    (output / "manifest.json").write_text("{}\n", encoding="utf-8")
    with pytest.raises(CorpusError, match="does not match manifest copy"):
        verify_public_practice_release(
            archive=_artifact(output, ".tar.gz"),
            descriptor=_artifact(output, ".release.json"),
        )

    with pytest.raises(CorpusError, match="inside the practice pack"):
        build_public_practice_release(PACK, PACK / "release")

    with pytest.raises(CorpusError, match="root or mountpoint"):
        build_public_practice_release(PACK, Path("/"), replace=True)


def test_public_practice_release_rejects_descriptor_identity_drift(
    tmp_path: Path,
) -> None:
    output = tmp_path / "release"
    build_public_practice_release(PACK, output)
    archive = _artifact(output, ".tar.gz")
    descriptor = _artifact(output, ".release.json")
    body = json.loads(descriptor.read_bytes())
    body["practice_pack_id"] = "../../not-a-pack"
    descriptor.write_text(json.dumps(body), encoding="utf-8")
    with pytest.raises(CorpusError, match="pack identity"):
        verify_public_practice_release(archive=archive, descriptor=descriptor)


def test_public_practice_release_rejects_oversized_descriptor(
    tmp_path: Path,
) -> None:
    output = tmp_path / "release"
    build_public_practice_release(PACK, output)
    archive = _artifact(output, ".tar.gz")
    descriptor = _artifact(output, ".release.json")
    descriptor.write_bytes(b"{" + (b"x" * (1 << 20)) + b"}")
    with pytest.raises(CorpusError, match="exceeds its byte bound"):
        verify_public_practice_release(archive=archive, descriptor=descriptor)
