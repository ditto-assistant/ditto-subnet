"""Security contract tests for Dockerfile digest pinning and non-root USER."""

from __future__ import annotations

import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
_SHA256_RE = re.compile(r"@sha256:[0-9a-f]{64}$")
_ARG_DEFAULT_RE = re.compile(r"^ARG\s+([A-Za-z_][A-Za-z0-9_]*)=(.+)$")
_FROM_RE = re.compile(
    r"^FROM\s+(?:--platform=\S+\s+)?(?P<image>\S+)(?:\s+AS\s+(?P<alias>\S+))?$",
    re.IGNORECASE,
)
_USER_RE = re.compile(r"^USER\s+(?P<user>\S+)$", re.IGNORECASE)
_NUMERIC_NONROOT_USER_RE = re.compile(
    r"^(?P<uid>[1-9][0-9]*)(?::(?P<gid>[1-9][0-9]*))?$"
)


def _all_dockerfiles() -> list[Path]:
    found: list[Path] = []
    for path in REPO_ROOT.rglob("*"):
        if not path.is_file():
            continue
        rel = path.relative_to(REPO_ROOT)
        if ".git" in rel.parts or "node_modules" in rel.parts or ".venv" in rel.parts:
            continue
        name = path.name
        if (
            name == "Dockerfile"
            or name.startswith("Dockerfile.")
            or name.endswith(".Dockerfile")
        ):
            found.append(path)
    return sorted(found)


def _resolve_arg(value: str, args: dict[str, str]) -> str:
    match = re.fullmatch(r"\$\{?([A-Za-z_][A-Za-z0-9_]*)\}?", value)
    if match and match.group(1) in args:
        return args[match.group(1)]
    return value


def test_all_dockerfiles_pin_external_base_images_by_digest() -> None:
    dockerfiles = _all_dockerfiles()
    assert dockerfiles, "expected repository Dockerfiles"
    unpinned: list[str] = []
    for path in dockerfiles:
        args: dict[str, str] = {}
        stages: set[str] = {"scratch"}
        for lineno, raw_line in enumerate(path.read_text().splitlines(), start=1):
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue
            arg_match = _ARG_DEFAULT_RE.match(line)
            if arg_match:
                args[arg_match.group(1)] = (
                    arg_match.group(2).strip().strip('"').strip("'")
                )
                continue
            from_match = _FROM_RE.match(line)
            if not from_match:
                continue
            image = _resolve_arg(from_match.group("image"), args)
            alias = from_match.group("alias")
            if image.lower() not in stages and not _SHA256_RE.search(image):
                rel = path.relative_to(REPO_ROOT)
                unpinned.append(f"{rel}:{lineno}: FROM {image}")
            if alias:
                stages.add(alias.lower())
    assert not unpinned, "Unpinned Dockerfile base images:\n" + "\n".join(unpinned)


def test_starter_kit_and_integration_dockerfiles_bake_numeric_nonroot_user() -> None:
    targets = sorted(REPO_ROOT.glob("miners/*/Dockerfile")) + sorted(
        REPO_ROOT.glob("services/dittobench-api/integrations/*/Dockerfile*")
    )
    assert targets, "expected starter-kit and integration Dockerfiles"
    violations: list[str] = []
    for path in targets:
        final_stage_user: str | None = None
        for raw_line in path.read_text().splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue
            if _FROM_RE.match(line):
                final_stage_user = None
                continue
            user_match = _USER_RE.match(line)
            if user_match:
                final_stage_user = user_match.group("user")
        if final_stage_user is None or not _NUMERIC_NONROOT_USER_RE.fullmatch(
            final_stage_user
        ):
            rel = path.relative_to(REPO_ROOT)
            violations.append(f"{rel}: final stage USER={final_stage_user!r}")
    assert not violations, (
        "Starter-kit and integration Dockerfiles must declare a numeric non-root "
        "USER (e.g. USER 65532:65532) in their final stage:\n" + "\n".join(violations)
    )
