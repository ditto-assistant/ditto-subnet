"""The runner policy: everything a verifier pins, and the canonical room command.

A policy is released with the validator and Platform (never fetched at verify
time). Its digest is carried on every lease, so a bundle is always checked
against the exact policy it ran under, and a policy change is a release.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Final

from .canonical import canonical_json, command_sha256, is_lower_hex, sha256_hex
from .errors import VerificationError
from .snp import AMD_GENOA_ARK_SHA256, GENOA_TCB_FLOOR, TcbVersion

POLICY_SCHEMA: Final = "ditto.sn118.cathedral_runner_policy.v1"

LEASE_PATH: Final = "/work/in/lease.json"
STATEMENT_PATH: Final = "/work/out/statement.json"
PER_CASE_PATH: Final = "/work/out/per_case.jsonl"

_ENV_PREFIX: Final = (
    "/usr/bin/env",
    "-i",
    "PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
    "HOME=/root",
    "/bin/sh",
    "-c",
)

# The sandbox egress boundary, run as root in the room before any image starts.
# It is the validator Compose stack's policy (``ensure_sandbox_network`` in
# ``scripts/sandbox-docker-entrypoint.sh``; a ditto test keeps the iptables
# rules equal): miner containers on ``ditto-sandbox0`` or a per-run ``dtj*``
# bridge reach only the local broker (11436) and the OpenRouter shim (11437);
# everything else is rejected. It lives in the hashed command, not in an image,
# so a verifier sees the exact firewall that ran. Any failure exits 93 and the
# room writes no statement. The room is fresh, so no rule needs replacing.
ROOM_EGRESS_SCRIPT: Final = """mkdir -p /var/lib/dittobench-openrouter-shim /var/lib/dittobench-private-artifacts
chown 65532:65532 /var/lib/dittobench-openrouter-shim /var/lib/dittobench-private-artifacts
chmod 0755 /var/lib/dittobench-openrouter-shim; chmod 0700 /var/lib/dittobench-private-artifacts
docker network create --driver bridge --opt com.docker.network.bridge.name=ditto-sandbox0 --opt com.docker.network.bridge.enable_icc=false ditto-sandbox >/dev/null || exit 93
[ "$(docker network inspect --format '{{.Driver}}/{{index .Options "com.docker.network.bridge.name"}}' ditto-sandbox)" = bridge/ditto-sandbox0 ] || { echo 'unsafe ditto-sandbox network' >&2; exit 93; }
{
iptables -N DITTO-SANDBOX-EGRESS
iptables -A DITTO-SANDBOX-EGRESS -m conntrack --ctstate ESTABLISHED,RELATED -j ACCEPT
iptables -A DITTO-SANDBOX-EGRESS -m addrtype --dst-type LOCAL -p tcp --dport 11436 -j ACCEPT
iptables -A DITTO-SANDBOX-EGRESS -m addrtype --dst-type LOCAL -p tcp --dport 11437 -j ACCEPT
iptables -A DITTO-SANDBOX-EGRESS -m limit --limit 12/min --limit-burst 20 -j LOG --log-prefix 'ditto-sandbox-deny ' --log-level warning
iptables -A DITTO-SANDBOX-EGRESS -p tcp -j REJECT --reject-with tcp-reset
iptables -A DITTO-SANDBOX-EGRESS -j REJECT --reject-with icmp-port-unreachable
iptables -I DOCKER-USER 1 -i ditto-sandbox0 -j DITTO-SANDBOX-EGRESS
iptables -I INPUT 1 -i ditto-sandbox0 -j DITTO-SANDBOX-EGRESS
iptables -I DOCKER-USER 1 -i 'dtj+' -j DITTO-SANDBOX-EGRESS
iptables -I INPUT 1 -i 'dtj+' -j DITTO-SANDBOX-EGRESS
iptables -t nat -N DITTO-OPENROUTER-SHIM
iptables -t nat -A DITTO-OPENROUTER-SHIM -m addrtype --dst-type LOCAL -p tcp --dport 443 -j REDIRECT --to-ports 11437
iptables -t nat -I PREROUTING 1 -i ditto-sandbox0 -j DITTO-OPENROUTER-SHIM
iptables -t nat -I PREROUTING 1 -i 'dtj+' -j DITTO-OPENROUTER-SHIM
} || { echo 'sandbox egress policy failed' >&2; exit 93; }
"""

# The script is fixed per policy: only the two pinned image references (and the
# fixed paths and egress block) are substituted for the ``@NAME@``
# placeholders. Validators recompute its hash, so any other command run in the
# room fails ``command_mismatch``. The runner image carries the validator's
# own scoring driver (``ditto.validator.cathedral_room``), so a Cathedral run
# and a validator run share one code path. The runner gets the room's Docker
# socket (to start the scorer) and the host network (to reach it on
# 127.0.0.1); it needs neither ``--privileged`` nor the host PID namespace.
# The validator image has no entrypoint and keeps its locked environment in
# ``/app/.venv``, so the driver runs with that interpreter by absolute path.
_ROOM_SCRIPT_TEMPLATE: Final = """set -eu
IN=/work/in; OUT=/work/out; rm -rf "$OUT"; mkdir -p "$OUT"
export DOCKER_HOST=unix:///var/run/docker.sock
i=0; until docker info >/dev/null 2>&1; do i=$((i+1)); [ $i -gt 180 ] && { echo 'docker daemon not ready' >&2; exit 90; }; sleep 1; done
@EGRESS@docker pull -q @RUNNER_IMAGE@ >/dev/null
docker pull -q @SCORER_IMAGE@ >/dev/null
docker run --rm --network host \\
  -v /var/run/docker.sock:/var/run/docker.sock \\
  -v "$IN":/work/in:ro -v "$OUT":/work/out \\
  -e DITTO_CATHEDRAL_SCORER_IMAGE=@SCORER_IMAGE@ \\
  -e DITTO_CATHEDRAL_RUNNER_IMAGE=@RUNNER_IMAGE@ \\
  @RUNNER_IMAGE@ /app/.venv/bin/python -m ditto.validator.cathedral_room @LEASE_PATH@ "$OUT"
test -s @STATEMENT_PATH@
test -f @PER_CASE_PATH@
"""


def egress_policy_sha256() -> str:
    """SHA-256 of the sandbox egress block the room command runs."""
    return sha256_hex(ROOM_EGRESS_SCRIPT.encode("ascii"))


def _check_image_ref(ref: str, name: str) -> None:
    repo, sep, digest = ref.partition("@sha256:")
    if not sep or not repo or not is_lower_hex(digest):
        raise ValueError(f"{name} must be pinned as repo@sha256:<64 hex>")
    if any(c.isspace() or c in "'\"$`\\;&|" for c in ref):
        raise ValueError(f"{name} contains shell metacharacters")


@dataclass(frozen=True)
class RunnerPolicy:
    room_image_digest: str
    runner_image: str
    scorer_image: str
    allowed_measurements: frozenset[str]
    require_dedicated: bool = True
    pinned_ark_sha256: str = AMD_GENOA_ARK_SHA256
    tcb_floor: TcbVersion = GENOA_TCB_FLOOR
    receipt_skew_seconds: int = 300
    template: str = "sealed-8x16"
    extra: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        digest = self.room_image_digest.removeprefix("sha256:")
        if not is_lower_hex(digest):
            raise ValueError("room_image_digest must be sha256:<64 hex>")
        _check_image_ref(self.runner_image, "runner_image")
        _check_image_ref(self.scorer_image, "scorer_image")
        for m in self.allowed_measurements:
            if not is_lower_hex(m, 96):
                raise ValueError("measurements are 48-byte lowercase hex")

    def room_command(self) -> list[str]:
        script = _ROOM_SCRIPT_TEMPLATE
        for key, value in (
            ("@EGRESS@", ROOM_EGRESS_SCRIPT),
            ("@RUNNER_IMAGE@", self.runner_image),
            ("@SCORER_IMAGE@", self.scorer_image),
            ("@LEASE_PATH@", LEASE_PATH),
            ("@STATEMENT_PATH@", STATEMENT_PATH),
            ("@PER_CASE_PATH@", PER_CASE_PATH),
        ):
            script = script.replace(key, value)
        return [*_ENV_PREFIX, script]

    def room_command_sha256(self) -> str:
        return command_sha256(self.room_command())

    def to_json(self) -> dict[str, Any]:
        tcb_floor = [
            self.tcb_floor.boot_loader,
            self.tcb_floor.tee,
            self.tcb_floor.snp,
            self.tcb_floor.microcode,
        ]
        if self.tcb_floor.fmc != 0:
            tcb_floor.append(self.tcb_floor.fmc)
        return {
            "schema": POLICY_SCHEMA,
            "room_image_digest": self.room_image_digest,
            "runner_image": self.runner_image,
            "scorer_image": self.scorer_image,
            "allowed_measurements": sorted(self.allowed_measurements),
            "require_dedicated": self.require_dedicated,
            "pinned_ark_sha256": self.pinned_ark_sha256,
            "tcb_floor": tcb_floor,
            "receipt_skew_seconds": self.receipt_skew_seconds,
            "template": self.template,
            "room_command_sha256": self.room_command_sha256(),
            "extra": dict(self.extra),
        }

    def digest(self) -> str:
        return sha256_hex(canonical_json(self.to_json()))

    @classmethod
    def from_json(cls, raw: Mapping[str, Any]) -> RunnerPolicy:
        if raw.get("schema") != POLICY_SCHEMA:
            raise VerificationError("policy_mismatch", "unknown policy schema")
        try:
            floor_parts = [int(x) for x in raw["tcb_floor"]]
            if len(floor_parts) == 4:
                bl, tee, snp, ucode = floor_parts
                fmc = 0
            elif len(floor_parts) == 5:
                bl, tee, snp, ucode, fmc = floor_parts
            else:
                raise ValueError("tcb_floor must have 4 or 5 elements")
            policy = cls(
                room_image_digest=str(raw["room_image_digest"]),
                runner_image=str(raw["runner_image"]),
                scorer_image=str(raw["scorer_image"]),
                allowed_measurements=frozenset(
                    str(m) for m in raw["allowed_measurements"]
                ),
                require_dedicated=bool(raw["require_dedicated"]),
                pinned_ark_sha256=str(raw["pinned_ark_sha256"]),
                tcb_floor=TcbVersion(bl, tee, snp, ucode, fmc=fmc),
                receipt_skew_seconds=int(raw["receipt_skew_seconds"]),
                template=str(raw["template"]),
                extra=dict(raw.get("extra") or {}),
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise VerificationError("policy_mismatch", f"bad policy: {exc}") from exc
        claimed = raw.get("room_command_sha256")
        if claimed is not None and claimed != policy.room_command_sha256():
            raise VerificationError(
                "policy_mismatch", "policy names a different room command"
            )
        return policy
