"""Security contract tests for Platform compose pins and embedder revisions."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest
import yaml

from ditto.api_server.embedding.config import DEFAULT_EMBEDDER_REVISION
from ditto.tests import minioharness

PLATFORM_ROOT = Path(__file__).resolve().parents[2]
_SHA256_IMAGE_RE = re.compile(r"@sha256:[0-9a-f]{64}$")
_HF_COMMIT_SHA_RE = re.compile(r"^[0-9a-f]{40}$")


def test_platform_compose_has_no_floating_upstream_images() -> None:
    compose = yaml.safe_load((PLATFORM_ROOT / "docker-compose.yml").read_text())
    services = compose["services"]
    for name, service in services.items():
        if "build" in service:
            continue
        image = service.get("image", "")
        assert _SHA256_IMAGE_RE.search(image), (
            f"service {name!r} uses floating image {image!r}; pin by @sha256:<digest>"
        )


def test_platform_compose_requires_pylon_open_access_token() -> None:
    compose = yaml.safe_load((PLATFORM_ROOT / "docker-compose.yml").read_text())
    pylon_env = compose["services"]["pylon"]["environment"]
    token_expr = pylon_env["PYLON_OPEN_ACCESS_TOKEN"]
    assert "dev-open-access" not in token_expr
    assert ":?" in token_expr


def test_embedder_revision_is_pinned_to_commit_sha() -> None:
    compose = yaml.safe_load((PLATFORM_ROOT / "docker-compose.yml").read_text())
    command = compose["services"]["embedder"]["command"]
    assert "--revision" in command
    rev_expr = command[command.index("--revision") + 1]
    assert rev_expr.startswith("${CODE_EMBEDDER_REVISION:-")
    match = re.search(r":-([0-9a-f]{40})\}$", rev_expr)
    assert match, (
        f"embedder compose --revision default must be a 40-char SHA: {rev_expr!r}"
    )
    compose_sha = match.group(1)
    assert compose_sha == DEFAULT_EMBEDDER_REVISION

    dockerfile = (PLATFORM_ROOT / "docker/embedder/Dockerfile").read_text()
    df_match = re.search(
        r"^ARG MODEL_REVISION=([0-9a-f]{40})$", dockerfile, re.MULTILINE
    )
    assert df_match, (
        "docker/embedder/Dockerfile must pin ARG MODEL_REVISION to a 40-char SHA"
    )
    assert df_match.group(1) == compose_sha

    cloudbuild = yaml.safe_load(
        (PLATFORM_ROOT / "docker/embedder/cloudbuild.yaml").read_text()
    )
    cb_rev = cloudbuild["substitutions"]["_MODEL_REVISION"]
    assert _HF_COMMIT_SHA_RE.fullmatch(cb_rev), (
        "docker/embedder/cloudbuild.yaml _MODEL_REVISION must be a 40-char SHA, "
        f"got {cb_rev!r}"
    )
    assert cb_rev == compose_sha


def test_minioharness_replaces_existing_container_with_mismatched_image(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[str, ...]] = []

    def fake_docker(*args: str) -> subprocess.CompletedProcess[str]:
        calls.append(args)
        if args[:3] == ("inspect", "--format", "{{.State.Status}}"):
            return subprocess.CompletedProcess(args, 0, stdout="running\n", stderr="")
        if args[:3] == ("inspect", "--format", "{{.Config.Image}}"):
            return subprocess.CompletedProcess(
                args, 0, stdout="minio/minio:latest\n", stderr=""
            )
        return subprocess.CompletedProcess(args, 0, stdout="", stderr="")

    monkeypatch.setattr(minioharness, "_docker", fake_docker)
    minioharness._start_container()

    assert ("rm", "-f", minioharness.CONTAINER_NAME) in calls
    run_calls = [c for c in calls if c and c[0] == "run"]
    assert len(run_calls) == 1
    assert minioharness.CONTAINER_IMAGE in run_calls[0]
