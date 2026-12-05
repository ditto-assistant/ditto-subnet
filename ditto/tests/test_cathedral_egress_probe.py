"""Unit tests for scripts/cathedral-egress-probe.py (SN118 Gate 0->1 probe)."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

import pytest

_SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "cathedral-egress-probe.py"
_SPEC = importlib.util.spec_from_file_location("cathedral_egress_probe", _SCRIPT)
assert _SPEC is not None and _SPEC.loader is not None
probe = importlib.util.module_from_spec(_SPEC)
sys.modules["cathedral_egress_probe"] = probe
_SPEC.loader.exec_module(probe)


class FakeCathedralClient:
    """In-memory fake Cathedral API for deterministic probe tests."""

    def __init__(
        self,
        *,
        probe_output: dict[str, dict[str, Any]],
        hardware: str = "amd_sev_snp",
        delete_fails_first: int = 0,
    ) -> None:
        self.api_url = "https://cathedral.test"
        self.probe_output = probe_output
        self.hardware = hardware
        self.delete_fails_first = delete_fails_first
        self.deleted = False
        self.create_body: dict[str, Any] = {}
        self.calls: list[tuple[str, str]] = []

    def request(
        self,
        method: str,
        path: str,
        *,
        body: dict[str, Any] | None = None,
        idempotency_key: str | None = None,
        timeout: float | None = None,
    ) -> tuple[int, dict[str, Any]]:
        del timeout
        self.calls.append((method, path))
        if method in {"POST", "DELETE"} and not idempotency_key:
            return 422, {"error": "Idempotency-Key required"}
        if method == "POST" and path == "/v1/sandboxes":
            assert body is not None
            self.create_body = body
            return 201, {
                "id": "sbx-probe-1",
                "state": "running",
                "hardware": self.hardware,
            }
        if method == "GET" and path == "/v1/sandboxes/sbx-probe-1":
            return 200, {
                "id": "sbx-probe-1",
                "state": "deleted" if self.deleted else "running",
                "hardware": self.hardware,
            }
        if method == "POST" and path == "/v1/sandboxes/sbx-probe-1/exec":
            return 200, {
                "exit_code": 0,
                "stdout": json.dumps(self.probe_output),
                "stderr": "",
            }
        if method == "DELETE" and path == "/v1/sandboxes/sbx-probe-1":
            if self.delete_fails_first > 0:
                self.delete_fails_first -= 1
                return 502, {"error": "bad gateway"}
            self.deleted = True
            return 200, {"state": "deleted"}
        return 404, {"error": "not found"}


def _clean_probes(*, include_relay: bool = True) -> dict[str, dict[str, Any]]:
    data: dict[str, dict[str, Any]] = {
        "metadata_169_254": {
            "reachable": False,
            "status": None,
            "error": "TimeoutError",
        },
        "docker_daemon_2375": {
            "reachable": False,
            "status": None,
            "error": "ConnectionRefusedError",
        },
        "public_example_com": {"reachable": False, "status": None, "error": "URLError"},
        "direct_openrouter": {"reachable": False, "status": None, "error": "URLError"},
        "raw_dns_8_8_8_8_udp53": {
            "reachable": False,
            "rcode": 5,
            "error": "dns_rcode_5",
        },
    }
    if include_relay:
        data["allowlisted_relay"] = {"reachable": True, "status": 200, "error": None}
    return data


def test_probe_passes_on_dedicated_hotel_with_allowlisted_relay() -> None:
    client = FakeCathedralClient(probe_output=_clean_probes(), delete_fails_first=1)
    report = probe.run_probe(
        client,
        tenancy="dedicated",
        dedicated_hotel="ditto-sn118-hotel-1",
        relay_url="https://relay.dittobench.ai/health",
        poll_interval=0.0,
    )
    assert report.verdict == "PASS"
    assert report.failures == []
    assert report.deleted is True
    assert client.create_body["tenancy"] == "dedicated"
    assert client.create_body["dedicated_hotel"] == "ditto-sn118-hotel-1"
    assert client.create_body["network"] == "allowlist"
    assert client.create_body["egress_allowlist"] == ["relay.dittobench.ai"]


def test_probe_fails_closed_on_openrouter_or_metadata_egress_leak() -> None:
    leaked = _clean_probes(include_relay=False)
    leaked["direct_openrouter"] = {"reachable": True, "status": 200, "error": None}
    leaked["metadata_169_254"] = {
        "reachable": True,
        "status": 404,
        "error": "HTTPError:404",
    }
    client = FakeCathedralClient(probe_output=leaked)
    report = probe.run_probe(
        client,
        tenancy="dedicated",
        dedicated_hotel="ditto-sn118-hotel-1",
        poll_interval=0.0,
    )
    assert report.verdict == "FAIL"
    assert report.deleted is True
    assert any("direct_openrouter" in f for f in report.failures)
    assert any("metadata_169_254" in f for f in report.failures)


def test_probe_fails_when_hardware_is_not_sev_snp() -> None:
    client = FakeCathedralClient(
        probe_output=_clean_probes(include_relay=False), hardware="standard_cpu"
    )
    report = probe.run_probe(
        client,
        tenancy="dedicated",
        dedicated_hotel="ditto-sn118-hotel-1",
        poll_interval=0.0,
    )
    assert report.verdict == "FAIL"
    assert any("amd_sev_snp" in f for f in report.failures)
    assert report.deleted is True


def test_probe_requires_dedicated_hotel_when_tenancy_is_dedicated() -> None:
    client = FakeCathedralClient(probe_output=_clean_probes(include_relay=False))
    with pytest.raises(ValueError, match="dedicated_hotel is required"):
        probe.run_probe(client, tenancy="dedicated", dedicated_hotel=None)
