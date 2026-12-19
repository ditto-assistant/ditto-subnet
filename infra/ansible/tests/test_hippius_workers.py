#!/usr/bin/env python3
"""Unit tests for Hippius FR worker provisioning CLI, playbooks, and inventory."""

from __future__ import annotations

import importlib.util
import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location(
    "hippius_compute", ROOT / "scripts" / "hippius-compute.py"
)
hippius_compute = importlib.util.module_from_spec(SPEC)
assert SPEC and SPEC.loader
SPEC.loader.exec_module(hippius_compute)


def _extract_private_ipv4_regex() -> re.Pattern[str]:
    text = (ROOT / "ansible" / "tasks" / "assert-hippius-private-ssh.yml").read_text()
    match = re.search(r"is match\(\s*'([^']+)'\s*\)", text)
    assert match is not None, "private IPv4 match regex missing"
    return re.compile(match.group(1))


class HippiusWorkersInfraTest(unittest.TestCase):
    def test_profiles_match_fr_guardrails_and_private_networking(self) -> None:
        scorer = hippius_compute.build_create_payload(
            profile_name="generator-scorer",
            name="hippius-generator-scorer-fr-1",
            ssh_key_ids=[11],
        )
        self.assertEqual(scorer["region"], "FR")
        self.assertEqual(scorer["flavor"], "large")
        self.assertEqual(scorer["os_disk_tier"], "ssd")
        self.assertIs(scorer["public_ip"], False)

        validator = hippius_compute.build_create_payload(
            profile_name="validator-prod",
            name="hippius-validator-prod-fr-1",
            ssh_key_ids=[11],
        )
        self.assertEqual(validator["region"], "FR")
        self.assertEqual(validator["flavor"], "xlarge")
        self.assertEqual(validator["os_disk_tier"], "nvme")
        self.assertIs(validator["public_ip"], False)

    def test_private_ipv4_guard_accepts_private_ips_and_rejects_dns_or_public(
        self,
    ) -> None:
        pattern = _extract_private_ipv4_regex()
        for valid in (
            "10.1.2.3",
            "10.255.255.254",
            "100.64.0.10",
            "100.127.255.254",
            "172.16.0.1",
            "172.31.255.254",
            "192.168.0.1",
            "192.168.255.254",
        ):
            self.assertIsNotNone(pattern.match(valid), f"should accept {valid}")

        for invalid in (
            "10.0.0.1.nip.io",
            "100.64.0.10.attacker.example",
            "8.8.8.8",
            "10.999.0.1",
            "100.63.0.1",
            "100.128.0.1",
            "172.15.0.1",
            "172.32.0.1",
            "192.169.0.1",
            "10.1.2.3 ",
            "",
        ):
            self.assertIsNone(pattern.match(invalid), f"should reject {invalid}")

    def test_inventory_resolves_strict_ssh_without_gcp_iap_leakage(self) -> None:
        if shutil.which("ansible-inventory") is None:
            self.skipTest("ansible-inventory not installed")
        raw = subprocess.check_output(
            [
                "ansible-inventory",
                "-i",
                str(ROOT / "ansible" / "inventory" / "hippius-workers.example.yml"),
                "--list",
            ],
            cwd=ROOT / "ansible",
            text=True,
        )
        inv = json.loads(raw)
        hostvars = inv["_meta"]["hostvars"]
        self.assertIn("hippius_generator_scorer", inv)
        self.assertIn("hippius_validator_prod", inv)
        self.assertNotIn("role_generator_scorer", inv)
        self.assertNotIn("role_validator_prod", inv)

        pattern = _extract_private_ipv4_regex()
        for host in ("hippius-generator-scorer-fr-1", "hippius-validator-prod-fr-1"):
            hv = hostvars[host]
            ssh_args = hv.get("ansible_ssh_common_args", "")
            self.assertEqual(hv.get("hippius_region"), "FR")
            self.assertIsNotNone(pattern.match(hv.get("ansible_host", "")))
            self.assertIn("StrictHostKeyChecking=yes", ssh_args)
            self.assertNotIn("StrictHostKeyChecking=no", ssh_args)
            self.assertNotIn("StrictHostKeyChecking=accept-new", ssh_args)
            self.assertNotIn("start-iap-tunnel", ssh_args)

        for playbook, group in (
            ("hippius-generator-scorer.yml", "hippius_generator_scorer"),
            ("hippius-validator-prod.yml", "hippius_validator_prod"),
        ):
            text = (ROOT / "ansible" / "playbooks" / playbook).read_text()
            self.assertIn(f"required_group: {group}", text)
            self.assertIn(f"hosts: {group}", text)
            self.assertIn("assert-hippius-private-ssh.yml", text)


if __name__ == "__main__":
    unittest.main()
