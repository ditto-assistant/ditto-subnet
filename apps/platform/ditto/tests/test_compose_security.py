"""Security contract tests for Platform compose pins and embedder revisions."""

from __future__ import annotations

import re
from pathlib import Path

import yaml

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
    match = re.search(r":-([0-9a-f]{40})\}$", rev_expr)
    assert match, (
        f"embedder compose --revision default must be a 40-char SHA: {rev_expr!r}"
    )
    compose_sha = match.group(1)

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
