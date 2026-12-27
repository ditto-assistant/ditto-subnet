#!/usr/bin/env python3
"""Fail CI when workflow or Dockerfile changes weaken the repository trust boundary."""

import re
import subprocess
import sys
from collections.abc import Iterable
from pathlib import Path

ROOTS = (Path(".github/workflows"), Path(".depot/workflows"))
TRIGGERS = {
    "pull_request_target",
    "workflow_run",
    "issue_comment",
    "repository_dispatch",
}
TRIGGER_RE = re.compile(r"^\s*(" + "|".join(sorted(TRIGGERS)) + r")\s*:")
USES_RE = re.compile(r"\buses:\s*([^\s#]+)")
SHA_RE = re.compile(r"^[0-9a-f]{40}$")
DIGEST_PIN_RE = re.compile(r"@sha256:[0-9a-f]{64}$")
MUTABLE_LATEST_TAG_RE = re.compile(
    r"(?:[^\s\"'`=:,;()]+):latest(?=$|[\s\"'`,;)])",
    re.IGNORECASE,
)
MUTABLE_LATEST_FLAVOR_RE = re.compile(
    r"\blatest\s*=\s*true\b|\bvalue\s*=\s*latest\b|\bcrane\s+tag\s+\S+\s+latest(?=$|[\s\"'`;)])",
    re.IGNORECASE,
)
DOCKERFILE_ARG_RE = re.compile(
    r"^ARG\s+([A-Za-z_][A-Za-z0-9_]*)(?:=(.*))?$",
    re.IGNORECASE,
)
DOCKERFILE_FROM_RE = re.compile(r"^FROM\s+(.*)$", re.IGNORECASE)
DOCKERFILE_VAR_RE = re.compile(
    r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}|\$([A-Za-z_][A-Za-z0-9_]*)"
)
_SHELL_TOKEN_BREAKS = frozenset(" \t\r\n;|&()<>")
# No workflow in this repository may use a privileged trigger. The stack preview
# controller used to be the one exception; it is now dispatch-only, so the
# allowlist is empty and re-adding a name to it is a reviewable security change.
PR_TARGET_ALLOWLIST: frozenset[str] = frozenset()
# Every tracked Dockerfile must digest-pin external FROM images. Keeping this
# allowlist empty ensures any future fixture exception is reviewed explicitly.
DOCKERFILE_PIN_ALLOWLIST: frozenset[str] = frozenset()
# External FROM lines must normally be literal @sha256 digests so a caller
# cannot swap the base via --build-arg. Only explicitly reviewed exceptions
# (whose default must still be @sha256-pinned) are listed here.
ALLOWED_FROM_ARG_DOCKERFILES: dict[str, frozenset[str]] = {
    "Dockerfile.pylon": frozenset({"PYLON_BASE_IMAGE"}),
}
# The one workflow that holds cloud credentials. Keyed separately from the
# allowlist above: keying the marker checks below off an allowlist that is now
# empty would silently disable them while CI stayed green.
TRUSTED_CONTROLLER = "preview-stack.yml"


def _heredoc_delimiters(instruction: str) -> list[tuple[str, bool]]:
    """Return (delimiter, strip_tabs) pairs opened by a RUN/COPY heredoc."""
    parts = instruction.split(None, 1)
    if len(parts) < 2 or parts[0].upper() not in {"RUN", "COPY"}:
        return []
    rest = parts[1].lstrip()
    # Exec-form JSON arrays cannot open Dockerfile heredocs.
    if rest.startswith("["):
        return []

    delimiters: list[tuple[str, bool]] = []
    n = len(rest)
    i = 0
    in_single = False
    in_double = False
    while i < n:
        ch = rest[i]
        if in_single:
            if ch == "'":
                in_single = False
            i += 1
            continue
        if in_double:
            if ch == "\\" and i + 1 < n:
                i += 2
                continue
            if ch == '"':
                in_double = False
            i += 1
            continue
        if ch == "\\" and i + 1 < n:
            i += 2
            continue
        if ch == "'":
            in_single = True
            i += 1
            continue
        if ch == '"':
            in_double = True
            i += 1
            continue
        if ch == "<" and i + 1 < n and rest[i + 1] == "<":
            # Ignore bash here-strings (<<<).
            if i + 2 < n and rest[i + 2] == "<":
                i += 3
                continue
            i += 2
            strip_tabs = False
            if i < n and rest[i] == "-":
                strip_tabs = True
                i += 1
            while i < n and rest[i] in " \t":
                i += 1
            token_chars: list[str] = []
            while i < n and rest[i] not in _SHELL_TOKEN_BREAKS:
                c = rest[i]
                if c in {"'", '"'}:
                    quote = c
                    i += 1
                    while i < n and rest[i] != quote:
                        if quote == '"' and rest[i] == "\\" and i + 1 < n:
                            i += 1
                        token_chars.append(rest[i])
                        i += 1
                    if i < n and rest[i] == quote:
                        i += 1
                elif c == "\\" and i + 1 < n:
                    token_chars.append(rest[i + 1])
                    i += 2
                else:
                    token_chars.append(c)
                    i += 1
            delimiter = "".join(token_chars)
            if delimiter:
                delimiters.append((delimiter, strip_tabs))
            continue
        i += 1
    return delimiters


def _logical_dockerfile_lines(
    contents: str,
) -> tuple[list[tuple[int, str]], list[tuple[int, str]]]:
    """Collapse Dockerfile backslash continuations while skipping heredoc bodies.

    Returns ``(logical_lines, unterminated_heredocs)`` where any unclosed
    heredoc is reported as ``(start_line, delimiter)`` so callers fail closed.
    """
    logical: list[tuple[int, str]] = []
    start_line: int | None = None
    buffer = ""
    pending_heredocs: list[tuple[int, str, bool]] = []
    for number, raw in enumerate(contents.splitlines(), 1):
        if pending_heredocs:
            _, delimiter, strip_tabs = pending_heredocs[0]
            candidate = raw.lstrip("\t") if strip_tabs else raw
            if candidate == delimiter:
                pending_heredocs.pop(0)
            continue
        stripped = raw.strip()
        if start_line is None:
            if not stripped or stripped.startswith("#"):
                continue
            start_line = number
            buffer = stripped
        else:
            if stripped.startswith("#"):
                continue
            buffer = f"{buffer} {stripped}".strip()
        if buffer.endswith("\\"):
            buffer = buffer[:-1].rstrip()
            continue
        logical.append((start_line, buffer))
        for delimiter, strip_tabs in _heredoc_delimiters(buffer):
            pending_heredocs.append((start_line, delimiter, strip_tabs))
        start_line = None
        buffer = ""
    if start_line is not None and buffer:
        logical.append((start_line, buffer))
    unterminated = [(line_no, delim) for line_no, delim, _ in pending_heredocs]
    return logical, unterminated


def _resolve_dockerfile_args(image: str, global_args: dict[str, str]) -> str:
    def _replace(match: re.Match[str]) -> str:
        name = match.group(1) or match.group(2)
        if name in global_args:
            return global_args[name]
        return match.group(0)

    return DOCKERFILE_VAR_RE.sub(_replace, image)


def check_dockerfile(path: Path, display_path: str | None = None) -> list[str]:
    """Verify every external FROM instruction in a Dockerfile is @sha256-pinned."""
    label = display_path if display_path is not None else str(path)
    failures: list[str] = []
    global_args: dict[str, str] = {}
    stages: set[str] = set()
    seen_from = False

    logical_lines, unterminated = _logical_dockerfile_lines(path.read_text())
    for line_no, delimiter in unterminated:
        failures.append(
            f"{label}:{line_no}: unterminated Dockerfile heredoc {delimiter!r}"
        )

    for number, line in logical_lines:
        if not seen_from:
            arg_match = DOCKERFILE_ARG_RE.match(line)
            if arg_match:
                name = arg_match.group(1)
                default = arg_match.group(2)
                if default is not None:
                    value = default.strip()
                    if (
                        len(value) >= 2
                        and value[0] == value[-1]
                        and value[0] in {"'", '"'}
                    ):
                        value = value[1:-1]
                    global_args[name] = value
                continue

        from_match = DOCKERFILE_FROM_RE.match(line)
        if not from_match:
            continue
        seen_from = True
        tokens = from_match.group(1).split()
        idx = 0
        while idx < len(tokens) and tokens[idx].startswith("--"):
            idx += 1
        if idx >= len(tokens):
            failures.append(f"{label}:{number}: malformed FROM instruction: {line!r}")
            continue

        raw_image = tokens[idx]
        stage_alias: str | None = None
        if idx + 2 < len(tokens) and tokens[idx + 1].lower() == "as":
            stage_alias = tokens[idx + 2].lower()

        if raw_image.lower() != "scratch" and raw_image.lower() not in stages:
            var_matches = list(DOCKERFILE_VAR_RE.finditer(raw_image))
            if var_matches:
                allowed_vars = ALLOWED_FROM_ARG_DOCKERFILES.get(label, frozenset())
                referenced_vars = {
                    m.group(1) or m.group(2)
                    for m in var_matches
                    if (m.group(1) or m.group(2))
                }
                if not referenced_vars.issubset(allowed_vars):
                    failures.append(
                        f"{label}:{number}: Dockerfile FROM image must not rely on "
                        f"an overridable ARG (pin a literal @sha256:<64-hex> image): "
                        f"{raw_image}"
                    )
                else:
                    resolved = _resolve_dockerfile_args(raw_image, global_args)
                    if "$" in resolved or not DIGEST_PIN_RE.search(resolved):
                        failures.append(
                            f"{label}:{number}: Dockerfile FROM ARG default must be "
                            f"pinned with @sha256:<64-hex>: {raw_image}"
                        )
            elif not DIGEST_PIN_RE.search(raw_image):
                failures.append(
                    f"{label}:{number}: Dockerfile FROM image must be pinned with "
                    f"@sha256:<64-hex>: {raw_image}"
                )

        if stage_alias is not None:
            stages.add(stage_alias)

    return failures


def _is_dockerfile_name(name: str) -> bool:
    """Return True for Dockerfile, Dockerfile.<suffix>, and <prefix>.Dockerfile."""
    lower = name.lower()
    return (
        lower == "dockerfile"
        or lower.startswith("dockerfile.")
        or lower.endswith(".dockerfile")
    )


def iter_tracked_dockerfiles(repo_root: Path = Path(".")) -> list[Path]:
    """Return tracked Dockerfile paths relative to repo_root."""
    if (repo_root / ".git").exists():
        proc = subprocess.run(
            [
                "git",
                "-C",
                str(repo_root),
                "ls-files",
                "--",
                "*Dockerfile*",
                "*dockerfile*",
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        paths = [
            repo_root / rel
            for rel in sorted(proc.stdout.splitlines())
            if rel
            and _is_dockerfile_name(Path(rel).name)
            and (repo_root / rel).is_file()
        ]
        return paths

    found: list[Path] = []
    for path in sorted(repo_root.rglob("*")):
        if not path.is_file():
            continue
        if any(part in {".git", "node_modules", ".venv"} for part in path.parts):
            continue
        if _is_dockerfile_name(path.name):
            found.append(path)
    return found


def check_dockerfile_pins(repo_root: Path = Path(".")) -> list[str]:
    failures: list[str] = []
    for path in iter_tracked_dockerfiles(repo_root):
        try:
            rel = path.relative_to(repo_root).as_posix()
        except ValueError:
            rel = path.as_posix()
        if rel in DOCKERFILE_PIN_ALLOWLIST:
            continue
        failures.extend(check_dockerfile(path, display_path=rel))
    return failures


def check_workflow_file(path: Path) -> list[str]:
    failures: list[str] = []
    contents = path.read_text()
    for number, raw in enumerate(contents.splitlines(), 1):
        line = raw.split("#", 1)[0]
        trigger = TRIGGER_RE.match(line)
        if trigger and path.name not in PR_TARGET_ALLOWLIST:
            failures.append(
                f"{path}:{number}: privileged trigger {trigger.group(1)!r} is forbidden"
            )
        action = USES_RE.search(line)
        if action:
            target = action.group(1)
            if not target.startswith(("./", "docker://")):
                _, separator, revision = target.rpartition("@")
                if not separator or not SHA_RE.fullmatch(revision):
                    failures.append(
                        f"{path}:{number}: external action must use a full "
                        f"40-character commit SHA: {target}"
                    )
        latest_match = MUTABLE_LATEST_TAG_RE.search(line)
        if latest_match:
            failures.append(
                f"{path}:{number}: mutable ':latest' container image tag is "
                f"forbidden: {latest_match.group(0)}"
            )
        if MUTABLE_LATEST_FLAVOR_RE.search(line):
            failures.append(
                f"{path}:{number}: mutable 'latest' container image tag "
                f"configuration is forbidden"
            )
    if path.name == TRUSTED_CONTROLLER:
        required = (
            "environment: preview-stack",
            "ref: ${{ github.event.repository.default_branch }}",
            "persist-credentials: false",
            "workflow_dispatch:",
            "github.ref == 'refs/heads/main'",
            '[[ "$INPUT_PR" =~ ^[1-9][0-9]*$ ]]',
            'sha="$(jq -r .head.sha <<<"$pr_json")"',
            "fork previews are not allowed",
        )
        # Colon-suffixed where it matters: this scan reads comments too,
        # and prose about the old trigger must not trip the check.
        forbidden = (
            "pull_request_target:",
            "ref: ${{ github.event.pull_request.head.sha }}",
            "${{ inputs.sha }}",
        )
        for marker in required:
            if marker not in contents:
                failures.append(
                    f"{path}: trusted preview controller is missing {marker!r}"
                )
        for marker in forbidden:
            if marker in contents:
                failures.append(
                    f"{path}: trusted preview controller must not contain {marker!r}"
                )
        if (
            "actions/checkout" in contents
            and "ref: ${{ github.event.pull_request.head.sha }}" in contents
        ):
            failures.append(f"{path}: privileged preview controller checks out PR code")
    return failures


def check_workflows(roots: Iterable[Path] = ROOTS) -> list[str]:
    failures: list[str] = []
    for root in roots:
        if not root.exists():
            continue
        for path in sorted(root.iterdir()):
            if not path.is_file() or path.suffix not in {".yml", ".yaml", ".disabled"}:
                continue
            failures.extend(check_workflow_file(path))
    return failures


def main() -> int:
    failures = check_workflows(ROOTS) + check_dockerfile_pins(Path("."))
    if failures:
        print("\n".join(failures), file=sys.stderr)
        return 1
    print("workflow security policy passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
