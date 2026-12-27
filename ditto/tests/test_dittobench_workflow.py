import re
import tomllib
from fnmatch import fnmatch
from pathlib import Path

import yaml

WORKFLOW_PATH = Path(__file__).parents[2] / ".github/workflows/dittobench.yml"
RELEASE_WORKFLOW_PATH = Path(__file__).parents[2] / ".github/workflows/release.yml"
COMPONENTS_PATH = Path(__file__).parents[2] / "release/components.toml"


def _release_component_for(path: str) -> str | None:
    """The release-graph component whose paths cover ``path``, if any."""
    components = tomllib.loads(COMPONENTS_PATH.read_text())["components"]
    for name, component in components.items():
        if any(fnmatch(path, pattern) for pattern in component.get("paths", [])):
            return name
    return None


def _step(steps: list[dict], name: str) -> dict:
    return next(step for step in steps if step.get("name") == name)


def _release_identity_gate_versions() -> list[int]:
    workflow = yaml.safe_load(RELEASE_WORKFLOW_PATH.read_text())
    verify = _step(
        workflow["jobs"]["deploy-dittobench"]["steps"],
        "Verify the live practice endpoint reports its release identity",
    )
    gate = re.search(
        r"\.supported_bench_versions \| sort == \[([\d, ]+)\]", verify["run"]
    )
    assert gate is not None, "release.yml identity gate not found"
    return [int(v) for v in gate.group(1).split(",")]
