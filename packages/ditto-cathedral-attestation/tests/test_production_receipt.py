"""Steps 1-5 against a real Cathedral production evidence document.

The fixture is build receipt 16 from #3708's live proof run (starter kit at
736d566, hotel c46-sealed-2, 2026-11-19). It pins that our canonical
encodings, AMD chain handling and guest receipt verification match what
Cathedral actually signs. It is a build, not an eval, so steps 6-9 do not
apply to it.
"""

from __future__ import annotations

import base64
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from ditto_cathedral_attestation import VerificationError
from ditto_cathedral_attestation.canonical import (
    canonical_json,
    command_sha256,
    sha256_hex,
)
from ditto_cathedral_attestation.snp import (
    AMD_GENOA_ARK_SHA256,
    GENOA_TCB_FLOOR,
    TcbVersion,
    load_evidence_certificates,
    parse_report,
    verify_chain_and_report,
    verify_posture,
)
from ditto_cathedral_attestation.verify import _guest_receipts

FIXTURE = Path(__file__).parent.parent / "testdata" / "cathedral-build-receipt-16.json"
NOW = datetime(2026, 11, 20, tzinfo=UTC)


@pytest.fixture(scope="module")
def receipt() -> dict[str, Any]:
    return json.loads(FIXTURE.read_text())


def test_amd_chain_report_and_posture(receipt: dict[str, Any]) -> None:
    ev = receipt["evidence"]
    report = parse_report(base64.b64decode(ev["attestation"]["report_b64"]))
    certs = load_evidence_certificates(ev["amd"])
    verify_chain_and_report(
        report, certs, pinned_ark_sha256=AMD_GENOA_ARK_SHA256, now=NOW
    )
    verify_posture(report, tcb_floor=GENOA_TCB_FLOOR)
    assert report.measurement.hex() == ev["attestation"]["binding"]["measurement"]


def test_report_data_binds_binding(receipt: dict[str, Any]) -> None:
    att = receipt["evidence"]["attestation"]
    report = parse_report(base64.b64decode(att["report_b64"]))
    assert report.report_data[:32].hex() == sha256_hex(canonical_json(att["binding"]))


def test_guest_receipts_verify_under_bound_key(receipt: dict[str, Any]) -> None:
    att = receipt["evidence"]["attestation"]
    binding_sha = sha256_hex(canonical_json(att["binding"]))
    key = base64.b64decode(att["binding"]["receipt_key_ed25519_b64"])
    receipts = _guest_receipts(receipt["evidence"], binding_sha, key)
    actions = [r.statement["action"] for r in receipts]
    assert actions[:3] == ["create", "file_put", "exec"]
    assert actions[-1] == "delete"
    # The exec receipt hashes the argv exactly as command_sha256 does.
    assert receipts[2].statement["command_sha256"] == command_sha256(
        receipt["recipe"]["command"]
    )


def test_real_receipts_reject_other_key(receipt: dict[str, Any]) -> None:
    att = receipt["evidence"]["attestation"]
    binding_sha = sha256_hex(canonical_json(att["binding"]))
    with pytest.raises(VerificationError) as exc:
        _guest_receipts(receipt["evidence"], binding_sha, b"\x01" * 32)
    assert exc.value.code == "guest_receipt_signature_invalid"


def test_production_hotel_is_below_the_3709_floor(receipt: dict[str, Any]) -> None:
    """Pins the finding: c46-sealed-2 reports SNP SVN 28, so the snp >= 30
    floor #3709 proposed rejects real Cathedral hardware (design §11)."""
    ev = receipt["evidence"]
    report = parse_report(base64.b64decode(ev["attestation"]["report_b64"]))
    assert report.reported_tcb.snp == 28
    with pytest.raises(VerificationError) as exc:
        verify_posture(report, tcb_floor=TcbVersion(12, 0, 30, 88))
    assert exc.value.code == "snp_posture_rejected"


def test_real_report_rejects_wrong_ark(receipt: dict[str, Any]) -> None:
    ev = receipt["evidence"]
    report = parse_report(base64.b64decode(ev["attestation"]["report_b64"]))
    with pytest.raises(VerificationError) as exc:
        verify_chain_and_report(
            report,
            load_evidence_certificates(ev["amd"]),
            pinned_ark_sha256="00" * 32,
            now=NOW,
        )
    assert exc.value.code == "amd_ark_mismatch"
