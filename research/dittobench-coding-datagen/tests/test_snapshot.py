from __future__ import annotations

from pathlib import Path

import pytest

from dittobench_coding_datagen.model import CorpusError
from dittobench_coding_datagen.snapshot import (
    export_sanitized_snapshot,
)


def _source(root: Path) -> Path:
    source = root / "source"
    (source / ".git").mkdir(parents=True)
    (source / ".git" / "HEAD").write_text("ref: hidden\n", encoding="utf-8")
    (source / ".github").mkdir()
    (source / ".github" / "workflow.yml").write_text("hidden\n", encoding="utf-8")
    (source / "src").mkdir()
    (source / "src" / "main.py").write_text("print('ok')\n", encoding="utf-8")
    (source / "run.sh").write_text("#!/bin/sh\n", encoding="utf-8")
    (source / "run.sh").chmod(0o755)
    return source


def test_snapshot_rejects_nested_git_and_symlinks(tmp_path: Path) -> None:
    source = _source(tmp_path)
    (source / "src" / ".git").mkdir()
    with pytest.raises(CorpusError, match="forbidden control path"):
        export_sanitized_snapshot(source, tmp_path / "nested")

    nested = source / "src" / ".git"
    nested.rmdir()
    (source / "link").symlink_to(source / "src" / "main.py")
    with pytest.raises(CorpusError, match="symlink"):
        export_sanitized_snapshot(source, tmp_path / "symlink")


def test_snapshot_omits_nested_caches_and_rejects_env_files(tmp_path: Path) -> None:
    source = _source(tmp_path)
    (source / "src" / "__pycache__").mkdir()
    (source / "src" / "__pycache__" / "main.cpython-313.pyc").write_bytes(b"\0")
    (source / "web" / "node_modules" / "left-pad").mkdir(parents=True)
    (source / "web" / "node_modules" / "left-pad" / "index.js").write_text(
        "module.exports=1\n", encoding="utf-8"
    )
    snapshot = export_sanitized_snapshot(source, tmp_path / "caches")
    workspace = tmp_path / "caches" / "workspace"
    assert snapshot.excluded_root_entries == (".git", ".github")
    assert not (workspace / "src" / "__pycache__").exists()
    assert not (workspace / "web" / "node_modules").exists()
    assert (workspace / "src" / "main.py").is_file()

    (source / ".env").write_text("OPENROUTER_API_KEY=secret\n", encoding="utf-8")
    with pytest.raises(CorpusError, match="credential file"):
        export_sanitized_snapshot(source, tmp_path / "env")


@pytest.mark.parametrize(
    "credential", [".env/production", ".env.d/production", "src/.env.local/key"]
)
def test_snapshot_rejects_credential_directories(
    tmp_path: Path, credential: str
) -> None:
    source = _source(tmp_path)
    target = source / credential
    target.parent.mkdir(parents=True)
    target.write_text("OPENROUTER_API_KEY=secret\n", encoding="utf-8")
    with pytest.raises(CorpusError, match="credential path"):
        export_sanitized_snapshot(source, tmp_path / "snapshot")
    assert not (tmp_path / "snapshot" / "workspace" / credential).exists()
