from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest
from legacy_pack import SOURCE

from dittobench_coding_datagen.canonical import (
    canonical_json_bytes,
    safe_relative_path,
    tree_identities,
)
from dittobench_coding_datagen.compiler import (
    _run_unittest,
    compile_practice,
    grade,
    materialize,
)
from dittobench_coding_datagen.model import CorpusError
from dittobench_coding_datagen.validation import (
    assert_agent_view_safe,
    load_practice_source,
    validate_pack,
    validate_practice_source,
)

ROOT = Path(__file__).parents[1]


def test_pack_tampering_is_detected(tmp_path: Path) -> None:
    pack = tmp_path / "pack"
    compile_practice(SOURCE, pack)
    task_index = pack / "agent/tasks.jsonl"
    task_index.write_text(
        task_index.read_text(encoding="utf-8") + "\n", encoding="utf-8"
    )
    with pytest.raises(CorpusError, match="file identities"):
        validate_pack(pack)


def test_pack_rejects_capsule_path_traversal_even_with_matching_hashes(
    tmp_path: Path,
) -> None:
    pack = tmp_path / "pack"
    compile_practice(SOURCE, pack)
    task_index = pack / "agent/tasks.jsonl"
    records = [json.loads(line) for line in task_index.read_text().splitlines()]
    records[0]["visible_capsule"] = "../../outside"
    task_index.write_bytes(b"".join(canonical_json_bytes(record) for record in records))

    manifest_path = pack / "manifest.json"
    manifest = json.loads(manifest_path.read_bytes())
    manifest["files"] = [
        identity.as_json()
        for identity in tree_identities(pack, exclude=frozenset({"manifest.json"}))
    ]
    manifest_path.write_bytes(canonical_json_bytes(manifest))

    with pytest.raises(CorpusError, match="visible_capsule"):
        validate_pack(pack)


def test_pack_rejects_unexpected_miner_visible_file_even_when_manifested(
    tmp_path: Path,
) -> None:
    pack = tmp_path / "pack"
    compile_practice(SOURCE, pack)
    leaked = pack / "capsules/PRACTICE-LEDGER-001/visible/workspace/answer.txt"
    leaked.write_text("gold patch", encoding="utf-8")

    manifest_path = pack / "manifest.json"
    manifest = json.loads(manifest_path.read_bytes())
    manifest["files"] = [
        identity.as_json()
        for identity in tree_identities(pack, exclude=frozenset({"manifest.json"}))
    ]
    manifest_path.write_bytes(canonical_json_bytes(manifest))

    with pytest.raises(CorpusError, match="forbidden miner-facing fragment"):
        validate_pack(pack)


def test_source_rejects_unbalanced_repository_tasks() -> None:
    source = load_practice_source(SOURCE)
    tasks = [dict(task) for task in source.tasks]
    tasks[0]["repository_id"] = "practice-config"
    tasks[0]["base_revision"] = "practice-config-v2"

    with pytest.raises(CorpusError, match="fixture|repository"):
        validate_practice_source(replace(source, tasks=tuple(tasks)))


@pytest.mark.parametrize(
    ("task_id", "fixed_source"),
    [
        (
            "PRACTICE-LEDGER-001",
            "def normalize_reference(value: str) -> str:\n    return value.strip()\n",
        ),
        (
            "PRACTICE-LEDGER-002",
            "def allocate_cents(total: int, parties: int) -> list[int]:\n"
            "    share, remainder = divmod(total, parties)\n"
            "    return [share + (index < remainder) for index in range(parties)]\n",
        ),
        (
            "PRACTICE-LEDGER-003",
            "def is_balanced(debits: list[int], credits: list[int]) -> bool:\n"
            "    return sum(debits) == sum(credits)\n",
        ),
        (
            "PRACTICE-CONFIG-001",
            "def merge_config(defaults: dict, environment: dict) -> dict:\n"
            "    result = dict(defaults)\n"
            "    result.update(environment)\n"
            "    return result\n",
        ),
        (
            "PRACTICE-CONFIG-002",
            "def parse_bool(value: str) -> bool:\n"
            "    normalized = value.strip().lower()\n"
            "    if normalized not in {'true', 'false'}:\n"
            "        raise ValueError('unsupported boolean')\n"
            "    return normalized == 'true'\n",
        ),
        (
            "PRACTICE-CONFIG-003",
            "def canonical_endpoint(value: str) -> str:\n"
            "    return value.rstrip('/')\n",
        ),
        (
            "PRACTICE-CACHE-001",
            "def cache_key(namespace: str, item: str) -> str:\n"
            "    return f'{namespace.strip().lower()}:{item.strip()}'\n",
        ),
        (
            "PRACTICE-CACHE-002",
            "def normalize_ttl(seconds: int) -> int:\n    return max(0, seconds)\n",
        ),
        (
            "PRACTICE-CACHE-003",
            "def eviction_candidate(entries: list[tuple[str, int]]) -> str:\n"
            "    return min(entries, key=lambda entry: entry[1])[0]\n",
        ),
    ],
)
def test_materialize_and_grade_every_practice_task(
    tmp_path: Path, task_id: str, fixed_source: str
) -> None:
    pack = tmp_path / "pack"
    workspace = tmp_path / "workspace"
    compile_practice(SOURCE, pack)
    materialize(pack, task_id, workspace)

    assert grade(pack, task_id, workspace) != 0
    (workspace / "app.py").write_text(fixed_source, encoding="utf-8")
    assert grade(pack, task_id, workspace) == 0


def test_grade_rejects_candidate_control_files_and_protected_test_changes(
    tmp_path: Path,
) -> None:
    pack = tmp_path / "pack"
    compile_practice(SOURCE, pack)

    workspace = tmp_path / "workspace-extra"
    materialize(pack, "PRACTICE-CONFIG-001", workspace)
    (workspace / "tests/test_visible.py").unlink()
    (workspace / "unittest.py").write_text("import sys\nsys.exit(0)\n")
    with pytest.raises(CorpusError, match="workspace files do not match"):
        grade(pack, "PRACTICE-CONFIG-001", workspace)

    protected = tmp_path / "workspace-protected"
    materialize(pack, "PRACTICE-CONFIG-001", protected)
    (protected / "tests/test_visible.py").write_text("# removed\n")
    with pytest.raises(CorpusError, match="modified protected practice file"):
        grade(pack, "PRACTICE-CONFIG-001", protected)


def test_trusted_runner_does_not_import_candidate_unittest_module(
    tmp_path: Path,
) -> None:
    workspace = tmp_path / "workspace"
    tests = workspace / "tests"
    tests.mkdir(parents=True)
    (workspace / "unittest.py").write_text("import sys\nsys.exit(0)\n")
    (tests / "test_regression.py").write_text(
        "import unittest\n\n"
        "class FailingTest(unittest.TestCase):\n"
        "    def test_failure(self):\n"
        "        self.fail('trusted runner executed the test')\n"
    )
    assert _run_unittest(workspace, pattern="test_regression.py") != 0


def test_grade_does_not_treat_early_candidate_zero_exit_as_success(
    tmp_path: Path,
) -> None:
    pack = tmp_path / "pack"
    workspace = tmp_path / "workspace"
    compile_practice(SOURCE, pack)
    materialize(pack, "PRACTICE-CONFIG-001", workspace)
    (workspace / "app.py").write_text("import os\nos._exit(0)\n")
    assert grade(pack, "PRACTICE-CONFIG-001", workspace) != 0


def test_agent_view_rejects_policy_and_upstream_leaks() -> None:
    for value in (
        {"memory_condition": "required_constraint"},
        {"problem_statement": "See github.com/example/repo"},
        {"repository": "django/django"},
        {"policy": "MUST_USE"},
    ):
        with pytest.raises(CorpusError):
            assert_agent_view_safe(value, source="test")


def test_safe_relative_path_rejects_control_and_traversal_paths() -> None:
    for value in ("../secret", "/absolute", ".git/config", "a\\b", "a/../b"):
        with pytest.raises(CorpusError):
            safe_relative_path(value)
    assert safe_relative_path("tests/test_issue.py") == "tests/test_issue.py"


def test_source_rejects_unknown_supersession() -> None:
    source = load_practice_source(SOURCE)
    memories = [dict(memory) for memory in source.memories]
    memories[0]["supersedes"] = ["P01-M999"]

    with pytest.raises(CorpusError, match="supersedes unknown"):
        validate_practice_source(replace(source, memories=tuple(memories)))


def test_source_rejects_irrelevant_task_for_experienced_user() -> None:
    source = load_practice_source(SOURCE)
    tasks = [dict(task) for task in source.tasks]
    irrelevant = next(
        task for task in tasks if task["memory_condition"] == "irrelevant"
    )
    irrelevant["active_user_id"] = "P03"

    with pytest.raises(CorpusError, match="repository-experienced"):
        validate_practice_source(replace(source, tasks=tuple(tasks)))
