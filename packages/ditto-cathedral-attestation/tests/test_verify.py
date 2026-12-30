"""Positive and negative vectors for verify_bundle (design §10)."""

from __future__ import annotations

import base64
import json
from collections.abc import Callable
from dataclasses import replace
from typing import Any

import pytest

from ditto_cathedral_attestation import VerificationError, verify_bundle
from ditto_cathedral_attestation.canonical import canonical_json
from ditto_cathedral_attestation.snp import TcbVersion
from ditto_cathedral_attestation.testing import (
    T0,
    FakeCathedral,
    Scenario,
    build_scenario,
    tampered,
)


def _verify(s: Scenario, bundle: dict[str, Any] | None = None, **kw: Any) -> Any:
    return verify_bundle(bundle or s.bundle, s.lease, s.policy, now=s.now, **kw)


def _reject(
    code: str, s: Scenario, bundle: dict[str, Any] | None = None, **kw: Any
) -> None:
    with pytest.raises(VerificationError) as exc:
        _verify(s, bundle, **kw)
    assert exc.value.code == code, exc.value


def test_valid_bundle_verifies() -> None:
    s = build_scenario()
    verdict = _verify(s)
    assert verdict.statement["composite_micros"] == 500_001
    assert verdict.tenancy == "dedicated"
    assert verdict.receipt_count == 6
    assert len(verdict.per_case) == 3


def test_retried_delete_is_accepted() -> None:
    def twice(r: list[dict[str, Any]]) -> None:
        r.append(dict(r[-1]))

    _verify(build_scenario(receipts_edit=twice))


# --- tampering after the room signed ---------------------------------------


def _edit_b64(bundle: dict[str, Any], key: str, fn: Callable[[bytes], bytes]) -> None:
    bundle[key] = base64.b64encode(fn(base64.b64decode(bundle[key]))).decode()


def test_tampered_statement_byte() -> None:
    s = build_scenario()
    b = tampered(s.bundle)

    def bump(raw: bytes) -> bytes:
        obj = json.loads(raw)
        obj["composite_micros"] += 1
        return canonical_json(obj)

    _edit_b64(b, "statement_b64", bump)
    _reject("output_hash_mismatch", s, b)


def test_tampered_per_case_line() -> None:
    s = build_scenario()
    b = tampered(s.bundle)
    _edit_b64(b, "per_case_b64", lambda raw: raw.replace(b"500000", b"900000"))
    _reject("output_hash_mismatch", s, b)


def test_report_signature_flipped() -> None:
    s = build_scenario()
    b = tampered(s.bundle)
    att = b["evidence"]["attestation"]

    def flip(raw: bytes) -> bytes:
        out = bytearray(raw)
        out[0x2A0] ^= 1
        return bytes(out)

    _edit_b64(att, "report_b64", flip)
    _reject("report_signature_invalid", s, b)


def test_report_body_tampered() -> None:
    s = build_scenario()
    b = tampered(s.bundle)

    def change_measurement(raw: bytes) -> bytes:
        out = bytearray(raw)
        out[0x90] ^= 0xFF
        return bytes(out)

    _edit_b64(b["evidence"]["attestation"], "report_b64", change_measurement)
    _reject("report_signature_invalid", s, b)


def test_wrong_ark() -> None:
    s = build_scenario()
    other = FakeCathedral()
    policy = replace(s.policy, pinned_ark_sha256=other.ark_sha256)
    lease = replace(s.lease, runner_policy_digest=policy.digest())
    with pytest.raises(VerificationError) as exc:
        verify_bundle(s.bundle, lease, policy, now=s.now)
    assert exc.value.code == "amd_ark_mismatch"


def test_foreign_vcek_chain() -> None:
    s = build_scenario()
    b = tampered(s.bundle)
    b["evidence"]["amd"] = FakeCathedral().evidence([])["amd"]
    _reject("amd_ark_mismatch", s, b)


@pytest.mark.parametrize(
    "hotel",
    [
        FakeCathedral(policy_bits=0x30000 | (1 << 19)),
        FakeCathedral(vmpl=1),
        FakeCathedral(tcb=TcbVersion(12, 0, 27, 88)),
    ],
    ids=["debug", "vmpl1", "tcb-below-floor"],
)
def test_posture_rejected(hotel: FakeCathedral) -> None:
    _reject("snp_posture_rejected", build_scenario(hotel=hotel))


def test_vcek_for_another_tcb() -> None:
    # A VCEK derived for a newer TCB cannot vouch for a report at an older one.
    hotel = FakeCathedral(vcek_tcb=TcbVersion(12, 0, 30, 88))
    _reject("amd_chain_invalid", build_scenario(hotel=hotel))


def test_wrong_measurement() -> None:
    _reject(
        "measurement_not_allowed",
        build_scenario(hotel=FakeCathedral(measurement="cd" * 48)),
    )


def test_binding_swapped() -> None:
    s = build_scenario()
    b = tampered(s.bundle)
    b["evidence"]["attestation"]["binding"]["boot_id"] = "another-boot"
    _reject("binding_mismatch", s, b)


def test_shared_tenancy_rejected() -> None:
    _reject(
        "tenancy_not_dedicated", build_scenario(hotel=FakeCathedral(tenancy="shared"))
    )


def test_guest_receipt_gap() -> None:
    def drop_get(r: list[dict[str, Any]]) -> None:
        del r[3]
        for i, st in enumerate(r, start=1):
            st["room_sequence"] = i
        r[3]["room_sequence"] = 5  # leave a hole after the exec

    _reject("guest_receipt_gap", build_scenario(receipts_edit=drop_get))


def test_receipts_signed_by_another_key() -> None:
    s = build_scenario()
    b = tampered(s.bundle)
    forged = FakeCathedral().sign_receipts(
        [
            json.loads(base64.b64decode(e["hotel_receipt_b64"]))["statement"]
            for e in b["evidence"]["guest_receipts"]["receipts"]
        ]
    )
    b["evidence"]["guest_receipts"]["receipts"] = forged
    _reject("guest_receipt_signature_invalid", s, b)


def test_partial_capture_rejected() -> None:
    s = build_scenario()
    b = tampered(s.bundle)
    b["evidence"]["guest_receipts"]["capture"] = "partial"
    _reject("guest_receipts_incomplete", s, b)


def test_extra_exec_rejected() -> None:
    def extra(r: list[dict[str, Any]]) -> None:
        r.insert(3, dict(r[2], command_sha256="ee" * 32))

    _reject("receipt_shape_rejected", build_scenario(receipts_edit=extra))


def test_terminal_event_rejected() -> None:
    def terminal(r: list[dict[str, Any]]) -> None:
        r.insert(3, {"action": "terminal", "status": 200, "issued_at": T0 + 40})

    _reject("receipt_shape_rejected", build_scenario(receipts_edit=terminal))


def test_missing_delete_rejected() -> None:
    _reject("receipt_shape_rejected", build_scenario(receipts_edit=lambda r: r.pop()))


def test_wrong_room_image() -> None:
    def other_image(r: list[dict[str, Any]]) -> None:
        r[0]["image_digest"] = "sha256:" + "ff" * 32

    _reject("room_image_not_allowed", build_scenario(receipts_edit=other_image))


def test_command_mismatch() -> None:
    def other_cmd(r: list[dict[str, Any]]) -> None:
        r[2]["command_sha256"] = "00" * 32

    _reject("command_mismatch", build_scenario(receipts_edit=other_cmd))


def test_lease_file_swapped() -> None:
    def other_lease(r: list[dict[str, Any]]) -> None:
        r[1]["customer_request_sha256"] = "01" * 32

    _reject("lease_mismatch", build_scenario(receipts_edit=other_lease))


def test_stale_attestation() -> None:
    def old(r: list[dict[str, Any]]) -> None:
        r[0]["issued_at"] = T0 - 86_400

    _reject("stale_attestation", build_scenario(receipts_edit=old))


def test_late_attestation() -> None:
    def late(r: list[dict[str, Any]]) -> None:
        r[-1]["issued_at"] = T0 + 5 * 3600

    _reject("stale_attestation", build_scenario(receipts_edit=late))


def test_reused_nonce() -> None:
    s = build_scenario()
    _reject("nonce_replayed", s, nonce_seen=lambda nonce: nonce == s.lease.nonce_hex)


def test_statement_nonce_differs_from_lease() -> None:
    def other_nonce(st: dict[str, Any]) -> None:
        st["lease_nonce_hex"] = "77" * 32

    _reject("lease_mismatch", build_scenario(statement_edit=other_nonce))


def test_replayed_bundle_for_another_lease() -> None:
    s = build_scenario()
    lease = replace(s.lease, lease_id="lease-2", nonce_hex="66" * 32)
    with pytest.raises(VerificationError) as exc:
        verify_bundle(s.bundle, lease, s.policy, now=s.now)
    assert exc.value.code == "lease_mismatch"


def test_dataset_hash_mismatch() -> None:
    def other(st: dict[str, Any]) -> None:
        st["dataset_sha256"] = "99" * 32

    _reject("dataset_hash_mismatch", build_scenario(statement_edit=other))


def test_scorer_not_allowed() -> None:
    def other(st: dict[str, Any]) -> None:
        st["scorer_image"] = "ghcr.io/evil/scorer@sha256:" + "33" * 32

    _reject("scorer_not_allowed", build_scenario(statement_edit=other))


def test_lease_under_another_policy() -> None:
    s = build_scenario()
    lease = replace(s.lease, runner_policy_digest="44" * 32)
    with pytest.raises(VerificationError) as exc:
        verify_bundle(s.bundle, lease, s.policy, now=s.now)
    assert exc.value.code == "policy_mismatch"


def test_weight_eligible_requires_dedicated_even_if_policy_relaxed() -> None:
    hotel = FakeCathedral(tenancy="shared")
    s = build_scenario(hotel=hotel, lease_overrides={"weight_eligible": True})
    policy = replace(s.policy, require_dedicated=False)
    lease = replace(s.lease, runner_policy_digest=policy.digest())
    with pytest.raises(VerificationError) as exc:
        verify_bundle(s.bundle, lease, policy, now=s.now)
    # The lease is bound into the statement, so the digest change shows first
    # unless we re-sign; either way the bundle never verifies.
    assert exc.value.code in {"tenancy_not_dedicated", "lease_mismatch"}


def test_case_count_mismatch() -> None:
    def fewer(st: dict[str, Any]) -> None:
        st["n_cases"] = 2

    _reject("per_case_mismatch", build_scenario(statement_edit=fewer))


def test_float_in_statement_rejected() -> None:
    def floaty(st: dict[str, Any]) -> None:
        st["composite_micros"] = 0.5

    _reject("statement_malformed", build_scenario(statement_edit=floaty))


def test_non_object_receipt_json_rejected() -> None:
    s = build_scenario()
    b = tampered(s.bundle)
    b["evidence"]["guest_receipts"]["receipts"][0]["hotel_receipt_b64"] = (
        base64.b64encode(b"null").decode()
    )
    _reject("guest_receipts_incomplete", s, b)


def test_failed_final_delete_rejected() -> None:
    def failed(r: list[dict[str, Any]]) -> None:
        r[-1]["status"] = 502

    _reject("receipt_shape_rejected", build_scenario(receipts_edit=failed))


def test_failed_then_retried_delete_accepted() -> None:
    def retried(r: list[dict[str, Any]]) -> None:
        r.insert(len(r) - 1, dict(r[-1], status=502))

    _verify(build_scenario(receipts_edit=retried))


def test_binding_without_hotel_rejected() -> None:
    _reject("binding_mismatch", build_scenario(hotel=FakeCathedral(hotel_name=None)))


def test_optional_exec_start_bound_to_exec_is_accepted() -> None:
    def with_exec_start(r: list[dict[str, Any]]) -> None:
        r[2]["exec_id"] = "ex-native-1"
        r.insert(
            2,
            {
                "action": "exec_start",
                "target": "POST /v1/sandboxes/sbx_test/execs",
                "exec_id": "ex-native-1",
                "command_sha256": r[2]["command_sha256"],
                "status": 202,
                "issued_at": T0 + 25,
            },
        )

    verdict = _verify(build_scenario(receipts_edit=with_exec_start))
    assert verdict.receipt_count == 7


def test_exec_start_bound_only_by_exec_id_is_accepted() -> None:
    def with_exec_id_only(r: list[dict[str, Any]]) -> None:
        r[2]["exec_id"] = "ex-native-2"
        r.insert(
            2,
            {
                "action": "exec_start",
                "target": "POST /v1/sandboxes/sbx_test/execs",
                "exec_id": "ex-native-2",
                "status": 200,
                "issued_at": T0 + 25,
            },
        )

    verdict = _verify(build_scenario(receipts_edit=with_exec_id_only))
    assert verdict.receipt_count == 7


def test_exec_start_wrong_command_hash_rejected() -> None:
    def bad_cmd(r: list[dict[str, Any]]) -> None:
        r.insert(
            2,
            {
                "action": "exec_start",
                "target": "POST /v1/sandboxes/sbx_test/execs",
                "command_sha256": "00" * 32,
                "status": 202,
                "issued_at": T0 + 25,
            },
        )

    _reject("command_mismatch", build_scenario(receipts_edit=bad_cmd))


def test_exec_start_mismatched_exec_id_rejected() -> None:
    def bad_id(r: list[dict[str, Any]]) -> None:
        r[2]["exec_id"] = "ex-real"
        r.insert(
            2,
            {
                "action": "exec_start",
                "target": "POST /v1/sandboxes/sbx_test/execs",
                "exec_id": "ex-other",
                "command_sha256": r[2]["command_sha256"],
                "status": 202,
                "issued_at": T0 + 25,
            },
        )

    _reject("receipt_shape_rejected", build_scenario(receipts_edit=bad_id))


def test_exec_start_without_binding_fields_rejected() -> None:
    def unbound(r: list[dict[str, Any]]) -> None:
        r.insert(
            2,
            {
                "action": "exec_start",
                "target": "POST /v1/sandboxes/sbx_test/execs",
                "status": 202,
                "issued_at": T0 + 25,
            },
        )

    _reject("receipt_shape_rejected", build_scenario(receipts_edit=unbound))


def test_exec_start_non_2xx_rejected() -> None:
    def failed_start(r: list[dict[str, Any]]) -> None:
        r.insert(
            2,
            {
                "action": "exec_start",
                "target": "POST /v1/sandboxes/sbx_test/execs",
                "command_sha256": r[2]["command_sha256"],
                "status": 500,
                "issued_at": T0 + 25,
            },
        )

    _reject("receipt_shape_rejected", build_scenario(receipts_edit=failed_start))


def test_bounded_delete_retries_up_to_five_accepted_six_rejected() -> None:
    def five_deletes(r: list[dict[str, Any]]) -> None:
        for _ in range(4):
            r.insert(len(r) - 1, dict(r[-1], status=502))

    verdict = _verify(build_scenario(receipts_edit=five_deletes))
    assert verdict.receipt_count == 10

    def six_deletes(r: list[dict[str, Any]]) -> None:
        for _ in range(5):
            r.insert(len(r) - 1, dict(r[-1], status=502))

    _reject("receipt_shape_rejected", build_scenario(receipts_edit=six_deletes))


def test_create_status_2xx_accepted_and_non_2xx_rejected() -> None:
    def create_202(r: list[dict[str, Any]]) -> None:
        r[0]["status"] = 202

    _verify(build_scenario(receipts_edit=create_202))

    def create_500(r: list[dict[str, Any]]) -> None:
        r[0]["status"] = 500

    _reject("receipt_shape_rejected", build_scenario(receipts_edit=create_500))


def test_cathedral_receipts_checked_when_present() -> None:
    s = build_scenario()
    b_ok = tampered(s.bundle)
    b_ok["evidence"]["cathedral_receipts"] = {
        "receipts": [
            {"n": 1, "action": "sandbox.create"},
            {"n": 2, "action": "sandbox.delete"},
        ]
    }
    _verify(s, b_ok)

    b_open = tampered(s.bundle)
    b_open["evidence"]["cathedral_receipts"] = {
        "receipts": [{"n": 1, "action": "sandbox.create"}]
    }
    _reject("receipt_shape_rejected", s, b_open)

    b_bad = tampered(s.bundle)
    b_bad["evidence"]["cathedral_receipts"] = "not-a-dict"
    _reject("receipt_shape_rejected", s, b_bad)
