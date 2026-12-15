"""Offline verification of a Cathedral eval bundle (design §4, steps 1-9).

``verify_bundle`` either returns a ``Verdict`` or raises ``VerificationError``
with a stable code. It performs no I/O: Platform, validators and the worker
pass in the bundle, the Platform lease record, the pinned policy and a clock.
"""

from __future__ import annotations

import base64
import binascii
import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Final
from urllib.parse import parse_qs, urlsplit

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric import ed25519

from .canonical import canonical_json, sha256_hex
from .errors import VerificationError
from .policy import LEASE_PATH, PER_CASE_PATH, STATEMENT_PATH, RunnerPolicy
from .snp import (
    load_evidence_certificates,
    parse_report,
    verify_chain_and_report,
    verify_posture,
)
from .statement import (
    BUNDLE_SCHEMA,
    LEASE_BOUND_FIELDS,
    LeasePublic,
    parse_statement,
    per_case_lines,
)

BINDING_SCHEMA: Final = "cathedral_sealed_hotel_binding_v1"
RECEIPT_SCHEMA: Final = "cathedral_sealed_hotel_receipt_v1"


@dataclass(frozen=True)
class Verdict:
    statement: Mapping[str, Any]
    per_case: Sequence[Mapping[str, Any]]
    hotel: str
    room_id: str
    sandbox_id: str
    measurement: str
    tenancy: str
    receipt_count: int
    room_created_at: int
    room_deleted_at: int


@dataclass(frozen=True)
class _Receipt:
    statement: Mapping[str, Any]
    sha256: str


def _b64(value: object, what: str) -> bytes:
    if not isinstance(value, str):
        raise VerificationError("bundle_malformed", f"{what} missing")
    try:
        return base64.b64decode(value, validate=True)
    except (ValueError, binascii.Error) as exc:
        raise VerificationError("bundle_malformed", f"{what} not base64") from exc


def _mapping(value: object, code: str, what: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise VerificationError(code, f"{what} missing")
    return value


def _target_path(target: object) -> str | None:
    if not isinstance(target, str):
        return None
    _method, _, url = target.partition(" ")
    values = parse_qs(urlsplit(url).query).get("path")
    return values[0] if values and len(values) == 1 else None


def _guest_receipts(
    evidence: Mapping[str, Any], binding_sha: str, receipt_key: bytes
) -> list[_Receipt]:
    guest = _mapping(
        evidence.get("guest_receipts"), "guest_receipts_incomplete", "guest"
    )
    if guest.get("capture") != "full":
        raise VerificationError("guest_receipts_incomplete", "capture is not full")
    entries = guest.get("receipts")
    if not isinstance(entries, list) or not entries:
        raise VerificationError("guest_receipts_incomplete", "no receipts")
    try:
        key = ed25519.Ed25519PublicKey.from_public_bytes(receipt_key)
    except ValueError as exc:
        raise VerificationError("binding_mismatch", "bad receipt key") from exc
    out: list[_Receipt] = []
    previous: str | None = None
    for seq, entry in enumerate(entries, start=1):
        entry = _mapping(entry, "guest_receipts_incomplete", "receipt")
        try:
            parsed = json.loads(_b64(entry.get("hotel_receipt_b64"), "receipt"))
        except ValueError as exc:
            raise VerificationError(
                "guest_receipts_incomplete", "receipt JSON"
            ) from exc
        wrapped = _mapping(parsed, "guest_receipts_incomplete", "receipt")
        stmt = _mapping(
            wrapped.get("statement"), "guest_receipts_incomplete", "statement"
        )
        body = canonical_json(stmt)
        digest = sha256_hex(body)
        if wrapped.get("receipt_sha256") != digest:
            raise VerificationError(
                "guest_receipt_signature_invalid", f"receipt {seq} hash"
            )
        try:
            key.verify(_b64(wrapped.get("signature_b64"), "signature"), body)
        except InvalidSignature as exc:
            raise VerificationError(
                "guest_receipt_signature_invalid", f"receipt {seq} signature"
            ) from exc
        if stmt.get("schema") != RECEIPT_SCHEMA or stmt.get("binding_sha256") != (
            binding_sha
        ):
            raise VerificationError(
                "guest_receipt_signature_invalid", f"receipt {seq} binding"
            )
        if (
            stmt.get("room_sequence") != seq
            or stmt.get("room_previous_receipt_sha256") != previous
        ):
            raise VerificationError("guest_receipt_gap", f"receipt {seq} out of order")
        previous = digest
        out.append(_Receipt(stmt, digest))
    return out


def _check_shape(
    receipts: list[_Receipt],
    policy: RunnerPolicy,
    *,
    lease_bundle_sha: str,
    statement_sha: str,
    per_case_sha: str,
) -> None:
    actions = [r.statement.get("action") for r in receipts]
    sandbox_ids = {r.statement.get("sandbox_id") for r in receipts}
    if len(sandbox_ids) != 1:
        raise VerificationError("receipt_shape_rejected", "receipts span rooms")
    # create, file_put, exec, file_get x2, delete x1..2 (a retried delete).
    expected = ["create", "file_put", "exec", "file_get", "file_get"]
    tail = actions[len(expected) :]
    if actions[: len(expected)] != expected or not tail or set(tail) != {"delete"}:
        raise VerificationError("receipt_shape_rejected", f"actions {actions}")
    if len(tail) > 2:
        raise VerificationError("receipt_shape_rejected", "too many deletes")
    create, put, run, get_a, get_b = (r.statement for r in receipts[:5])
    want_image = "sha256:" + policy.room_image_digest.removeprefix("sha256:")
    if create.get("image_digest") != want_image:
        raise VerificationError(
            "room_image_not_allowed", str(create.get("image_digest"))
        )
    if _target_path(put.get("target")) != LEASE_PATH:
        raise VerificationError("receipt_shape_rejected", "file_put path")
    if put.get("customer_request_sha256") != lease_bundle_sha:
        raise VerificationError("lease_mismatch", "lease bundle hash")
    if run.get("command_sha256") != policy.room_command_sha256():
        raise VerificationError("command_mismatch", str(run.get("command_sha256")))
    gets = {
        _target_path(get_a.get("target")): get_a,
        _target_path(get_b.get("target")): get_b,
    }
    if set(gets) != {STATEMENT_PATH, PER_CASE_PATH}:
        raise VerificationError("receipt_shape_rejected", "file_get paths")
    if gets[STATEMENT_PATH].get("result_sha256") != statement_sha:
        raise VerificationError("output_hash_mismatch", "statement bytes")
    if gets[PER_CASE_PATH].get("result_sha256") != per_case_sha:
        raise VerificationError("output_hash_mismatch", "per-case bytes")
    for r in receipts[1:5]:
        if r.statement.get("status") != 200:
            raise VerificationError("receipt_shape_rejected", "non-200 room action")
    final = receipts[-1].statement.get("status")
    if type(final) is not int or not 200 <= final < 300:
        raise VerificationError("receipt_shape_rejected", "final delete failed")


def verify_bundle(
    bundle: Mapping[str, Any],
    lease: LeasePublic,
    policy: RunnerPolicy,
    *,
    now: datetime | None = None,
    nonce_seen: Callable[[str], bool] | None = None,
) -> Verdict:
    """Verify ``bundle`` for ``lease`` under ``policy``. Raises on any failure."""
    check_at = now or datetime.now(UTC)
    if bundle.get("schema") != BUNDLE_SCHEMA:
        raise VerificationError("bundle_malformed", "unknown bundle schema")
    statement_raw = _b64(bundle.get("statement_b64"), "statement")
    per_case_raw = _b64(bundle.get("per_case_b64"), "per_case")
    evidence = _mapping(bundle.get("evidence"), "bundle_malformed", "evidence")
    if lease.runner_policy_digest != policy.digest():
        raise VerificationError("policy_mismatch", "lease ran under another policy")

    # Steps 1-3: AMD chain, posture, measurement.
    attestation = _mapping(
        evidence.get("attestation"), "amd_chain_invalid", "attestation"
    )
    report = parse_report(_b64(attestation.get("report_b64"), "report"))
    certs = load_evidence_certificates(
        _mapping(evidence.get("amd"), "amd_chain_invalid", "amd")
    )
    verify_chain_and_report(
        report, certs, pinned_ark_sha256=policy.pinned_ark_sha256, now=check_at
    )
    verify_posture(report, tcb_floor=policy.tcb_floor)
    measurement = report.measurement.hex()
    if measurement not in policy.allowed_measurements:
        raise VerificationError("measurement_not_allowed", measurement)

    # Step 4: REPORT_DATA binds the hotel binding, which names the receipt key.
    binding = _mapping(attestation.get("binding"), "binding_mismatch", "binding")
    binding_sha = sha256_hex(canonical_json(binding))
    if report.report_data[:32].hex() != binding_sha:
        raise VerificationError("binding_mismatch", "REPORT_DATA != sha256(binding)")
    if binding.get("schema") != BINDING_SCHEMA:
        raise VerificationError("binding_mismatch", "binding schema")
    if binding.get("measurement") != measurement:
        raise VerificationError("binding_mismatch", "binding names another measurement")
    tenancy = str(binding.get("tenancy"))
    if (policy.require_dedicated or lease.weight_eligible) and tenancy != "dedicated":
        raise VerificationError("tenancy_not_dedicated", tenancy)
    receipt_key = _b64(binding.get("receipt_key_ed25519_b64"), "receipt key")

    # Step 5: gapless guest receipt chain under that key.
    receipts = _guest_receipts(evidence, binding_sha, receipt_key)
    hotel = binding.get("hotel")
    if not isinstance(hotel, str) or not hotel:
        raise VerificationError("binding_mismatch", "binding names no hotel")
    if any(r.statement.get("hotel") != hotel for r in receipts):
        raise VerificationError("receipt_shape_rejected", "receipt from another hotel")

    # Step 7 (statement form) before step 6 needs the lease bundle hash.
    statement = parse_statement(statement_raw)

    # Step 6: exact receipt shape and content.
    _check_shape(
        receipts,
        policy,
        lease_bundle_sha=statement["lease_bundle_sha256"],
        statement_sha=sha256_hex(statement_raw),
        per_case_sha=sha256_hex(per_case_raw),
    )

    # Step 7: statement equals the Platform lease.
    lease_json = lease.to_json()
    for skey, lkey in LEASE_BOUND_FIELDS.items():
        if statement.get(skey) != lease_json[lkey]:
            raise VerificationError("lease_mismatch", skey)
    if lease.dataset_sha256 is not None and statement["dataset_sha256"] != (
        lease.dataset_sha256
    ):
        raise VerificationError("dataset_hash_mismatch", statement["dataset_sha256"])
    if statement["scorer_image"] != policy.scorer_image:
        raise VerificationError("scorer_not_allowed", statement["scorer_image"])

    # Step 8: freshness and replay.
    created_at = receipts[0].statement.get("issued_at")
    deleted_at = receipts[-1].statement.get("issued_at")
    if type(created_at) is not int or type(deleted_at) is not int:
        raise VerificationError("stale_attestation", "receipt times missing")
    skew = policy.receipt_skew_seconds
    if created_at < lease.issued_at - skew or deleted_at > lease.deadline + skew:
        raise VerificationError("stale_attestation", "room outside the lease window")
    if deleted_at > int(check_at.timestamp()) + skew:
        raise VerificationError("stale_attestation", "receipts from the future")
    if nonce_seen is not None and nonce_seen(lease.nonce_hex):
        raise VerificationError("nonce_replayed", lease.nonce_hex)

    # Step 9: per-case results.
    lines = per_case_lines(per_case_raw)
    if statement["per_case_sha256"] != sha256_hex(per_case_raw):
        raise VerificationError("per_case_mismatch", "per_case_sha256")
    if len(lines) != statement["n_cases"]:
        raise VerificationError("per_case_mismatch", "n_cases")

    return Verdict(
        statement=statement,
        per_case=lines,
        hotel=hotel,
        room_id=str(receipts[0].statement.get("sandbox_id")),
        sandbox_id=str(receipts[0].statement.get("cathedral_sandbox_id")),
        measurement=measurement,
        tenancy=tenancy,
        receipt_count=len(receipts),
        room_created_at=created_at,
        room_deleted_at=deleted_at,
    )
