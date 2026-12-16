"""The canonical room command: fixed per policy, egress first, no lease values."""

from __future__ import annotations

import json

from ditto_cathedral_attestation import (
    LEASE_PATH,
    ROOM_EGRESS_SCRIPT,
    command_sha256,
    egress_policy_sha256,
)
from ditto_cathedral_attestation.testing import (
    RUNNER_IMAGE,
    SCORER_IMAGE,
    FakeCathedral,
)
from ditto_cathedral_attestation.testing import test_policy as make_policy


def _script() -> str:
    return make_policy(FakeCathedral()).room_command()[-1]


def test_command_is_env_cleared_shell_with_every_placeholder_filled() -> None:
    argv = make_policy(FakeCathedral()).room_command()
    assert argv[:2] == ["/usr/bin/env", "-i"]
    assert argv[-2:-1] == ["-c"]
    assert "@" not in argv[-1].replace(RUNNER_IMAGE, "").replace(SCORER_IMAGE, "")


def test_egress_runs_before_any_image_is_pulled_or_started() -> None:
    script = _script()
    assert ROOM_EGRESS_SCRIPT in script
    egress_at = script.index(ROOM_EGRESS_SCRIPT)
    assert egress_at < script.index("docker pull")
    assert egress_at < script.index("docker run")
    assert "exit 93" in ROOM_EGRESS_SCRIPT


def test_runner_uses_the_locked_venv_without_extra_privileges() -> None:
    script = _script()
    run = script[script.index("docker run") :]
    assert (
        f"{RUNNER_IMAGE} /app/.venv/bin/python -m ditto.validator.cathedral_room" in run
    )
    assert LEASE_PATH in run
    assert "--privileged" not in script
    assert "--pid host" not in script


def test_command_hash_matches_cathedral_argv_encoding() -> None:
    policy = make_policy(FakeCathedral())
    argv = policy.room_command()
    assert policy.room_command_sha256() == command_sha256(argv)
    # Cathedral hashes compact JSON of the argv list.
    assert json.loads(json.dumps(argv, separators=(",", ":"))) == argv


def test_egress_policy_digest_is_stable_hex() -> None:
    digest = egress_policy_sha256()
    assert len(digest) == 64
    assert digest == egress_policy_sha256()
