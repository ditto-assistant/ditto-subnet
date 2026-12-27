#!/usr/bin/env python3
"""The base role's team sudoers grant: valid, exact, and complete for our units."""

import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import yaml
from jinja2 import Environment, FileSystemLoader, StrictUndefined

ROOT = Path(__file__).resolve().parents[3]
ANSIBLE = ROOT / "infra/ansible"
UNITS = yaml.safe_load((ANSIBLE / "roles/base/defaults/main.yml").read_text())[
    "base_team_units"
]

# Units the team may not control without a password, and why.
EXCLUDED = {
    # Isolation guards: stopping one removes a security boundary.
    "ditto-coding-executor-capability-ingress-guard",
    "ditto-coding-executor-client-guard",
    "ditto-coding-executor-egress-guard",
    "ditto-coding-hosted-egress",
    "ditto-egress-proxy",
    "ditto-imds-guard",
    "ditto-sandbox-firewall",
    # Daemons that isolate untrusted work.
    "ditto-coding-executor-docker",
    "ditto-screener-docker",
    # Custody and hosted coding need their own approval.
    "ditto-coding-custody@",
    "ditto-coding-hosted-worker",
    # Started only by a failed backup.
    "ditto-postgres-backup-failed",
    # Retired; our tooling only removes or disables them.
    "ditto-image-builder",
    "ditto-validator-auto-update.timer",
}


def render() -> str:
    environment = Environment(  # same block handling as Ansible's template module
        loader=FileSystemLoader(ANSIBLE / "roles/base/templates"),
        trim_blocks=True,
        keep_trailing_newline=True,
        undefined=StrictUndefined,
    )
    return environment.get_template("ditto-team.sudoers.j2").render(
        base_team_units=UNITS
    )


class TeamSudoersTest(unittest.TestCase):
    def test_policy_is_valid_sudoers(self) -> None:
        visudo = shutil.which("visudo", path="/usr/sbin:/usr/bin:/sbin")
        if visudo is None:
            self.skipTest("visudo is not installed")
        with tempfile.TemporaryDirectory() as directory:
            policy = Path(directory) / "ditto-team"
            policy.write_text(render())
            policy.chmod(0o440)
            result = subprocess.run(
                [visudo, "-cf", str(policy)], capture_output=True, text=True
            )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_root_commands_are_exact_and_exclude_deploy(self) -> None:
        rules = [
            line for line in render().splitlines() if line and not line.startswith("#")
        ]
        self.assertEqual(rules.pop(), "%ditto ALL=(deploy) NOPASSWD: ALL")
        unit = r"ditto-[a-z0-9-]+(@\[1-9\](\[0-9\])?)?(\.service|\.timer)?"
        for rule in rules:
            prefix, command = rule.split(" NOPASSWD: ")
            self.assertEqual(prefix, "%ditto, !deploy ALL=(root)")
            self.assertRegex(
                command,
                rf"^/bin/systemctl ((start|stop|restart) {unit}"
                r"|daemon-reload|reload caddy)\Z",
            )

    def test_every_managed_unit_is_granted_or_excluded(self) -> None:
        found = set()
        for path in [
            *ANSIBLE.glob("roles/*/tasks/*.yml"),
            *ANSIBLE.glob("roles/*/templates/*"),
            ROOT / "scripts/install-validator-stack-auto-update.sh",
        ]:
            for name, suffix in re.findall(
                r"\b(ditto-[a-z0-9-]+@?)[^\s/\"']*?\.(service|timer)\b",
                path.name + "\n" + path.read_text(),
            ):
                found.add(name + (".timer" if suffix == "timer" else ""))
        for path in ANSIBLE.glob("roles/*/defaults/main.yml"):
            for key, value in (yaml.safe_load(path.read_text()) or {}).items():
                if key.endswith("_unit") and str(value).startswith("ditto-"):
                    found.add(value)
        self.assertGreater(len(found), 30)
        granted = {re.sub(r"\[.*", "", unit) for unit in UNITS}
        self.assertFalse(granted & EXCLUDED)
        self.assertEqual(
            found - granted - EXCLUDED, set(), "grant or exclude these units"
        )


if __name__ == "__main__":
    unittest.main()
