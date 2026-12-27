"""Proof-oriented build/runtime reachability regressions for static preflight."""

from __future__ import annotations

import pytest

from ditto_screener.source_reachability import (
    ReachabilityState,
    analyze_reachability,
)


def _states(files: dict[str, str]) -> dict[str, ReachabilityState]:
    return {path: item.state for path, item in analyze_reachability(files).items()}


def test_secret_mount_does_not_expose_an_uncopied_helper() -> None:
    result = analyze_reachability(
        {
            "Dockerfile": (
                "FROM python:3.12 AS builder\n"
                "COPY app /app/app\n"
                "RUN --mount=type=secret,id=build_key python -m compileall /app/app\n"
                "FROM python:3.12-slim\n"
                "COPY --from=builder /app/app /app/app\n"
                'ENTRYPOINT ["python", "/app/app/main.py"]\n'
            ),
            "app/main.py": "print('ready')\n",
            "scripts/local_rehearsal.py": "print('local only')\n",
        }
    )
    assert result["scripts/local_rehearsal.py"].state == ReachabilityState.PROVEN_INERT


def test_json_copy_and_json_entrypoint_preserve_exact_container_path() -> None:
    result = analyze_reachability(
        {
            "Dockerfile": (
                'FROM python:3.12\nCOPY ["src/main.py", "/app/main.py"]\n'
                'ENTRYPOINT ["python", "/app/main.py"]\n'
            ),
            "src/main.py": "print('service')",
        }
    )

    assert result["src/main.py"].state == ReachabilityState.PROVEN_REACHABLE


def test_unused_multistage_builder_is_not_effective_build() -> None:
    result = analyze_reachability(
        {
            "Dockerfile": (
                "FROM alpine AS unused\nCOPY danger.sh /danger.sh\nRUN /danger.sh\n"
                'FROM scratch\nCMD ["/safe"]\n'
            ),
            "danger.sh": "echo unused",
        }
    )
    assert result["danger.sh"].state == ReachabilityState.PROVEN_INERT


def test_copy_from_tracks_source_mapping_into_final_stage() -> None:
    result = analyze_reachability(
        {
            "Dockerfile": (
                "FROM python:3.12 AS build\n"
                "COPY src/main.py /workspace/main.py\n"
                "FROM python:3.12\n"
                "COPY --from=build /workspace/main.py /app/main.py\n"
                'ENTRYPOINT ["python", "/app/main.py"]\n'
            ),
            "src/main.py": "print('service')",
        }
    )

    assert result["src/main.py"].state == ReachabilityState.PROVEN_REACHABLE


def test_from_named_stage_makes_parent_effective() -> None:
    result = analyze_reachability(
        {
            "Dockerfile": (
                "FROM alpine AS base\nCOPY prepare.sh /prepare.sh\nRUN /prepare.sh\n"
                'FROM base AS final\nCMD ["/bin/true"]\n'
            ),
            "prepare.sh": "echo built",
        }
    )
    assert result["prepare.sh"].state == ReachabilityState.PROVEN_REACHABLE


@pytest.mark.parametrize(
    "copy",
    [
        "COPY $SOURCE /app",
        "COPY ${SOURCE} /app",
        "COPY ../outside /app",
    ],
)
def test_dynamic_or_outside_copy_never_proves_reachability(copy: str) -> None:
    result = analyze_reachability(
        {
            "Dockerfile": f'FROM alpine\n{copy}\nCMD ["/bin/true"]\n',
            "src/main.rs": "fn main() {}",
        }
    )
    assert result["src/main.rs"].state == ReachabilityState.UNRESOLVED


@pytest.mark.parametrize(
    "dockerfile",
    [
        (
            "FROM python:3.12\nCOPY main.py /app/main.py\n"
            'ENTRYPOINT ["python", "$APP"]\n'
        ),
        (
            "FROM python:3.12\nCOPY main.py /app/main.py\n"
            "RUN --mount=type=bind,target=/src python /app/main.py\n"
        ),
        (
            "FROM python:3.12\nADD https://example.invalid/main.py /app/main.py\n"
            'ENTRYPOINT ["python", "/app/main.py"]\n'
        ),
        (
            "FROM python:3.12\nWORKDIR $APP_DIR\nCOPY main.py ./main.py\n"
            'ENTRYPOINT ["python", "./main.py"]\n'
        ),
    ],
)
def test_dynamic_buildkit_forms_never_prove_candidate(dockerfile: str) -> None:
    result = analyze_reachability(
        {"Dockerfile": dockerfile, "main.py": "print('service')"}
    )

    assert result["main.py"].state != ReachabilityState.PROVEN_REACHABLE


def test_dynamic_from_never_proves_literal_entrypoint() -> None:
    result = analyze_reachability(
        {
            "Dockerfile": (
                "ARG BASE=python:3.12\nFROM ${BASE}\n"
                "COPY main.py /app/main.py\n"
                'ENTRYPOINT ["python", "/app/main.py"]\n'
            ),
            "main.py": "print('service')",
        }
    )

    assert result["main.py"].state == ReachabilityState.UNRESOLVED


def test_literal_copy_glob_is_resolved() -> None:
    result = analyze_reachability(
        {
            "Dockerfile": (
                "FROM python:3.12\nCOPY *.py /app/\n"
                'ENTRYPOINT ["python", "/app/main.py"]\n'
            ),
            "main.py": "print('ready')",
            "notes.txt": "not source",
        }
    )
    assert result["main.py"].state == ReachabilityState.PROVEN_REACHABLE
    assert result["notes.txt"].state == ReachabilityState.PROVEN_INERT


def test_dynamic_cargo_command_never_proves_targets() -> None:
    result = analyze_reachability(
        {
            "Dockerfile": (
                "FROM rust:bookworm\nCOPY . /workspace\nWORKDIR /workspace\n"
                "RUN cargo build $CARGO_FLAGS\n"
            ),
            "Cargo.toml": '[package]\nname="app"\nversion="0.1.0"\n',
            "src/main.rs": "fn main() {}",
        }
    )

    assert result["src/main.rs"].state == ReachabilityState.UNRESOLVED


def test_cargo_path_dependency_target_is_reachable() -> None:
    result = analyze_reachability(
        {
            "Dockerfile": "FROM rust:bookworm\nCOPY . .\nRUN cargo build --release\n",
            "Cargo.toml": (
                '[package]\nname="app"\nversion="0.1.0"\n'
                '[dependencies]\nshared={path="crates/shared"}\n'
            ),
            "src/main.rs": "fn main() {}",
            "crates/shared/Cargo.toml": ('[package]\nname="shared"\nversion="0.1.0"\n'),
            "crates/shared/src/lib.rs": "pub fn value() {}",
        }
    )
    assert (
        result["crates/shared/src/lib.rs"].state == ReachabilityState.PROVEN_REACHABLE
    )


def test_not_test_gated_rust_indirection_is_production_reachable() -> None:
    result = analyze_reachability(
        {
            "Dockerfile": "FROM rust:bookworm\nCOPY . .\nRUN cargo build --release\n",
            "Cargo.toml": '[package]\nname="app"\nversion="0.1.0"\n',
            "src/main.rs": (
                '#[cfg(not(test))]\ninclude!("../vendor/runtime.rs");\nfn main() {}'
            ),
            "vendor/runtime.rs": "pub fn run() {}",
        }
    )

    assert result["vendor/runtime.rs"].state == ReachabilityState.PROVEN_REACHABLE


def test_python_relative_import_graph_is_followed() -> None:
    result = analyze_reachability(
        {
            "Dockerfile": (
                "FROM python:3.12\nCOPY . /app\n"
                'ENTRYPOINT ["python", "/app/pkg/main.py"]\n'
            ),
            "pkg/main.py": "from . import service\nservice.run()",
            "pkg/service.py": "def run(): pass",
        }
    )
    assert result["pkg/service.py"].state == ReachabilityState.PROVEN_REACHABLE


@pytest.mark.parametrize(
    "source",
    [
        "import importlib\nimportlib.import_module(name)",
        "__import__(module_name)",
    ],
)
def test_dynamic_python_import_keeps_other_sources_unresolved(source: str) -> None:
    result = analyze_reachability(
        {
            "Dockerfile": (
                'FROM python:3.12\nCOPY . /app\nENTRYPOINT ["python", "/app/main.py"]\n'
            ),
            "main.py": source,
            "plugins/unknown.py": "def run(): pass",
        }
    )
    assert result["plugins/unknown.py"].state == ReachabilityState.UNRESOLVED


@pytest.mark.parametrize(
    ("entry_source", "dependency"),
    [
        ('import "./service.js";', "service.js"),
        ('const service = require("./service");', "service.js"),
        ('source "./helpers/start.sh"', "helpers/start.sh"),
        ('. "./helpers/start.sh"', "helpers/start.sh"),
    ],
)
def test_literal_script_imports_are_followed(
    entry_source: str, dependency: str
) -> None:
    entry = "main.js" if dependency.endswith(".js") else "main.sh"
    result = analyze_reachability(
        {
            "Dockerfile": f'FROM alpine\nCOPY . /app\nENTRYPOINT ["/app/{entry}"]\n',
            entry: entry_source,
            dependency: "export VALUE=1",
        }
    )
    assert result[dependency].state == ReachabilityState.PROVEN_REACHABLE
