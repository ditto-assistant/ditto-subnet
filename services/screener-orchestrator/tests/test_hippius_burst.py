"""Unit tests for API-driven Hippius FR screener burst overflow."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING
from unittest.mock import patch

import pytest

from screener_capacity.hippius import (
    HippiusBurstClient,
    HippiusError,
    HippiusVm,
    load_protected_token,
    plan_burst_reconcile,
    sanitize_firewall_rules,
)

if TYPE_CHECKING:
    import urllib.request
    from pathlib import Path


class _FakeResponse:
    def __init__(self, body: object) -> None:
        self._raw = json.dumps(body).encode("utf-8")

    def read(self) -> bytes:
        return self._raw

    def __enter__(self) -> _FakeResponse:
        return self

    def __exit__(self, *_args: object) -> None:
        return None


def test_client_has_delete_vm_and_never_exposes_stop_vm() -> None:
    client = HippiusBurstClient(api_token="tok-synthetic", ssh_key_ids=(42,))
    assert hasattr(client, "delete_vm")
    assert not hasattr(client, "stop_vm")


def test_client_rejects_hdd_tier_and_invalid_region() -> None:
    with pytest.raises(HippiusError, match="nvme or ssd"):
        HippiusBurstClient(
            api_token="tok",
            os_disk_tier="hdd",  # type: ignore[arg-type]
            ssh_key_ids=(1,),
        )
    with pytest.raises(HippiusError, match="ISO country"):
        HippiusBurstClient(api_token="tok", region="us-central1", ssh_key_ids=(1,))


def test_create_burst_vm_enforces_24h_runway_and_private_network() -> None:
    client = HippiusBurstClient(
        api_token="tok-secret",
        region="FR",
        flavor="large",
        os_disk_tier="ssd",
        ssh_key_ids=(7,),
    )
    with pytest.raises(HippiusError, match="24h compute runway"):
        client.create_burst_vm(
            name="sn118-screener-burst-01",
            balance_usd=2.0,
            active_hourly_burn_usd=0.20,
        )

    captured: dict[str, object] = {}

    def fake_urlopen(req: urllib.request.Request, timeout: int = 20) -> _FakeResponse:
        del timeout
        captured["url"] = req.full_url
        captured["method"] = req.get_method()
        captured["headers"] = dict(req.header_items())
        assert isinstance(req.data, bytes)
        captured["body"] = json.loads(req.data.decode("utf-8"))
        return _FakeResponse(
            {
                "vm_id": "vm-fr-01",
                "name": "sn118-screener-burst-01",
                "status": "pending",
                "flavor": "large",
                "region": "FR",
            }
        )

    with patch("urllib.request.urlopen", side_effect=fake_urlopen):
        vm = client.create_burst_vm(
            name="sn118-screener-burst-01",
            balance_usd=50.0,
            active_hourly_burn_usd=0.20,
        )

    assert vm.vm_id == "vm-fr-01"
    assert captured["method"] == "POST"
    body = captured["body"]
    assert isinstance(body, dict)
    assert body["region"] == "FR"
    assert body["flavor"] == "large"
    assert body["os_disk_tier"] == "ssd"
    assert body["public_ip"] is False
    raw_headers = captured["headers"]
    assert isinstance(raw_headers, dict)
    headers = {str(k).lower(): v for k, v in raw_headers.items()}
    assert "user-agent" in headers


def test_sanitize_firewall_strips_port_22_and_ranges_covering_22() -> None:
    rules = [
        {"protocol": "tcp", "ports": ["22"], "sources": []},
        {"protocol": "tcp", "ports": ["20-25"], "sources": ["0.0.0.0/0"]},
        {"protocol": "tcp", "ports": [], "sources": []},
        {"protocol": "tcp", "ports": ["443"], "sources": []},
        {"protocol": "udp", "ports": ["41641"], "sources": []},
    ]
    cleaned = sanitize_firewall_rules(rules)
    assert cleaned == [
        {"protocol": "tcp", "ports": ["443"], "sources": []},
        {"protocol": "udp", "ports": ["41641"], "sources": []},
    ]


def test_plan_burst_reconcile_deletes_only_confirmed_idle_vms() -> None:
    vms = [
        HippiusVm("vm-1", "sn118-screener-burst-1", "running", "large", "FR"),
        HippiusVm("vm-2", "sn118-screener-burst-2", "running", "large", "FR"),
        HippiusVm("vm-3", "sn118-screener-burst-3", "running", "large", "FR"),
    ]
    # Scale down from 3 to 1: only vm-2 is idle, so delete vm-2 and defer 1.
    plan = plan_burst_reconcile(
        active_vms=vms,
        desired_count=1,
        max_burst_vms=4,
        idle_vm_ids={"vm-2"},
    )
    assert plan.to_create == 0
    assert plan.to_delete == ("vm-2",)
    assert plan.deferred_scale_in == 1

    # Scale up capped by max_burst_vms.
    grow = plan_burst_reconcile(
        active_vms=vms[:1],
        desired_count=6,
        max_burst_vms=3,
        idle_vm_ids=set(),
    )
    assert grow.to_create == 2
    assert grow.to_delete == ()

    # Confirmed-idle stopped VMs are always deleted (100% billing trap).
    with_stopped = [
        *vms[:1],
        HippiusVm("vm-stopped", "sn118-screener-burst-4", "stopped", "large", "FR"),
        HippiusVm(
            "vm-stopped-busy", "sn118-screener-burst-5", "stopped", "large", "FR"
        ),
    ]
    reap = plan_burst_reconcile(
        active_vms=with_stopped,
        desired_count=2,
        max_burst_vms=4,
        idle_vm_ids={"vm-stopped"},
    )
    assert reap.to_create == 1
    assert reap.to_delete == ("vm-stopped",)


def test_missing_vm_id_raises_hippius_error() -> None:
    client = HippiusBurstClient(api_token="tok-secret", ssh_key_ids=(7,))
    with (
        patch(
            "urllib.request.urlopen",
            return_value=_FakeResponse([{"name": "sn118-screener-burst-1"}]),
        ),
        pytest.raises(HippiusError, match="missing vm_id"),
    ):
        client.list_burst_vms()

    with (
        patch(
            "urllib.request.urlopen",
            return_value=_FakeResponse({"name": "sn118-screener-burst-1"}),
        ),
        pytest.raises(HippiusError, match="missing vm_id"),
    ):
        client.create_burst_vm(name="sn118-screener-burst-1")


def test_load_protected_token_refuses_loose_permissions(tmp_path: Path) -> None:
    tok = tmp_path / "hippius.token"
    tok.write_text("synthetic-token\n", encoding="utf-8")
    tok.chmod(0o644)
    with pytest.raises(HippiusError, match="mode-0600"):
        load_protected_token(tok)
    tok.chmod(0o600)
    assert load_protected_token(tok) == "synthetic-token"

    link = tmp_path / "hippius-link.token"
    link.symlink_to(tok)
    with pytest.raises(HippiusError, match="non-symlink"):
        load_protected_token(link)
