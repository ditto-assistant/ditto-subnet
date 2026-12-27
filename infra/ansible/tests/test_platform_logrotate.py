#!/usr/bin/env python3
"""Static and contract tests for Platform pm2 logrotate configuration."""

from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ROLE = ROOT / "roles" / "platform_app"


class PlatformLogrotateTest(unittest.TestCase):
    def test_defaults_define_bounded_logrotate_policy(self) -> None:
        text = (ROLE / "defaults" / "main.yml").read_text()
        self.assertIn("platform_logrotate_enabled: true", text)
        self.assertIn("platform_logrotate_maxsize: 250M", text)
        self.assertIn("platform_logrotate_rotate: 14", text)
        self.assertIn("platform_logrotate_maxage: 14", text)
        self.assertIn("{{ platform_root }}/logs/*.log", text)
        self.assertIn("/opt/ditto-platform-relay/releases/*/logs/*.log", text)
        self.assertIn("/opt/ditto-platform/logs/*.log", text)

    def test_template_enforces_copytruncate_and_owner_drop(self) -> None:
        tpl = (ROLE / "templates" / "ditto-platform-api.logrotate.j2").read_text()
        for directive in (
            "su {{ platform_owner }} {{ platform_group }}",
            "copytruncate",
            "missingok",
            "notifempty",
            "maxsize {{ platform_logrotate_maxsize }}",
            "rotate {{ platform_logrotate_rotate }}",
            "maxage {{ platform_logrotate_maxage }}",
            "compress",
            "delaycompress",
        ):
            self.assertIn(directive, tpl)

    def test_tasks_validate_config_and_reject_path_traversal(self) -> None:
        tasks = (ROLE / "tasks" / "logrotate.yml").read_text()
        self.assertIn('validate: "/usr/sbin/logrotate -d %s"', tasks)
        self.assertIn("platform_logrotate_rotate | int <= 30", tasks)
        self.assertIn("platform_logrotate_maxage | int <= 30", tasks)
        # Ensure standalone playbook tasks do not touch .env or Secret Manager.
        playbook = (ROOT / "playbooks" / "gcp-platform-logrotate.yml").read_text()
        active_lines = "\n".join(
            line for line in playbook.splitlines() if not line.lstrip().startswith("#")
        )
        self.assertNotIn("gcloud", active_lines)
        self.assertNotIn(".env", active_lines)
        self.assertIn("tasks_from: logrotate", active_lines)
        self.assertNotIn("include_vars", active_lines)

    def test_main_role_imports_logrotate_tagged(self) -> None:
        main_tasks = (ROLE / "tasks" / "main.yml").read_text()
        self.assertRegex(
            main_tasks,
            re.compile(
                r"import_tasks:\s+logrotate\.yml\s+tags:\s+\[platform-logrotate\]"
            ),
        )

    def _run_policy(self, overrides: dict[str, object]) -> subprocess.CompletedProcess:
        """Run the real playbook's policy gate with inventory group variables."""
        with tempfile.TemporaryDirectory() as directory:
            inventory = Path(directory) / "inventory.json"
            inventory.write_text(
                json.dumps(
                    {
                        "role_platform_app": {
                            "hosts": {"fixture": {"ansible_connection": "local"}},
                            "vars": overrides,
                        }
                    }
                )
            )
            return subprocess.run(
                [
                    "ansible-playbook",
                    "-i",
                    str(inventory),
                    str(ROOT / "playbooks" / "gcp-platform-logrotate.yml"),
                    "--tags",
                    "platform-logrotate-policy",
                    "-e",
                    "ansible_become=false",
                ],
                cwd=ROOT,
                env={**os.environ, "ANSIBLE_NOCOLOR": "1"},
                capture_output=True,
                text=True,
                timeout=120,
            )

    def test_default_policy_passes_its_own_validation(self) -> None:
        result = self._run_policy({})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("ok: [fixture]", result.stdout)

    def test_inventory_overrides_reach_the_policy_gate(self) -> None:
        # Each value is only rejected if inventory beats the role defaults.
        for override in (
            {"platform_logrotate_rotate": 99},
            {"platform_logrotate_maxsize": "0M"},
            {"platform_logrotate_paths": ["/opt/ditto-platform/../etc/a.log"]},
            {"platform_logrotate_paths": ["/opt/ditto-platform/logs/plainlog"]},
        ):
            with self.subTest(override=override):
                result = self._run_policy(override)
                self.assertNotEqual(result.returncode, 0, result.stdout)
                self.assertIn("Invalid Platform logrotate bounds", result.stdout)


if __name__ == "__main__":
    unittest.main()
