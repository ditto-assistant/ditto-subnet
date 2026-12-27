"""The release's bounded read-back of a tag it has just pushed."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).parents[2]
SCRIPT = ROOT / "scripts" / "verify-image-tag.sh"
WORKFLOW = ROOT / ".github" / "workflows" / "release.yml"
PUSHED = "sha256:" + "a" * 64
STALE = "sha256:" + "b" * 64


def _run(
    tmp_path: Path, replies: list[str | None], expected: str = PUSHED
) -> tuple[subprocess.CompletedProcess[str], int]:
    """Run the script against a registry giving ``replies``; None is a 404."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for index, digest in enumerate(replies, 1):
        body = "" if digest is None else json.dumps({"digest": digest})
        (tmp_path / f"reply-{index}").write_text(body)
    calls = tmp_path / "calls"
    calls.write_text("0")
    docker = bin_dir / "docker"
    docker.write_text(
        "#!/usr/bin/env bash\n"
        f'n=$(($(cat "{calls}") + 1)); echo "$n" > "{calls}"\n'
        f'reply="{tmp_path}/reply-$n"\n'
        '[ -s "$reply" ] || { echo "not found" >&2; exit 1; }\n'
        'cat "$reply"\n'
    )
    docker.chmod(0o755)
    result = subprocess.run(
        [str(SCRIPT), "registry.example/image:tag", expected],
        capture_output=True,
        text=True,
        check=False,
        env={
            **os.environ,
            "PATH": f"{bin_dir}:{os.environ['PATH']}",
            "VERIFY_IMAGE_TAG_ATTEMPTS": "3",
            "VERIFY_IMAGE_TAG_DELAY_SECONDS": "0",
        },
    )
    return result, int(calls.read_text())


@pytest.mark.parametrize(
    ("replies", "reads"),
    [([PUSHED], 1), ([None, PUSHED], 2), ([STALE, None, PUSHED], 3)],
)
def test_waits_for_the_pushed_digest(
    tmp_path: Path, replies: list[str | None], reads: int
) -> None:
    result, calls = _run(tmp_path, replies)
    assert result.returncode == 0, result.stderr
    assert calls == reads


@pytest.mark.parametrize("reply", [None, STALE])
def test_gives_up_when_the_tag_never_matches(tmp_path: Path, reply: str | None) -> None:
    result, calls = _run(tmp_path, [reply] * 5)
    assert result.returncode == 1
    assert calls == 3
    assert "never resolved" in result.stderr


def test_rejects_a_malformed_expected_digest_without_reading(tmp_path: Path) -> None:
    result, calls = _run(tmp_path, [PUSHED], expected="null")
    assert result.returncode == 1
    assert calls == 0


def test_release_reads_every_pushed_tag_through_the_script() -> None:
    text = WORKFLOW.read_text()
    assert "imagetools inspect \\\n              --format" not in text
    assert "--format '{{json .Manifest}}'" not in text

    jobs = yaml.safe_load(text)["jobs"]
    users = {
        name
        for name, job in jobs.items()
        if any("verify-image-tag.sh" in s.get("run", "") for s in job.get("steps", []))
    }
    assert users == {
        "assemble-screener-fleet-release",
        "build-validator",
        "build-dittobench",
        "stage-stack-release",
        "promote-stack-release",
    }
    for name in users:
        steps = jobs[name]["steps"]
        checkout = next(
            i for i, s in enumerate(steps) if "actions/checkout" in s.get("uses", "")
        )
        first_use = next(
            i for i, s in enumerate(steps) if "verify-image-tag.sh" in s.get("run", "")
        )
        assert checkout < first_use, name
        assert jobs[name]["permissions"]["contents"] == "read", name
