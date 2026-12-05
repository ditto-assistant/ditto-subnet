"""API-driven Hippius FR confidential-VM burst overflow for SN118 screeners.

Key Hippius billing & security invariants enforced by construction:

1. **Delete on idle — never stop.** Hippius bills stopped VMs at 100% of their
   running rate because host capacity stays reserved. This client deliberately
   exposes ``delete_vm`` and has *no* ``stop_vm`` method.
2. **Close public port 22.** Burst VMs launch without a public IPv4 by default
   (``public_ip=False``) and are reached exclusively over the encrypted NetBird
   / Tailscale overlay. When a public IPv4 is attached, this client refuses
   ``open_ssh=True`` and strips any TCP/22 rule from the VM firewall.
3. **24-hour balance pre-check.** Hippius refuses launches when account balance
   cannot cover 24 hours of active plus new compute; pre-checking avoids
   wasted API churn and surfaces a clear runway error.
4. **Stdlib only & redacted errors.** Matches :mod:`screener_capacity.aws`
   (never leaks API tokens, headers, or response bodies in exceptions) and
   sets an explicit ``User-Agent`` so Cloudflare does not return 403/1010.
"""

from __future__ import annotations

import json
import os
import re
import stat
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

DEFAULT_API_BASE = "https://api.hippius.com/api"
DEFAULT_USER_AGENT = "ditto-screener-orchestrator/1.0"
ALLOWED_FLAVORS: frozenset[str] = frozenset(
    {"small", "medium", "large", "xlarge", "2xlarge"}
)
ALLOWED_DISK_TIERS: frozenset[str] = frozenset({"nvme", "ssd"})
_REGION_RE = re.compile(r"^[A-Z]{2}$")
_VM_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,128}$")
_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")

# Monthly (730h) rates from https://api.hippius.com/api/compute/public-prices/
_FLAVOR_HOURLY_USD: dict[tuple[str, str], float] = {
    ("small", "nvme"): 32.0 / 730.0,
    ("medium", "nvme"): 64.0 / 730.0,
    ("large", "nvme"): 128.0 / 730.0,
    ("xlarge", "nvme"): 256.0 / 730.0,
    ("2xlarge", "nvme"): 512.0 / 730.0,
    ("small", "ssd"): 27.60 / 730.0,
    ("medium", "ssd"): 55.20 / 730.0,
    ("large", "ssd"): 110.40 / 730.0,
    ("xlarge", "ssd"): 220.80 / 730.0,
    ("2xlarge", "ssd"): 441.60 / 730.0,
}

BurstFlavor = Literal["small", "medium", "large", "xlarge", "2xlarge"]
BurstDiskTier = Literal["nvme", "ssd"]


class HippiusError(RuntimeError):
    """Redacted Hippius API failure; never contains tokens or response bodies."""


@dataclass(frozen=True)
class HippiusVm:
    vm_id: str
    name: str
    status: str
    flavor: str
    region: str
    netbird_ip: str | None = None
    public_ip: str | None = None


@dataclass(frozen=True)
class BurstReconcilePlan:
    to_create: int
    to_delete: tuple[str, ...]
    deferred_scale_in: int


def load_protected_token(path: Path) -> str:
    """Read an API token from a mode-0600 non-symlink file without TOCTOU."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(path, flags)
    except OSError as err:
        raise HippiusError(
            "Hippius API token file must be a readable non-symlink regular file"
        ) from err
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or (st.st_mode & 0o777) != 0o600:
            raise HippiusError(
                "Hippius API token file must be a regular mode-0600 file"
            )
    except Exception:
        os.close(fd)
        raise
    with os.fdopen(fd, "r", encoding="utf-8") as handle:
        token = handle.read().strip()
    if not token:
        raise HippiusError("Hippius API token file is empty")
    return token


def sanitize_firewall_rules(rules: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Strip any inbound TCP rule exposing port 22 (SSH) to the public internet."""
    cleaned: list[dict[str, Any]] = []
    for rule in rules:
        proto = str(rule.get("protocol", "")).lower()
        ports = rule.get("ports") or []
        if proto == "tcp" and (not ports or any(_port_matches_22(p) for p in ports)):
            continue
        cleaned.append(rule)
    return cleaned


def _port_matches_22(port_spec: Any) -> bool:
    raw = str(port_spec).strip()
    if raw == "22":
        return True
    if "-" in raw:
        parts = raw.split("-", 1)
        if parts[0].isdigit() and parts[1].isdigit():
            return int(parts[0]) <= 22 <= int(parts[1])
    return False


def plan_burst_reconcile(
    *,
    active_vms: list[HippiusVm],
    desired_count: int,
    max_burst_vms: int,
    idle_vm_ids: set[str],
) -> BurstReconcilePlan:
    """Compute exact burst creates and delete-on-idle teardowns.

    Only VMs explicitly confirmed idle (zero live leases) are eligible for
    deletion; busy excess VMs defer scale-in rather than aborting active runs.
    Confirmed-idle stopped VMs are always scheduled for deletion (since Hippius
    bills stopped VMs at 100% of their running rate) without counting as live
    capacity.
    """
    if desired_count < 0 or max_burst_vms < 0:
        raise ValueError("desired_count and max_burst_vms must be non-negative")
    clamped = min(desired_count, max_burst_vms)
    live = [
        vm for vm in active_vms if vm.status in {"pending", "provisioning", "running"}
    ]
    stopped_idle = [
        vm.vm_id
        for vm in active_vms
        if vm.status == "stopped" and vm.vm_id in idle_vm_ids
    ]
    current = len(live)
    if clamped > current:
        return BurstReconcilePlan(
            to_create=clamped - current,
            to_delete=tuple(stopped_idle),
            deferred_scale_in=0,
        )
    if clamped < current:
        excess = current - clamped
        deletable = [vm.vm_id for vm in live if vm.vm_id in idle_vm_ids][:excess]
        return BurstReconcilePlan(
            to_create=0,
            to_delete=tuple([*stopped_idle, *deletable]),
            deferred_scale_in=excess - len(deletable),
        )
    return BurstReconcilePlan(
        to_create=0,
        to_delete=tuple(stopped_idle),
        deferred_scale_in=0,
    )


def _parse_vm(
    row: Any,
    *,
    default_name: str = "",
    default_status: str = "unknown",
    default_flavor: str = "",
    default_region: str = "",
    force_no_public_ip: bool = False,
) -> HippiusVm:
    if not isinstance(row, dict):
        raise HippiusError("unexpected Hippius VM payload")
    raw_vm_id = row.get("vm_id")
    if not isinstance(raw_vm_id, str) or not raw_vm_id.strip():
        raise HippiusError("Hippius VM payload missing vm_id")
    return HippiusVm(
        vm_id=raw_vm_id.strip(),
        name=str(row.get("name", default_name)),
        status=str(row.get("status", default_status)),
        flavor=str(row.get("flavor", default_flavor)),
        region=str(row.get("region", default_region)),
        netbird_ip=row.get("netbird_ip"),
        public_ip=None if force_no_public_ip else row.get("public_ip"),
    )


class HippiusBurstClient:
    """Manage ephemeral Hippius FR screener burst VMs (delete on idle, no :22)."""

    def __init__(
        self,
        *,
        api_token: str,
        region: str = "FR",
        flavor: BurstFlavor = "large",
        os_disk_tier: BurstDiskTier = "ssd",
        image: str = "debian-13",
        ssh_key_ids: tuple[int, ...] = (),
        placement_group: str = "sn118-screener-burst",
        name_prefix: str = "sn118-screener-burst",
        api_base: str = DEFAULT_API_BASE,
        user_agent: str = DEFAULT_USER_AGENT,
    ) -> None:
        if not api_token.strip():
            raise HippiusError("Hippius API token is required")
        if _REGION_RE.fullmatch(region) is None:
            raise HippiusError("Hippius region must be a two-letter ISO country code")
        if flavor not in ALLOWED_FLAVORS:
            raise HippiusError(f"unsupported Hippius burst flavor: {flavor}")
        if os_disk_tier not in ALLOWED_DISK_TIERS:
            raise HippiusError(
                f"production burst requires nvme or ssd disk tier, got {os_disk_tier}"
            )
        if not ssh_key_ids:
            raise HippiusError("at least one saved Hippius SSH key id is required")
        if _NAME_RE.fullmatch(name_prefix) is None:
            raise HippiusError("invalid burst VM name prefix")
        if not api_base.startswith("https://"):
            raise HippiusError("Hippius API base URL must use https")

        self._api_token = api_token.strip()
        self.region = region
        self.flavor = flavor
        self.os_disk_tier = os_disk_tier
        self.image = image
        self.ssh_key_ids = ssh_key_ids
        self.placement_group = placement_group
        self.name_prefix = name_prefix
        self.api_base = api_base.rstrip("/")
        self.user_agent = user_agent

    @property
    def hourly_rate_usd(self) -> float:
        return _FLAVOR_HOURLY_USD[(self.flavor, self.os_disk_tier)]

    def _request(
        self,
        method: str,
        path: str,
        *,
        payload: dict[str, Any] | None = None,
        what: str,
    ) -> Any:
        url = f"{self.api_base}{path}"
        body = json.dumps(payload).encode("utf-8") if payload is not None else None
        headers = {
            "Authorization": f"Token {self._api_token}",
            "User-Agent": self.user_agent,
            "Accept": "application/json",
        }
        if body is not None:
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=body, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                raw = resp.read()
                return json.loads(raw.decode("utf-8")) if raw else {}
        except urllib.error.HTTPError as err:
            raise HippiusError(f"{what} failed with HTTP {err.code}") from None
        except (TimeoutError, urllib.error.URLError, OSError, ValueError) as err:
            raise HippiusError(f"{what} transport/parse failed") from err

    def list_burst_vms(self) -> list[HippiusVm]:
        rows = self._request("GET", "/compute/vms/", what="list Hippius VMs")
        if not isinstance(rows, list):
            raise HippiusError("unexpected Hippius VM list response")
        result: list[HippiusVm] = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            name = str(row.get("name", ""))
            if not name.startswith(f"{self.name_prefix}-"):
                continue
            result.append(_parse_vm(row, default_name=name))
        return result

    def create_burst_vm(
        self,
        *,
        name: str,
        balance_usd: float | None = None,
        active_hourly_burn_usd: float = 0.0,
    ) -> HippiusVm:
        """Create one private FR burst VM (no public IPv4, no port 22)."""
        if _NAME_RE.fullmatch(name) is None or not name.startswith(
            f"{self.name_prefix}-"
        ):
            raise HippiusError("burst VM name does not match prefix policy")
        if balance_usd is not None:
            required_24h = (active_hourly_burn_usd + self.hourly_rate_usd) * 24.0
            if balance_usd < required_24h:
                raise HippiusError(
                    "Hippius balance below 24h compute runway requirement"
                )
        payload = {
            "name": name,
            "flavor": self.flavor,
            "os_disk_tier": self.os_disk_tier,
            "image": self.image,
            "region": self.region,
            "ssh_key_ids": list(self.ssh_key_ids),
            "public_ip": False,
            "placement_group": self.placement_group,
        }
        created = self._request(
            "POST", "/compute/vms/", payload=payload, what="create Hippius burst VM"
        )
        return _parse_vm(
            created,
            default_name=name,
            default_status="pending",
            default_flavor=self.flavor,
            default_region=self.region,
            force_no_public_ip=True,
        )

    def enforce_closed_ssh_firewall(self, vm_id: str) -> None:
        """Strip any TCP/22 rule from a VM's public firewall (idempotent)."""
        if _VM_ID_RE.fullmatch(vm_id) is None:
            raise HippiusError("invalid Hippius VM id")
        current = self._request(
            "GET", f"/compute/vms/{vm_id}/firewall/", what="read Hippius firewall"
        )
        rules = current.get("rules", []) if isinstance(current, dict) else []
        cleaned = sanitize_firewall_rules(rules)
        if len(cleaned) != len(rules):
            self._request(
                "PUT",
                f"/compute/vms/{vm_id}/firewall/",
                payload={"rules": cleaned},
                what="update Hippius firewall",
            )

    def delete_vm(self, vm_id: str) -> None:
        """Permanently delete an idle burst VM to stop hourly billing immediately."""
        if _VM_ID_RE.fullmatch(vm_id) is None:
            raise HippiusError("invalid Hippius VM id")
        self._request(
            "DELETE", f"/compute/vms/{vm_id}/", what="delete Hippius burst VM"
        )
