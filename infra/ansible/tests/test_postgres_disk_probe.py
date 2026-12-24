#!/usr/bin/env python3
"""Run the real disk probe against stub df/du/psql; check the row it writes."""

import os
import subprocess
import tempfile
import unittest
from pathlib import Path

ROLE = Path(__file__).resolve().parents[1] / "roles" / "postgres"
SCRIPT = ROLE / "files" / "ditto-postgres-disk-probe.sh"


class DiskProbeTest(unittest.TestCase):
    def probe(self, available, df_total="100000", other="90000"):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            stubs = {
                "df": (
                    f"echo header; echo '/dev/sda1 {df_total} 0 {available} 0% /';"
                    f"echo '/dev/sdb1 {df_total} 0 {other} 0% /logs'"
                ),
                "du": 'case "$*" in *pg_wal*) echo "77 x";; *) echo "88 x";; esac',
                "psql": f"cat > {root}/sql",
            }
            for name, body in stubs.items():
                path = root / name
                path.write_text(f"#!/bin/sh\n{body}\n")
                path.chmod(0o755)
            result = subprocess.run(
                ["bash", str(SCRIPT)],
                env={
                    "PATH": f"{root}:{os.environ['PATH']}",
                    "POSTGRES_DISK_PROBE_DATA_DIR": "/data",
                    "POSTGRES_DISK_PROBE_LOG_DIR": "/logs",
                    "POSTGRES_DISK_PROBE_DATABASE": "db",
                },
                capture_output=True,
                text=True,
                check=False,
            )
            sql = root / "sql"
            return result, sql.read_text() if sql.exists() else ""

    def test_records_the_filesystem_wal_and_logs(self):
        result, sql = self.probe("60000")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("100000, 60000, 77, 88)", sql)
        self.assertNotIn("FULL", result.stderr)

    def test_warns_at_error_priority_and_still_records(self):
        result, sql = self.probe("18000")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(
            "<3>ditto-postgres-disk-probe: DATABASE DISK 82% FULL", result.stderr
        )
        self.assertIn("INSERT INTO database_disk_samples", sql)

    def test_reports_the_fuller_filesystem_when_logs_live_elsewhere(self):
        _, sql = self.probe("60000", other="5000")
        self.assertIn("100000, 5000, 77, 88)", sql)

    def test_a_malformed_measurement_writes_nothing(self):
        result, sql = self.probe("1); DROP TABLE x")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("unexpected measurement", result.stderr)
        self.assertEqual(sql, "")

    def test_the_narrow_tag_never_reaches_tuning_or_a_restart(self):
        blocks = (ROLE / "tasks" / "main.yml").read_text().split("\n- name: ")
        tagged = [block for block in blocks if "postgres-disk-hygiene]" in block]
        self.assertEqual(len(tagged), 5)
        for block in tagged:
            self.assertNotIn("restart postgresql", block)
            self.assertNotIn("postgres_tuning", block)

    def test_clearing_the_database_removes_every_installed_file(self):
        tasks = (ROLE / "tasks" / "disk_probe.yml").read_text()
        removal = tasks.index("state: absent")
        self.assertLess(tasks.rindex("state: stopped"), removal)
        teardown = tasks[tasks.rindex("- name:", 0, removal) :]
        for installed in (
            "/etc/systemd/system/ditto-postgres-disk-probe.timer",
            "/etc/systemd/system/ditto-postgres-disk-probe.service",
            '"{{ postgres_disk_probe_bin }}"',
        ):
            self.assertIn(f"- {installed}", teardown)
        self.assertIn("postgres_disk_probe_database | length == 0", teardown)


if __name__ == "__main__":
    unittest.main()
