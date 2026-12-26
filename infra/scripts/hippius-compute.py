#!/usr/bin/env python3
"""Operator CLI for provisioning and auditing Hippius FR SN118 worker VMs.

Enforces SN118 Hippius compute guardrails:
  - Fixed FR region (only Hippius region with automatic failover pairs)
  - Role-specific sizing:
      * generator-scorer : large / ssd   (4 vCPU, 16 GB, 160 GB)
      * validator-prod   : xlarge / nvme (8 vCPU, 32 GB, 320 GB)
      * screener-burst   : large / ssd   (4 vCPU, 16 GB, 160 GB, delete-on-idle)
  - Private-only by default (public_ip=False); port 22 is NEVER opened to the
    public internet. Connect over NetBird/Tailscale with pinned SSH host keys.
  - Delete-only teardown (never stops VMs, because stopped Hippius VMs bill 100%).
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any

API_BASE = "https://api.hippius.com/api"
USER_AGENT = "ditto-infra-hippius-compute/1.0"


@dataclass(frozen=True)
class WorkerProfile:
    role: str
    flavor: str
    os_disk_tier: str
    image: str
    region: str
    placement_group: str
    public_ip: bool = False


PROFILES: dict[str, WorkerProfile] = {
    "generator-scorer": WorkerProfile(
        role="generator-scorer",
        flavor="large",
        os_disk_tier="ssd",
        image="debian-13",
        region="FR",
        placement_group="sn118-generator-scorer",
    ),
    "validator-prod": WorkerProfile(
        role="validator-prod",
        flavor="xlarge",
        os_disk_tier="nvme",
        image="debian-13",
        region="FR",
        placement_group="sn118-validator-prod",
    ),
    "screener-burst": WorkerProfile(
        role="screener-burst",
        flavor="large",
        os_disk_tier="ssd",
        image="debian-13",
        region="FR",
        placement_group="sn118-screener-burst",
    ),
}


def build_create_payload(
    *, profile_name: str, name: str, ssh_key_ids: list[int]
) -> dict[str, Any]:
    if profile_name not in PROFILES:
        raise ValueError(f"unknown profile {profile_name!r}")
    if not ssh_key_ids:
        raise ValueError("at least one --ssh-key-id is required")
    profile = PROFILES[profile_name]
    return {
        "name": name,
        "flavor": profile.flavor,
        "os_disk_tier": profile.os_disk_tier,
        "image": profile.image,
        "region": profile.region,
        "ssh_key_ids": ssh_key_ids,
        "public_ip": profile.public_ip,
        "placement_group": profile.placement_group,
    }


def _api_request(
    method: str, path: str, *, token: str, payload: dict[str, Any] | None = None
) -> Any:
    body = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {
        "Authorization": f"Token {token}",
        "User-Agent": USER_AGENT,
        "Accept": "application/json",
    }
    if body is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(
        f"{API_BASE}{path}", data=body, headers=headers, method=method
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            raw = resp.read()
            return json.loads(raw.decode("utf-8")) if raw else {}
    except urllib.error.HTTPError as err:
        raise SystemExit(
            f"ERROR: Hippius API {method} {path} returned HTTP {err.code}"
        ) from None
    except (TimeoutError, urllib.error.URLError, OSError, ValueError) as err:
        raise SystemExit(
            f"ERROR: Hippius API {method} {path} transport/parse failed "
            f"({type(err).__name__})"
        ) from None


def _require_token() -> str:
    token = os.environ.get("HIPPIUS_API_TOKEN", "").strip()
    if not token:
        raise SystemExit(
            "ERROR: export HIPPIUS_API_TOKEN before running live API calls"
        )
    return token


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_create = sub.add_parser("create", help="Plan or create a Hippius FR worker VM")
    p_create.add_argument("--profile", choices=sorted(PROFILES), required=True)
    p_create.add_argument("--name", required=True)
    p_create.add_argument("--ssh-key-id", type=int, action="append", required=True)
    p_create.add_argument(
        "--apply",
        action="store_true",
        help="Send POST /api/compute/vms/ (default prints dry-run payload).",
    )

    p_inspect = sub.add_parser(
        "inspect", help="Inspect VM status and SEV-SNP attestation"
    )
    p_inspect.add_argument("--vm-id", required=True)

    p_delete = sub.add_parser(
        "delete", help="Permanently delete a VM to stop billing (never stop)"
    )
    p_delete.add_argument("--vm-id", required=True)
    p_delete.add_argument(
        "--confirm", required=True, help="Repeat exact --vm-id to delete"
    )

    args = parser.parse_args(argv)
    if args.cmd == "create":
        payload = build_create_payload(
            profile_name=args.profile,
            name=args.name,
            ssh_key_ids=args.ssh_key_id,
        )
        if not args.apply:
            print(json.dumps({"dry_run": True, "payload": payload}, indent=2))
            return 0
        resp = _api_request(
            "POST", "/compute/vms/", token=_require_token(), payload=payload
        )
        print(json.dumps(resp, indent=2))
        return 0

    if args.cmd == "inspect":
        token = _require_token()
        vm = _api_request("GET", f"/compute/vms/{args.vm_id}/", token=token)
        att = _api_request(
            "GET", f"/compute/vms/{args.vm_id}/attestation/", token=token
        )
        print(
            json.dumps(
                {
                    "vm_id": vm.get("vm_id"),
                    "name": vm.get("name"),
                    "status": vm.get("status"),
                    "power_state": vm.get("power_state"),
                    "region": vm.get("region"),
                    "netbird_ip": vm.get("netbird_ip"),
                    "public_ip": vm.get("public_ip"),
                    "attestation_verdict": att.get("verdict"),
                    "attestation_state": att.get("attestation_state"),
                },
                indent=2,
            )
        )
        return 0

    if args.cmd == "delete":
        if args.confirm != args.vm_id:
            raise SystemExit("ERROR: --confirm must match --vm-id exactly")
        _api_request("DELETE", f"/compute/vms/{args.vm_id}/", token=_require_token())
        print(json.dumps({"deleted": args.vm_id}))
        return 0

    return 1


if __name__ == "__main__":
    sys.exit(main())
