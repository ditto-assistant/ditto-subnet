"""Regression checks for immutable CI and release dependencies."""

import importlib.util
import re
from pathlib import Path
from types import ModuleType

REPO_ROOT = Path(__file__).parents[2]
WORKFLOWS = REPO_ROOT / ".github/workflows"
CHECK_SCRIPT = REPO_ROOT / ".github/scripts/check_workflow_security.py"
FULL_SHA = re.compile(r"^[0-9a-f]{40}$")
PRIVILEGED_TRIGGER = re.compile(
    r"^\s*(pull_request_target|workflow_run|issue_comment|repository_dispatch)\s*:"
)
# Empty on purpose. The stack preview controller was the one approved user of
# pull_request_target; it is now dispatch-only, so nothing in this repository
# may fire on a privileged trigger.
PR_TARGET_ALLOWLIST: frozenset[str] = frozenset()


def _load_security_checker() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "check_workflow_security", CHECK_SCRIPT
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_remote_actions_are_pinned_to_full_commit_shas() -> None:
    for workflow in WORKFLOWS.glob("*.yml"):
        for line in workflow.read_text().splitlines():
            stripped = line.strip()
            if not stripped.startswith("uses:") and not stripped.startswith("- uses:"):
                continue
            action = stripped.split("uses:", 1)[1].strip().split()[0]
            if action.startswith("./"):
                continue
            _, separator, revision = action.rpartition("@")
            assert separator and FULL_SHA.fullmatch(revision), (
                f"{workflow.name} must pin {action!r} to a full commit SHA"
            )


def test_uv_sync_is_locked_in_workflows() -> None:
    for workflow in WORKFLOWS.glob("*.yml"):
        for line_number, line in enumerate(workflow.read_text().splitlines(), start=1):
            if "uv sync" not in line:
                continue
            assert "--locked" in line or "--frozen" in line, (
                f"{workflow.name}:{line_number} runs uv sync without a lock guard"
            )


def test_untrusted_workflows_do_not_use_privileged_triggers() -> None:
    for workflow in WORKFLOWS.glob("*.yml"):
        for line_number, line in enumerate(workflow.read_text().splitlines(), start=1):
            match = PRIVILEGED_TRIGGER.match(line.split("#", 1)[0])
            if not match:
                continue
            assert workflow.name in PR_TARGET_ALLOWLIST, (
                f"{workflow.name}:{line_number} uses an unapproved privileged trigger"
            )


def test_the_repository_has_no_privileged_trigger_exceptions() -> None:
    # Re-adding a name above would quietly restore an automatic path to the
    # cloud credentials, so make that edit fail here and be argued for.
    assert not PR_TARGET_ALLOWLIST


def test_stack_preview_is_operator_dispatched_only() -> None:
    text = (WORKFLOWS / "preview-stack.yml").read_text()
    assert "workflow_dispatch:" in text
    assert "pull_request_target:" not in text
    assert "github.event.pull_request" not in text
    assert "environment: preview-stack" in text
    assert "ref: ${{ github.event.repository.default_branch }}" in text
    assert "persist-credentials: false" in text
    assert "checkout@" in text
    # A dispatch can be fired from any ref, and the cloud identity is bound to
    # the environment rather than to a branch, so the controller must refuse to
    # run its own modified copy.
    assert "github.ref == 'refs/heads/main'" in text
    # The PR number is validated before it reaches any script, and the head
    # commit is resolved from the API rather than accepted from the operator --
    # otherwise provision.sh's stale-head check compares an input to itself.
    assert '[[ "$INPUT_PR" =~ ^[1-9][0-9]*$ ]]' in text
    assert 'sha="$(jq -r .head.sha <<<"$pr_json")"' in text
    assert "PREVIEW_SHA: ${{ steps.resolve.outputs.sha }}" in text
    assert "${{ inputs.sha }}" not in text


def test_workflows_do_not_depend_on_blacksmith() -> None:
    for workflow in WORKFLOWS.glob("*.yml"):
        contents = workflow.read_text().lower()
        assert "blacksmith" not in contents, (
            f"{workflow.name} still depends on Blacksmith capacity or actions"
        )


def test_security_checker_passes_current_repository() -> None:
    checker = _load_security_checker()
    assert (
        checker.check_workflows(
            (REPO_ROOT / ".github/workflows", REPO_ROOT / ".depot/workflows")
        )
        == []
    )
    assert checker.check_dockerfile_pins(REPO_ROOT) == []


def test_dockerfile_checker_allows_pinned_scratch_stages_and_reviewed_arg_exception(
    tmp_path: Path,
) -> None:
    checker = _load_security_checker()
    digest = "a" * 64
    dockerfile = tmp_path / "Dockerfile"
    dockerfile.write_text(
        f"""
FROM docker.io/library/python:3.12-slim@sha256:{digest} AS builder
RUN echo build
FROM --platform=$BUILDPLATFORM docker.io/library/alpine:3.25@sha256:{digest} \\
    AS helper
FROM builder AS runtime
FROM scratch AS export
""".lstrip()
    )
    assert checker.check_dockerfile(dockerfile) == []

    pylon = tmp_path / "Dockerfile.pylon"
    pylon.write_text(
        f"""
ARG PYLON_BASE_IMAGE=docker.io/backenddevelopersltd/bittensor-pylon@sha256:{digest}
FROM ${{PYLON_BASE_IMAGE}}
""".lstrip()
    )
    assert checker.check_dockerfile(pylon, display_path="Dockerfile.pylon") == []


def test_dockerfile_checker_rejects_overridable_from_arg_even_with_pinned_default(
    tmp_path: Path,
) -> None:
    checker = _load_security_checker()
    digest = "a" * 64
    dockerfile = tmp_path / "Dockerfile"
    dockerfile.write_text(
        f"""
ARG BASE_IMAGE=docker.io/library/python:3.12-slim@sha256:{digest}
FROM ${{BASE_IMAGE}} AS builder
""".lstrip()
    )
    failures = checker.check_dockerfile(
        dockerfile, display_path="services/foo/Dockerfile"
    )
    assert len(failures) == 1
    assert "${BASE_IMAGE}" in failures[0]


def test_dockerfile_checker_skips_heredoc_bodies_containing_from_lines(
    tmp_path: Path,
) -> None:
    checker = _load_security_checker()
    digest = "c" * 64
    dockerfile = tmp_path / "Dockerfile"
    dockerfile.write_text(
        f"""
FROM python:3.12-slim@sha256:{digest}
RUN python3 - <<'PY'
# heredoc with trailing backslash \\
FROM fake:latest
print("hello")
PY
RUN <<-EOF
\tFROM another:unpinned
\techo ok
\tEOF
""".lstrip()
    )
    assert checker.check_dockerfile(dockerfile) == []

    bad = tmp_path / "Dockerfile.bad"
    bad.write_text(dockerfile.read_text() + "FROM python:3.12-slim\n")
    failures = checker.check_dockerfile(bad)
    assert len(failures) == 1
    assert "python:3.12-slim" in failures[0]


def test_dockerfile_checker_does_not_let_quoted_or_punctuated_heredocs_hide_from(
    tmp_path: Path,
) -> None:
    checker = _load_security_checker()
    digest = "d" * 64

    quoted = tmp_path / "Dockerfile.quoted"
    quoted.write_text(
        f"""
FROM python:3.12-slim@sha256:{digest}
RUN echo "a<<b" && echo '<<EOF' && cat <<<HERE
FROM python:3.12-slim
""".lstrip()
    )
    quoted_failures = checker.check_dockerfile(quoted)
    assert len(quoted_failures) == 1
    assert "python:3.12-slim" in quoted_failures[0]

    punctuated = tmp_path / "Dockerfile.punctuated"
    punctuated.write_text(
        f"""
FROM python:3.12-slim@sha256:{digest}
RUN cat <<EOF2!
FROM ignored:latest
EOF2!
FROM nginx:1.29.1-alpine
""".lstrip()
    )
    punct_failures = checker.check_dockerfile(punctuated)
    assert len(punct_failures) == 1
    assert "nginx:1.29.1-alpine" in punct_failures[0]

    unterminated = tmp_path / "Dockerfile.unterminated"
    unterminated.write_text(
        f"""
FROM python:3.12-slim@sha256:{digest}
RUN cat <<NEVER_CLOSED
echo hi
""".lstrip()
    )
    unterm_failures = checker.check_dockerfile(unterminated)
    assert len(unterm_failures) == 1
    assert "unterminated" in unterm_failures[0]


def test_dockerfile_checker_rejects_unpinned_from_and_unpinned_arg(
    tmp_path: Path,
) -> None:
    checker = _load_security_checker()
    dockerfile = tmp_path / "Dockerfile"
    dockerfile.write_text(
        """
ARG UNPINNED=python:3.12-slim
ARG EMPTY_ARG
FROM ${UNPINNED} AS bad1
FROM ${EMPTY_ARG} AS bad2
FROM nginx:1.29.1-alpine
FROM busybox:1.37.0@sha256:deadbeef
FROM selfstage AS selfstage
""".lstrip()
    )
    failures = checker.check_dockerfile(dockerfile)
    assert len(failures) == 5
    assert any("${UNPINNED}" in f for f in failures)
    assert any("${EMPTY_ARG}" in f for f in failures)
    assert any("nginx:1.29.1-alpine" in f for f in failures)
    assert any("busybox:1.37.0@sha256:deadbeef" in f for f in failures)
    assert any("selfstage" in f for f in failures)


def test_dockerfile_checker_does_not_allow_post_from_arg_for_later_from(
    tmp_path: Path,
) -> None:
    checker = _load_security_checker()
    digest = "b" * 64
    dockerfile = tmp_path / "Dockerfile"
    dockerfile.write_text(
        f"""
FROM alpine:3.25@sha256:{digest} AS stage1
ARG STAGE_LOCAL=alpine:3.25@sha256:{digest}
FROM ${{STAGE_LOCAL}} AS stage2
""".lstrip()
    )
    failures = checker.check_dockerfile(dockerfile)
    assert len(failures) == 1
    assert "${STAGE_LOCAL}" in failures[0]


def test_workflow_checker_rejects_mutable_latest_tags_and_allows_non_image_uses(
    tmp_path: Path,
) -> None:
    checker = _load_security_checker()
    good = tmp_path / "good.yml"
    good.write_text(
        """
jobs:
  verify:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1
      - run: |
          # comment mentioning foo:latest is ignored
          gcloud secrets versions access latest --project=ditto-subnet
          gcloud run services update-traffic svc --to-latest
""".lstrip()
    )
    assert checker.check_workflow_file(good) == []

    bad = tmp_path / "bad.yml"
    bad.write_text(
        """
jobs:
  deploy:
    runs-on: ubuntu-24.04
    steps:
      - run: docker push ghcr.io/ditto/app:latest
      - run: gcloud run deploy svc --image=us-central1-docker.pkg.dev/p/r/app:latest
      - run: echo "tags: ${{ env.REPO }}:latest"
      - run: crane tag ghcr.io/ditto/app@sha256:abc latest
      - with:
          flavor: |
            latest=true
""".lstrip()
    )
    failures = checker.check_workflow_file(bad)
    assert len(failures) == 5


def test_iter_tracked_dockerfiles_skips_non_dockerfile_source_files(
    tmp_path: Path,
) -> None:
    checker = _load_security_checker()
    digest = "e" * 64
    (tmp_path / "Dockerfile").write_text(f"FROM alpine:3.25@sha256:{digest}\n")
    (tmp_path / "Dockerfile.judge").write_text(f"FROM alpine:3.25@sha256:{digest}\n")
    (tmp_path / "control.Dockerfile").write_text(f"FROM alpine:3.25@sha256:{digest}\n")
    (tmp_path / "test_dockerfile_security.py").write_text(
        "from __future__ import annotations\nfrom pathlib import Path\n"
    )
    found = [p.name for p in checker.iter_tracked_dockerfiles(tmp_path)]
    assert found == ["Dockerfile", "Dockerfile.judge", "control.Dockerfile"]
    assert checker.check_dockerfile_pins(tmp_path) == []
