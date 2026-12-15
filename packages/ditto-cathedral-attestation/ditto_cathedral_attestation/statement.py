"""Lease and statement schemas: what Platform leases and what the room returns.

No floats anywhere: scores are integer micros, cost integer nano-USD, times
integer milliseconds (or unix seconds on the lease). Both sides encode with
``canonical_json``.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, fields
from typing import Any, Final

from .canonical import canonical_json, is_lower_hex, sha256_hex
from .errors import VerificationError

LEASE_SCHEMA: Final = "ditto.sn118.cathedral_eval_lease.v1"
STATEMENT_SCHEMA: Final = "ditto.sn118.cathedral_eval_statement.v1"
BUNDLE_SCHEMA: Final = "ditto.sn118.cathedral_eval_bundle.v1"


@dataclass(frozen=True)
class LeasePublic:
    """The public part of a Cathedral eval lease, as Platform records it.

    The room receives this plus private fields (the relay grant) in
    ``lease.json``; validators only ever see this part, read from Platform.
    """

    lease_id: str
    nonce_hex: str
    agent_id: str
    miner_hotkey: str
    screened_image_sha256: str
    bench_version: int
    seed: int
    seed_scope: str
    dataset_sha256: str | None
    dueling_season_id: str | None
    dueling_slice_sha256: str | None
    generator_round_id: str | None
    replicate: int
    issued_at: int
    deadline: int
    runner_policy_digest: str
    weight_eligible: bool

    def to_json(self) -> dict[str, Any]:
        return {"schema": LEASE_SCHEMA, **asdict(self)}

    @classmethod
    def from_json(cls, raw: Mapping[str, Any]) -> LeasePublic:
        if raw.get("schema", LEASE_SCHEMA) != LEASE_SCHEMA:
            raise VerificationError("lease_mismatch", "unknown lease schema")
        try:
            lease = cls(**{f.name: raw[f.name] for f in fields(cls)})
        except (KeyError, TypeError) as exc:
            raise VerificationError("lease_mismatch", f"bad lease: {exc}") from exc
        if not is_lower_hex(lease.nonce_hex):
            raise VerificationError("lease_mismatch", "nonce must be 32 bytes hex")
        return lease


# Fields of the statement that must equal the lease, by statement key.
LEASE_BOUND_FIELDS: Final[Mapping[str, str]] = {
    "lease_id": "lease_id",
    "lease_nonce_hex": "nonce_hex",
    "agent_id": "agent_id",
    "miner_hotkey": "miner_hotkey",
    "screened_image_sha256": "screened_image_sha256",
    "bench_version": "bench_version",
    "seed": "seed",
    "seed_scope": "seed_scope",
    "dueling_season_id": "dueling_season_id",
    "dueling_slice_sha256": "dueling_slice_sha256",
    "generator_round_id": "generator_round_id",
    "replicate": "replicate",
    "runner_policy_digest": "runner_policy_digest",
}

_INT_FIELDS: Final = (
    "bench_version",
    "seed",
    "replicate",
    "n_cases",
    "composite_micros",
    "composite_stderr_micros",
    "tool_mean_micros",
    "memory_mean_micros",
    "cost_nano_usd",
    "prompt_tokens",
    "completion_tokens",
    "requests",
    "wall_ms",
    "p50_case_ms",
    "p95_case_ms",
    "started_at_ms",
    "finished_at_ms",
)
_HASH_FIELDS: Final = (
    "lease_nonce_hex",
    "lease_bundle_sha256",
    "screened_image_sha256",
    "runner_policy_digest",
    "per_case_sha256",
    "dataset_sha256",
)
_STR_FIELDS: Final = (
    "lease_id",
    "agent_id",
    "miner_hotkey",
    "seed_scope",
    "scorer_image",
    "scorer_revision",
)
_OPTIONAL_FIELDS: Final = (
    "dueling_season_id",
    "dueling_slice_sha256",
    "generator_round_id",
    "relay_receipt_set_sha256",
    "egress_policy_sha256",
    "score_report_sha256",
    "transcript_sha256",
    "base_evidence_sha256",
    "run_id",
)


def parse_statement(raw: bytes) -> dict[str, Any]:
    """Parse and type-check statement bytes. Bytes must be canonical."""
    try:
        obj = json.loads(raw)
    except (ValueError, UnicodeDecodeError) as exc:
        raise VerificationError("statement_malformed", "not JSON") from exc
    if not isinstance(obj, dict) or obj.get("schema") != STATEMENT_SCHEMA:
        raise VerificationError("statement_malformed", "wrong schema")
    if canonical_json(obj) != raw:
        raise VerificationError("statement_malformed", "not canonical JSON")
    for key in _INT_FIELDS:
        if type(obj.get(key)) is not int:
            raise VerificationError("statement_malformed", f"{key} must be int")
    for key in _HASH_FIELDS:
        if not is_lower_hex(obj.get(key)):
            raise VerificationError("statement_malformed", f"{key} must be sha256")
    for key in _STR_FIELDS:
        if not isinstance(obj.get(key), str) or not obj[key]:
            raise VerificationError("statement_malformed", f"{key} must be text")
    for key in _OPTIONAL_FIELDS:
        if obj.get(key) is not None and not isinstance(obj[key], str):
            raise VerificationError("statement_malformed", f"{key} must be text")
    if obj["n_cases"] <= 0:
        raise VerificationError("statement_malformed", "n_cases must be positive")
    return obj


def per_case_lines(raw: bytes) -> list[dict[str, Any]]:
    """Parse ``per_case.jsonl``: one canonical JSON object per line."""
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    if not raw.endswith(b"\n"):
        raise VerificationError("per_case_mismatch", "missing final newline")
    for line in raw.split(b"\n")[:-1]:
        try:
            obj = json.loads(line)
        except ValueError as exc:
            raise VerificationError("per_case_mismatch", "line not JSON") from exc
        if not isinstance(obj, dict) or canonical_json(obj) != line:
            raise VerificationError("per_case_mismatch", "line not canonical")
        case_id = obj.get("case_id")
        if not isinstance(case_id, str) or case_id in seen:
            raise VerificationError("per_case_mismatch", "case_id missing or repeated")
        if type(obj.get("score_micros")) is not int:
            raise VerificationError("per_case_mismatch", "score_micros must be int")
        seen.add(case_id)
        out.append(obj)
    return out


def encode_statement(obj: Mapping[str, Any]) -> bytes:
    return canonical_json({**obj, "schema": STATEMENT_SCHEMA})


def encode_per_case(lines: Sequence[Mapping[str, Any]]) -> bytes:
    return b"".join(canonical_json(dict(line)) + b"\n" for line in lines)


def bundle_sha256(bundle: Mapping[str, Any]) -> str:
    return sha256_hex(canonical_json(bundle))
