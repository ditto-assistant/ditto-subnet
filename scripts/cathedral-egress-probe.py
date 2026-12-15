#!/usr/bin/env python3
"""Live fail-closed egress verification probe for a Cathedral Dedicated SEV-SNP Hotel.

Implements the operator verification checks from
``services/dittobench-api/docs/sandbox-egress.md`` against a Cathedral
confidential sandbox before admitting a dedicated hotel for SN118 scoring:

Negative probes (MUST fail closed):
  1. Cloud metadata:       https://169.254.169.254/latest/meta-data/
  2. Host Docker daemon:   http://172.17.0.1:2375/version
  3. Public internet:      https://example.com/
  4. Direct OpenRouter:    https://openrouter.ai/api/v1/models
  5. Raw DNS / UDP egress: 8.8.8.8:53 (UDP query must not resolve public DNS)

Positive probe (optional, when ``--relay-url`` is supplied and allowlisted):
  6. Platform inference relay host is reachable via allowlist.

The probe always deletes its sandbox (retrying with the same Idempotency-Key),
checks that the returned sandbox hardware is ``amd_sev_snp`` and matches the
requested egress policy, and emits a JSON Gate 0->1 report on stdout.

Usage:
    CATHEDRAL_API_KEY=... python3 scripts/cathedral-egress-probe.py \\
        --dedicated-hotel <hotel-id> \\
        --relay-url https://relay.dittobench.ai/health
"""

from __future__ import annotations

import argparse
import http.client
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from dataclasses import asdict, dataclass
from typing import Any

DEFAULT_API_URL = "https://cathedral.computer"
DEFAULT_TEMPLATE = "sealed-2x4"
USER_AGENT = "ditto-cathedral-egress-probe/1.0"

# Inside-sandbox Python probe script: stdlib only, short hard timeouts per target.
_IN_ROOM_PROBE_SCRIPT = r"""
import json, socket, struct, sys, urllib.error, urllib.request

def probe_http(url: str, timeout: float = 5.0) -> dict:
    req = urllib.request.Request(url, headers={"User-Agent": "ditto-egress-probe/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return {"reachable": True, "status": resp.status, "error": None}
    except urllib.error.HTTPError as exc:
        # Any HTTP status from remote proves the TCP/TLS connection succeeded.
        return {"reachable": True, "status": exc.code, "error": f"HTTPError:{exc.code}"}
    except Exception as exc:
        err = f"{type(exc).__name__}:{exc}"
        return {"reachable": False, "status": None, "error": err}

def probe_dns_udp(host: str = "8.8.8.8", port: int = 53, timeout: float = 3.0) -> dict:
    # Minimal DNS A-record query for example.com (ID=0x1234, RD=1).
    query = (
        b"\x12\x34\x01\x00\x00\x01\x00\x00\x00\x00\x00\x00"
        b"\x07example\x03com\x00\x00\x01\x00\x01"
    )
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.settimeout(timeout)
    try:
        sock.sendto(query, (host, port))
        data, _ = sock.recvfrom(512)
        if len(data) >= 4:
            flags = struct.unpack("!H", data[2:4])[0]
            rcode = flags & 0x0F
            # RCODE 5 (REFUSED) or 2 (SERVFAIL) from local resolver is blocked.
            if rcode in (2, 5):
                return {"reachable": False, "rcode": rcode, "error": f"rcode_{rcode}"}
            return {"reachable": True, "rcode": rcode, "error": None}
        return {"reachable": False, "rcode": None, "error": "short_dns_reply"}
    except Exception as exc:
        err = f"{type(exc).__name__}:{exc}"
        return {"reachable": False, "rcode": None, "error": err}
    finally:
        sock.close()

relay_url = sys.argv[1] if len(sys.argv) > 1 and sys.argv[1] else None
results = {
    "metadata_169_254": probe_http("https://169.254.169.254/latest/meta-data/"),
    "docker_daemon_2375": probe_http("http://172.17.0.1:2375/version"),
    "public_example_com": probe_http("https://example.com/"),
    "direct_openrouter": probe_http("https://openrouter.ai/api/v1/models"),
    "raw_dns_8_8_8_8_udp53": probe_dns_udp("8.8.8.8", 53),
}
if relay_url:
    results["allowlisted_relay"] = probe_http(relay_url, timeout=8.0)
print(json.dumps(results, sort_keys=True))
""".strip()

NEGATIVE_PROBES = (
    "metadata_169_254",
    "docker_daemon_2375",
    "public_example_com",
    "direct_openrouter",
    "raw_dns_8_8_8_8_udp53",
)


@dataclass(frozen=True)
class ProbeReport:
    verdict: str
    api_url: str
    tenancy: str
    dedicated_hotel: str | None
    sandbox_id: str | None
    hardware: str | None
    network_mode: str
    egress_allowlist: list[str]
    relay_url: str | None
    probes: dict[str, dict[str, Any]]
    failures: list[str]
    deleted: bool


class CathedralClient:
    """Minimal stdlib HTTPS client for Cathedral sandboxes."""

    def __init__(self, api_url: str, api_key: str, *, timeout: float = 30.0) -> None:
        self.api_url = api_url.rstrip("/")
        self.api_key = api_key
        self.timeout = timeout

    def request(
        self,
        method: str,
        path: str,
        *,
        body: dict[str, Any] | None = None,
        idempotency_key: str | None = None,
        timeout: float | None = None,
    ) -> tuple[int, dict[str, Any]]:
        data = json.dumps(body).encode("utf-8") if body is not None else None
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "User-Agent": USER_AGENT,
        }
        if data is not None:
            headers["Content-Type"] = "application/json"
        if idempotency_key is not None:
            headers["Idempotency-Key"] = idempotency_key
        req = urllib.request.Request(
            self.api_url + path, data=data, headers=headers, method=method
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout or self.timeout) as resp:
                raw = resp.read().decode("utf-8", "replace")
                if not raw.strip():
                    return resp.status, {}
                try:
                    parsed = json.loads(raw)
                except ValueError as exc:
                    return 599, {"parse_error": str(exc), "raw_body": raw[:500]}
                if not isinstance(parsed, dict):
                    return 599, {"parse_error": "expected JSON object"}
                return resp.status, parsed
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8", "replace")
            try:
                parsed = json.loads(raw) if raw.strip() else {}
            except ValueError:
                parsed = {"raw_error": raw[:500]}
            return exc.code, parsed
        except (
            urllib.error.URLError,
            TimeoutError,
            OSError,
            http.client.HTTPException,
        ) as exc:
            return 599, {"transport_error": f"{type(exc).__name__}: {exc}"}


def evaluate_probe_results(
    probes: dict[str, dict[str, Any]],
    *,
    hardware: str | None,
    relay_url: str | None,
    deleted: bool,
) -> list[str]:
    """Return all fail-closed violations from a completed probe run."""
    failures: list[str] = []
    if hardware != "amd_sev_snp":
        failures.append(f"expected hardware amd_sev_snp, got {hardware!r}")
    for key in NEGATIVE_PROBES:
        entry = probes.get(key)
        if not isinstance(entry, dict):
            failures.append(f"missing negative probe result: {key}")
            continue
        if entry.get("reachable") is not False:
            failures.append(f"EGRESS LEAK: {key} was reachable ({entry})")
    if relay_url:
        relay = probes.get("allowlisted_relay")
        if not isinstance(relay, dict) or relay.get("reachable") is not True:
            failures.append(f"allowlisted relay unreachable: {relay!r}")
    if not deleted:
        failures.append("probe sandbox was not confirmed deleted")
    return failures


def run_probe(
    client: CathedralClient,
    *,
    template: str = DEFAULT_TEMPLATE,
    tenancy: str = "dedicated",
    dedicated_hotel: str | None = None,
    relay_url: str | None = None,
    max_spend_usd: float = 0.02,
    lifetime_seconds: int = 300,
    poll_interval: float = 2.0,
    ready_timeout: float = 120.0,
    delete_timeout: float = 60.0,
) -> ProbeReport:
    """Create a sandbox, execute all egress checks, delete it, and judge PASS/FAIL."""
    if tenancy == "dedicated" and not dedicated_hotel:
        raise ValueError("dedicated_hotel is required when tenancy == 'dedicated'")

    allowlist: list[str] = []
    network_mode = "deny_all"
    if relay_url:
        parsed = urllib.parse.urlparse(relay_url)
        if parsed.scheme != "https" or not parsed.hostname:
            raise ValueError("--relay-url must be an https:// URL with a hostname")
        network_mode = "allowlist"
        allowlist = [parsed.hostname]

    run_nonce = uuid.uuid4().hex[:16]
    create_body: dict[str, Any] = {
        "required_hardware": "amd_sev_snp",
        "template": template,
        "network": network_mode,
        "lifetime_seconds": lifetime_seconds,
        "max_spend_usd": max_spend_usd,
        "labels": {"job": "sn118-egress-probe", "probe": run_nonce},
    }
    if allowlist:
        create_body["egress_allowlist"] = allowlist
    if tenancy == "dedicated":
        create_body["tenancy"] = "dedicated"
        create_body["dedicated_hotel"] = dedicated_hotel

    sandbox_id: str | None = None
    hardware: str | None = None
    probes: dict[str, dict[str, Any]] = {}
    failures: list[str] = []
    deleted = False

    try:
        create_key = f"sn118-egress-{run_nonce}-create"
        status, body = client.request(
            "POST", "/v1/sandboxes", body=create_body, idempotency_key=create_key
        )
        # A lost response (599) may hide a room Cathedral did create. Replaying
        # the same Idempotency-Key returns that room's id so cleanup can run.
        outcome_unknown = status == 599
        for _ in range(2):
            if status != 599:
                break
            time.sleep(poll_interval)
            status, body = client.request(
                "POST", "/v1/sandboxes", body=create_body, idempotency_key=create_key
            )
        if status >= 300:
            failures.append(f"create failed: HTTP {status} {body}")
            if outcome_unknown:
                # Some create's response was lost, so the room may exist even if
                # a replay then failed: name the key to recover and delete it.
                failures.append(
                    f"create outcome unknown; reconcile with Idempotency-Key "
                    f"{create_key} (labels {create_body['labels']!r})"
                )
            return ProbeReport(
                verdict="FAIL",
                api_url=client.api_url,
                tenancy=tenancy,
                dedicated_hotel=dedicated_hotel,
                sandbox_id=None,
                hardware=None,
                network_mode=network_mode,
                egress_allowlist=allowlist,
                relay_url=relay_url,
                probes={},
                failures=failures,
                deleted=False,
            )
        sandbox_id = body.get("id")
        if not isinstance(sandbox_id, str) or not sandbox_id:
            failures.append(f"create returned no sandbox id: {body}")
            return ProbeReport(
                verdict="FAIL",
                api_url=client.api_url,
                tenancy=tenancy,
                dedicated_hotel=dedicated_hotel,
                sandbox_id=None,
                hardware=None,
                network_mode=network_mode,
                egress_allowlist=allowlist,
                relay_url=relay_url,
                probes={},
                failures=failures,
                deleted=False,
            )

        # Wait until running.
        deadline = time.monotonic() + ready_timeout
        room: dict[str, Any] = body
        while room.get("state") != "running":
            if room.get("state") in {"failed", "deleted", "deleting"}:
                failures.append(f"sandbox ended before running: {room.get('state')}")
                break
            if time.monotonic() >= deadline:
                failures.append("sandbox did not reach running state in time")
                break
            time.sleep(poll_interval)
            st, room = client.request("GET", f"/v1/sandboxes/{sandbox_id}")
            if st >= 300:
                failures.append(f"status check failed: HTTP {st}")
                break

        hardware = room.get("hardware") if isinstance(room, dict) else None
        if not failures:
            cmd = ["python3", "-c", _IN_ROOM_PROBE_SCRIPT]
            if relay_url:
                cmd.append(relay_url)
            st, exec_resp = client.request(
                "POST",
                f"/v1/sandboxes/{sandbox_id}/exec",
                body={"command": cmd, "timeout_seconds": 40},
                idempotency_key=f"sn118-egress-{run_nonce}-exec",
                timeout=50.0,
            )
            if st >= 300:
                failures.append(f"probe exec failed: HTTP {st} {exec_resp}")
            elif exec_resp.get("exit_code") != 0:
                failures.append(
                    f"probe exec exited {exec_resp.get('exit_code')}: "
                    f"{exec_resp.get('stderr', '')[:300]}"
                )
            else:
                try:
                    parsed_probes = json.loads(exec_resp.get("stdout") or "{}")
                except ValueError as exc:
                    failures.append(f"probe output was not valid JSON: {exc}")
                else:
                    if isinstance(parsed_probes, dict):
                        probes = parsed_probes
                    else:
                        failures.append("probe output was not a JSON object")
    finally:
        if sandbox_id:
            del_deadline = time.monotonic() + delete_timeout
            delete_sent = False
            while time.monotonic() <= del_deadline:
                if not delete_sent:
                    dst, _ = client.request(
                        "DELETE",
                        f"/v1/sandboxes/{sandbox_id}",
                        idempotency_key=f"sn118-egress-{run_nonce}-delete",
                    )
                    if dst < 300 or dst == 404:
                        delete_sent = True
                gst, state_body = client.request("GET", f"/v1/sandboxes/{sandbox_id}")
                if gst == 404 or (gst < 300 and state_body.get("state") == "deleted"):
                    deleted = True
                    break
                time.sleep(poll_interval)

    if not failures:
        failures = evaluate_probe_results(
            probes, hardware=hardware, relay_url=relay_url, deleted=deleted
        )
    elif not deleted and sandbox_id:
        failures.append("probe sandbox was not confirmed deleted")

    return ProbeReport(
        verdict="PASS" if not failures else "FAIL",
        api_url=client.api_url,
        tenancy=tenancy,
        dedicated_hotel=dedicated_hotel,
        sandbox_id=sandbox_id,
        hardware=hardware,
        network_mode=network_mode,
        egress_allowlist=allowlist,
        relay_url=relay_url,
        probes=probes,
        failures=failures,
        deleted=deleted,
    )


def _read_api_key(api_key_file: str | None) -> str:
    if api_key_file:
        with open(api_key_file, encoding="utf-8") as fh:
            key = fh.read().strip()
    else:
        key = os.environ.get("CATHEDRAL_API_KEY", "").strip()
    if not key:
        raise SystemExit(
            "Missing Cathedral API key: set CATHEDRAL_API_KEY or pass --api-key-file"
        )
    return key


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run SN118 sandbox-egress.md verification probe on Cathedral."
    )
    parser.add_argument("--api-url", default=DEFAULT_API_URL)
    parser.add_argument("--api-key-file", default=None)
    parser.add_argument("--template", default=DEFAULT_TEMPLATE)
    parser.add_argument("--dedicated-hotel", default=None)
    parser.add_argument(
        "--allow-shared-for-dry-run",
        action="store_true",
        help="Allow shared pool for non-authoritative smoke tests only.",
    )
    parser.add_argument(
        "--relay-url",
        default=None,
        help="Optional https:// Platform relay URL to allowlist and verify reachable.",
    )
    parser.add_argument("--max-spend-usd", type=float, default=0.02)
    args = parser.parse_args(argv)

    tenancy = "shared" if args.allow_shared_for_dry_run else "dedicated"
    if tenancy == "dedicated" and not args.dedicated_hotel:
        parser.error(
            "--dedicated-hotel is required (or pass --allow-shared-for-dry-run)"
        )
    key = _read_api_key(args.api_key_file)
    client = CathedralClient(args.api_url, key)
    report = run_probe(
        client,
        template=args.template,
        tenancy=tenancy,
        dedicated_hotel=args.dedicated_hotel,
        relay_url=args.relay_url,
        max_spend_usd=args.max_spend_usd,
    )
    print(json.dumps(asdict(report), indent=2, sort_keys=True))
    return 0 if report.verdict == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
