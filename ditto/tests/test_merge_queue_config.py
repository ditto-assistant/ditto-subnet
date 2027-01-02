"""Validate .ditto/merge-queue.toml against Ditto's parser schema and CI workflows."""

from __future__ import annotations

import importlib.util
import re
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).parents[2]
MERGE_QUEUE_PATH = ROOT / ".ditto" / "merge-queue.toml"
DITTO_CONFIG_PATH = ROOT / ".ditto" / "config.toml"
RELEASE_WORKFLOW_PATH = ROOT / ".github" / "workflows" / "release.yml"
CI_WORKFLOW_PATH = ROOT / ".github" / "workflows" / "ci.yml"
ROOT_VERIFY_PATH = ROOT / ".github" / "workflows" / "root-verify.yml"
CONVENTIONAL_PR_PATH = ROOT / ".github" / "workflows" / "conventional-pr.yml"
PLATFORM_MIGRATION_ORDER_PATH = (
    ROOT / ".github" / "workflows" / "platform-migration-order.yml"
)
COMPONENTS_PATH = ROOT / "release" / "components.toml"

# Mirror of ditto-assistant/backend pkg/services/mergequeue/config.go.
MAX_CONFIG_BYTES = 64 * 1024
MAX_STEPS = 10
ALLOWED_METHODS = frozenset({"squash", "merge", "rebase"})
ALLOWED_SEQUENCE_FORMATS = frozenset({"timestamp", "integer", "alembic"})
ALLOWED_ON_FAILURE = frozenset({"hold", "notify"})
ALLOWED_MERGE_QUEUE_KEYS = frozenset(
    {
        "enabled",
        "method",
        "labels",
        "required_checks",
        "sequence",
        "before",
        "after",
        "batch",
        "expire_hours",
    }
)
ALLOWED_SEQUENCE_KEYS = frozenset(
    {"dir", "format", "extension", "checks", "exceptions"}
)
ALLOWED_STEP_KEYS = frozenset(
    {"name", "check", "workflow", "on_failure", "paths", "timeout_minutes"}
)
ALLOWED_BATCH_KEYS = frozenset({"paths", "window_minutes"})

SPEC = importlib.util.spec_from_file_location(
    "release_plan_for_merge_queue", ROOT / "scripts" / "release-plan.py"
)
assert SPEC is not None and SPEC.loader is not None
release_plan = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = release_plan
SPEC.loader.exec_module(release_plan)


def _compile_merge_queue_pattern(pattern: str) -> re.Pattern[str]:
    """Mirror pkg/services/mergequeue/config.go matchPath."""
    parts = ["^"]
    index = 0
    while index < len(pattern):
        if pattern[index:].startswith("**/"):
            parts.append("(?:.*/)?")
            index += 3
        elif pattern[index:].startswith("**"):
            parts.append(".*")
            index += 2
        elif pattern[index] == "*":
            parts.append("[^/]*")
            index += 1
        elif pattern[index] == "?":
            parts.append("[^/]")
            index += 1
        else:
            parts.append(re.escape(pattern[index]))
            index += 1
    parts.append("$")
    return re.compile("".join(parts))


def _touches(patterns: list[str], file_path: str) -> bool:
    """Mirror pkg/services/mergequeue/config.go touches for one file."""
    if not patterns:
        return True
    included = False
    for pattern in patterns:
        if pattern.startswith("!"):
            if _compile_merge_queue_pattern(pattern[1:]).match(file_path):
                included = False
        elif _compile_merge_queue_pattern(pattern).match(file_path):
            included = True
    return included


def _load_merge_queue() -> dict:
    raw = MERGE_QUEUE_PATH.read_bytes()
    assert len(raw) <= MAX_CONFIG_BYTES
    parsed = tomllib.loads(raw.decode("utf-8"))
    assert set(parsed.keys()) == {"merge_queue"}
    return parsed["merge_queue"]


def test_merge_queue_schema_matches_deployed_backend_parser() -> None:
    ditto_config = tomllib.loads(DITTO_CONFIG_PATH.read_text(encoding="utf-8"))
    assert "merge_queue" not in ditto_config

    cfg = _load_merge_queue()
    assert set(cfg.keys()) <= ALLOWED_MERGE_QUEUE_KEYS
    assert cfg.get("enabled") is True
    assert cfg.get("method", "squash") in ALLOWED_METHODS
    assert cfg.get("method", "squash") == "squash"

    if "expire_hours" in cfg:
        assert isinstance(cfg["expire_hours"], int)
        assert 1 <= cfg["expire_hours"] <= 24 * 14

    if "labels" in cfg:
        assert isinstance(cfg["labels"], list)
        assert all(isinstance(label, str) and label for label in cfg["labels"])

    if "required_checks" in cfg:
        assert isinstance(cfg["required_checks"], list)
        assert all(isinstance(c, str) and c for c in cfg["required_checks"])

    batch = cfg.get("batch", {})
    assert isinstance(batch, dict)
    assert set(batch.keys()) <= ALLOWED_BATCH_KEYS
    window_minutes = batch.get("window_minutes", 0)
    assert isinstance(window_minutes, int)
    assert 0 <= window_minutes <= 24 * 60
    if "paths" in batch:
        assert isinstance(batch["paths"], list)
        assert all(isinstance(p, str) and p for p in batch["paths"])

    sequences = cfg.get("sequence", [])
    assert isinstance(sequences, list)
    seen_dirs: set[str] = set()
    for seq in sequences:
        assert isinstance(seq, dict)
        assert set(seq.keys()) <= ALLOWED_SEQUENCE_KEYS
        cleaned = seq.get("dir", "").strip().strip("/")
        assert cleaned and cleaned != "." and not cleaned.startswith("..")
        assert cleaned not in seen_dirs
        seen_dirs.add(cleaned)
        assert seq.get("format", "timestamp") in ALLOWED_SEQUENCE_FORMATS
        if "extension" in seq:
            assert isinstance(seq["extension"], str)
            assert seq["extension"].startswith(".") and len(seq["extension"]) > 1
        if "checks" in seq:
            assert isinstance(seq["checks"], list)
            assert all(isinstance(c, str) and c for c in seq["checks"])
        if "exceptions" in seq:
            assert isinstance(seq["exceptions"], list)
            assert all(isinstance(e, str) and e for e in seq["exceptions"])

    for phase in ("before", "after"):
        steps = cfg.get(phase, [])
        assert isinstance(steps, list)
        assert len(steps) <= MAX_STEPS
        seen_names: set[str] = set()
        for step in steps:
            assert isinstance(step, dict)
            assert set(step.keys()) <= ALLOWED_STEP_KEYS
            check = step.get("check", "")
            workflow = step.get("workflow", "")
            assert bool(check) != bool(workflow)
            if phase == "before":
                assert not check
            name = step.get("name") or check or workflow
            assert name not in seen_names
            assert not name.startswith("sequence:")
            seen_names.add(name)
            assert step.get("on_failure", "hold") in ALLOWED_ON_FAILURE
            timeout = step.get("timeout_minutes", 45)
            assert isinstance(timeout, int)
            assert 1 <= timeout <= 24 * 60
            if "paths" in step:
                assert isinstance(step["paths"], list)
                assert all(isinstance(p, str) and p for p in step["paths"])


def test_required_checks_run_unconditionally_on_every_pr() -> None:
    cfg = _load_merge_queue()
    required = cfg["required_checks"]

    conventional = yaml.load(
        CONVENTIONAL_PR_PATH.read_text(encoding="utf-8"), Loader=yaml.BaseLoader
    )
    ci = yaml.load(CI_WORKFLOW_PATH.read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
    root_verify = yaml.load(
        ROOT_VERIFY_PATH.read_text(encoding="utf-8"), Loader=yaml.BaseLoader
    )

    # Confirm none of the owning workflows use a paths filter on pull_request.
    for workflow in (conventional, ci):
        pr_trigger = workflow["on"]["pull_request"]
        if isinstance(pr_trigger, dict):
            assert "paths" not in pr_trigger
            assert "paths-ignore" not in pr_trigger

    assert "title" in conventional["jobs"]
    assert "release-plan" in ci["jobs"]
    assert "validator-stack-runtime-e2e" in ci["jobs"]
    assert ci["jobs"]["lint-and-test"]["uses"] == "./.github/workflows/root-verify.yml"
    assert ci["jobs"]["lint-and-test"]["with"]["mode"] == "full"

    shards = root_verify["jobs"]["tests"]["strategy"]["matrix"]["shard"]
    expected_required = [
        "title",
        "release-plan",
        "validator-stack-runtime-e2e",
        "lint-and-test / static",
        *(f"lint-and-test / tests ({shard})" for shard in shards),
    ]
    assert required == expected_required


def test_alembic_sequence_matches_platform_migration_workflow() -> None:
    cfg = _load_merge_queue()
    sequences = cfg.get("sequence", [])
    assert sequences == [
        {
            "dir": "apps/platform/alembic/versions",
            "format": "alembic",
            "extension": ".py",
            "checks": ["Platform migration order", "migration-order/merge-result"],
        }
    ]

    seq = sequences[0]
    migrations_dir = ROOT / seq["dir"]
    assert migrations_dir.is_dir()
    assert any(migrations_dir.glob(f"*{seq['extension']}"))

    workflow_text = PLATFORM_MIGRATION_ORDER_PATH.read_text(encoding="utf-8")
    workflow = yaml.load(workflow_text, Loader=yaml.BaseLoader)
    job_name = workflow["jobs"]["migration-order"]["name"]
    assert job_name == seq["checks"][0]
    assert f'context="{seq["checks"][1]}"' in workflow_text


def test_after_checks_and_release_paths_match_release_workflow_and_graph() -> None:
    cfg = _load_merge_queue()
    release_workflow = yaml.safe_load(RELEASE_WORKFLOW_PATH.read_text(encoding="utf-8"))
    release_jobs = release_workflow["jobs"]

    after_by_check = {step["check"]: step for step in cfg["after"]}
    assert set(after_by_check.keys()) == {"verify-source", "release"}
    for check_name in after_by_check:
        assert check_name in release_jobs

    assert "paths" not in after_by_check["verify-source"]
    release_paths = after_by_check["release"]["paths"]
    assert release_paths == cfg["batch"]["paths"]

    release_if = release_jobs["release"]["if"]
    released_roots = sorted(
        set(re.findall(r"needs\.plan\.outputs\.(\w+)\s*==\s*'true'", release_if))
    )
    assert released_roots

    components = release_plan.load_components(COMPONENTS_PATH)
    ignored_paths = release_plan.load_ignored_paths(COMPONENTS_PATH)

    compiled = [
        (
            p.startswith("!"),
            _compile_merge_queue_pattern(p[1:] if p.startswith("!") else p),
        )
        for p in release_paths
    ]

    def fast_touches(file_path: str) -> bool:
        included = False
        for negated, regex in compiled:
            if regex.match(file_path):
                included = not negated
        return included

    tracked = subprocess.run(
        ["git", "ls-files", "-z"],
        cwd=ROOT,
        check=True,
        capture_output=True,
    ).stdout
    tracked_files = [
        path.decode("utf-8", errors="strict") for path in tracked.split(b"\0") if path
    ]
    assert tracked_files

    mismatches: list[tuple[str, bool, bool]] = []
    for tracked_file in tracked_files:
        selected = release_plan.select_components(
            components, [tracked_file], ignored_paths
        )
        release_triggers = any(selected[name] for name in released_roots)
        queue_triggers = fast_touches(tracked_file)
        if release_triggers != queue_triggers:
            mismatches.append((tracked_file, release_triggers, queue_triggers))

    assert not mismatches, (
        "Update .ditto/merge-queue.toml paths to match release/components.toml "
        f"and .github/workflows/release.yml (mismatches: {mismatches[:10]})"
    )


@pytest.mark.parametrize(
    ("sample_path", "expected"),
    [
        ("apps/platform/alembic/versions/2027_01_02_example.py", True),
        ("apps/platform/ditto/api_server/factory.py", True),
        ("apps/platform/dashboard/src/pages/Leaderboard.tsx", True),
        ("apps/backroom/src/routes/index.tsx", True),
        ("ditto/validator/worker.py", True),
        ("services/dittobench-api/internal/server/server.go", True),
        ("services/model-relay/main.go", True),
        ("workers/screener/ditto_screener/worker.py", True),
        (".ditto/merge-queue.toml", False),
        ("AGENTS.md", False),
        ("docs/MONOREPO-RELEASES.md", False),
        ("ditto/tests/test_merge_queue_config.py", False),
        ("apps/platform/.agents/skills/example/SKILL.md", False),
        ("workers/cathedral-eval/worker.py", False),
        ("miners/dittobench-coding-starter-kit/src/agent.rs", False),
        ("infra/terraform/stacks/gcp-platform/main.tf", False),
    ],
)
def test_merge_queue_release_paths_classify_representative_files(
    sample_path: str, expected: bool
) -> None:
    cfg = _load_merge_queue()
    release_step = next(step for step in cfg["after"] if step["check"] == "release")
    assert _touches(release_step["paths"], sample_path) is expected
    assert _touches(cfg["batch"]["paths"], sample_path) is expected
