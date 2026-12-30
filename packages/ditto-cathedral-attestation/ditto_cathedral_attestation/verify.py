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
MAX_DELETE_RECEIPTS: Final = 5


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


def _check_cathedral_receipts(evidence: Mapping[str, Any]) -> None:
    """Validate structural closure of ``cathedral_receipts`` when present.

    Cryptographic integrity rests on the AMD SEV-SNP chip-rooted
    ``guest_receipts`` chain (``RunnerPolicy`` does not pin Cathedral's
    control-plane signing key). When the platform log ``cathedral_receipts`` is
    included in ``evidence``, verify that it is structurally well-formed and
    records ``sandbox.delete``.
    """
    if "cathedral_receipts" not in evidence:
        return
    cathedral = evidence.get("cathedral_receipts")
    if not isinstance(cathedral, Mapping):
        raise VerificationError("receipt_shape_rejected", "cathedral_receipts invalid")
    entries = cathedral.get("receipts")
    if not isinstance(entries, list) or not any(
        isinstance(entry, Mapping) and entry.get("action") == "sandbox.delete"
        for entry in entries
    ):
        raise VerificationError(
            "receipt_shape_rejected", "cathedral_receipts missing sandbox.delete"
        )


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
    # create, file_put, [optional exec_start], exec, file_get x2, delete x1..5.
    expected_without_start = ["create", "file_put", "exec", "file_get", "file_get"]
    expected_with_start = [
        "create",
        "file_put",
        "exec_start",
        "exec",
        "file_get",
        "file_get",
    ]
    if actions[: len(expected_with_start)] == expected_with_start:
        has_exec_start = True
        prefix_len = len(expected_with_start)
    elif actions[: len(expected_without_start)] == expected_without_start:
        has_exec_start = False
        prefix_len = len(expected_without_start)
    else:
        raise VerificationError("receipt_shape_rejected", f"actions {actions}")
    tail = actions[prefix_len:]
    if not tail or set(tail) != {"delete"}:
        raise VerificationError("receipt_shape_rejected", f"actions {actions}")
    if len(tail) > MAX_DELETE_RECEIPTS:
        raise VerificationError("receipt_shape_rejected", "too many deletes")
    create = receipts[0].statement
    put = receipts[1].statement
    if has_exec_start:
        exec_start: Mapping[str, Any] | None = receipts[2].statement
        run = receipts[3].statement
        get_a = receipts[4].statement
        get_b = receipts[5].statement
        ok_200_receipts = (receipts[1], receipts[3], receipts[4], receipts[5])
    else:
        exec_start = None
        run = receipts[2].statement
        get_a = receipts[3].statement
        get_b = receipts[4].statement
        ok_200_receipts = (receipts[1], receipts[2], receipts[3], receipts[4])
    create_status = create.get("status")
    if type(create_status) is not int or not 200 <= create_status < 300:
        raise VerificationError("receipt_shape_rejected", "create failed")
    want_image = "sha256:" + policy.room_image_digest.removeprefix("sha256:")
    if create.get("image_digest") != want_image:
        raise VerificationError(
            "room_image_not_allowed", str(create.get("image_digest"))
        )
    if _target_path(put.get("target")) != LEASE_PATH:
        raise VerificationError("receipt_shape_rejected", "file_put path")
    if put.get("customer_request_sha256") != lease_bundle_sha:
        raise VerificationError("lease_mismatch", "lease bundle hash")
    want_cmd = policy.room_command_sha256()
    if run.get("command_sha256") != want_cmd:
        raise VerificationError("command_mismatch", str(run.get("command_sha256")))
    if exec_start is not None:
        start_status = exec_start.get("status")
        if type(start_status) is not int or not 200 <= start_status < 300:
            raise VerificationError("receipt_shape_rejected", "exec_start failed")
        start_cmd = exec_start.get("command_sha256")
        if start_cmd is not None and start_cmd != want_cmd:
            raise VerificationError("command_mismatch", str(start_cmd))
        start_exec_id = exec_start.get("exec_id")
        run_exec_id = run.get("exec_id")
        if start_exec_id is not None:
            if not isinstance(start_exec_id, str) or not start_exec_id:
                raise VerificationError(
                    "receipt_shape_rejected", "exec_start exec_id invalid"
                )
            if start_exec_id != run_exec_id:
                raise VerificationError(
                    "receipt_shape_rejected", "exec_start exec_id mismatch"
                )
        if start_cmd is None and start_exec_id is None:
            raise VerificationError(
                "receipt_shape_rejected", "exec_start not bound to exec"
            )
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
    for r in ok_200_receipts:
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
    _check_cathedral_receipts(evidence)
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
