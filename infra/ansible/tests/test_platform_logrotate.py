#!/usr/bin/env python3
"""Static and contract tests for Platform pm2 logrotate configuration."""

from __future__ import annotations

import re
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
        self.assertIn(r"^[1-9][0-9]*[kMG]$", tasks)
        self.assertIn("search', '\\\\.\\\\.'", tasks)
        # Ensure standalone playbook tasks do not touch .env or Secret Manager.
        playbook = (ROOT / "playbooks" / "gcp-platform-logrotate.yml").read_text()
        active_lines = "\n".join(
            line for line in playbook.splitlines() if not line.lstrip().startswith("#")
        )
        self.assertNotIn("gcloud", active_lines)
        self.assertNotIn(".env", active_lines)
        self.assertIn("logrotate.yml", active_lines)

    def test_main_role_imports_logrotate_tagged(self) -> None:
        main_tasks = (ROLE / "tasks" / "main.yml").read_text()
        self.assertRegex(
            main_tasks,
            re.compile(
                r"import_tasks:\s+logrotate\.yml\s+tags:\s+\[platform-logrotate\]"
            ),
        )


if __name__ == "__main__":
    unittest.main()
