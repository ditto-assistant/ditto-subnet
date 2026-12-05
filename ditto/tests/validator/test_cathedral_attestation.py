"""Tests for offline AMD SEV-SNP & Cathedral attestation verification (Phase 1)."""

from __future__ import annotations

import base64
import hashlib
import json
import struct
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, ed25519
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
from cryptography.x509.oid import NameOID

from ditto.api_models.validator import ScoreReport
from ditto.validator.cathedral_attestation import (
    ENCLAVE_ATTESTATION_SCHEMA,
    SEV_SNP_POLICY_DEBUG_BIT,
    SEV_SNP_POLICY_MIGRATE_MA_BIT,
    SEV_SNP_REPORT_MIN_BYTES,
    SEV_SNP_SIG_ALGO_ECDSA_P384_SHA384,
    SEV_SNP_SIGNED_BODY_END,
    SIGNED_MEASUREMENTS_SCHEMA,
    EnclaveAttestationError,
    EnclaveCommitmentInputs,
    compute_enclave_commitment,
    compute_relay_receipt_set_sha256,
    compute_score_report_sha256,
    verify_enclave_attestation,
    verify_guest_receipt_chain,
    verify_score_report_enclave_attestation,
)

# Pinned byte-for-byte against Go:
# services/dittobench-api/internal/enclaveattest/enclaveattest_test.go
_GO_GOLDEN_SCORE_SHA256 = (
    "abe38812c1f1cedb9853ef09d934e67ff778e4112b94191763a91c25c4b5a4e2"
)
_GO_GOLDEN_COMMITMENT_SHA256 = (
    "dab2e0682dc793c8728d37a408241ff077c2c40764b1376bd8176db87d902056"
)


def _pack_tcb(*, bl: int = 12, tee: int = 0, snp: int = 30, ucode: int = 88) -> int:
    return (
        (bl & 0xFF)
        | ((tee & 0xFF) << 8)
        | ((snp & 0xFF) << 48)
        | ((ucode & 0xFF) << 56)
    )


def _make_cert(
    subject_cn: str,
    issuer_cert: x509.Certificate | None,
    issuer_key: ec.EllipticCurvePrivateKey,
    subject_key: ec.EllipticCurvePrivateKey,
    *,
    is_ca: bool,
    not_valid_before: datetime | None = None,
    not_valid_after: datetime | None = None,
) -> x509.Certificate:
    now = datetime(2026, 12, 5, tzinfo=UTC)
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, subject_cn)])
    issuer = subject if issuer_cert is None else issuer_cert.subject
    return (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer)
        .public_key(subject_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(not_valid_before or (now - timedelta(days=1)))
        .not_valid_after(not_valid_after or (now + timedelta(days=365)))
        .add_extension(x509.BasicConstraints(ca=is_ca, path_length=None), critical=True)
        .sign(issuer_key, hashes.SHA384())
    )


def _make_amd_chain() -> tuple[
    x509.Certificate,
    x509.Certificate,
    x509.Certificate,
    ec.EllipticCurvePrivateKey,
    str,
]:
    ark_key = ec.generate_private_key(ec.SECP384R1())
    ask_key = ec.generate_private_key(ec.SECP384R1())
    vcek_key = ec.generate_private_key(ec.SECP384R1())
    ark = _make_cert("AMD-ARK-TEST", None, ark_key, ark_key, is_ca=True)
    ask = _make_cert("AMD-ASK-TEST", ark, ark_key, ask_key, is_ca=True)
    vcek = _make_cert("AMD-VCEK-TEST", ask, ask_key, vcek_key, is_ca=False)
    ark_sha = hashlib.sha256(ark.public_bytes(serialization.Encoding.DER)).hexdigest()
    return ark, ask, vcek, vcek_key, ark_sha


def _build_signed_sev_snp_report(
    vcek_key: ec.EllipticCurvePrivateKey,
    *,
    report_data: bytes,
    measurement: bytes,
    chip_id: bytes,
    policy: int = 0x30000,
    vmpl: int = 0,
    tcb_u64: int | None = None,
    committed_tcb_u64: int | None = None,
) -> bytes:
    assert len(report_data) == 64
    assert len(measurement) == 48
    assert len(chip_id) == 64
    tcb = _pack_tcb() if tcb_u64 is None else tcb_u64
    committed_tcb = tcb if committed_tcb_u64 is None else committed_tcb_u64
    buf = bytearray(SEV_SNP_REPORT_MIN_BYTES)
    struct.pack_into("<IIQ", buf, 0x00, 2, 1, policy)
    struct.pack_into("<II", buf, 0x30, vmpl, SEV_SNP_SIG_ALGO_ECDSA_P384_SHA384)
    struct.pack_into("<Q", buf, 0x38, tcb)
    buf[0x50:0x90] = report_data
    buf[0x90:0xC0] = measurement
    struct.pack_into("<Q", buf, 0x180, tcb)
    buf[0x1A0:0x1E0] = chip_id
    # SEV-SNP ABI: committed_tcb is at 0x1E0; 0x1E8 holds build info.
    struct.pack_into("<Q", buf, 0x1E0, committed_tcb)
    struct.pack_into("<Q", buf, 0x1E8, 0x0102030405060708)
    struct.pack_into("<Q", buf, 0x1F8, tcb)

    der_sig = vcek_key.sign(
        bytes(buf[:SEV_SNP_SIGNED_BODY_END]), ec.ECDSA(hashes.SHA384())
    )
    r, s = decode_dss_signature(der_sig)
    buf[0x2A0:0x2E8] = r.to_bytes(72, "little")
    buf[0x2E8:0x330] = s.to_bytes(72, "little")
    return bytes(buf)


def _sign_measurements_release(
    *,
    hotel_id: str,
    chip_id_hex: str,
    measurement_hex: str,
    now: datetime,
) -> tuple[dict[str, Any], str]:
    priv = ed25519.Ed25519PrivateKey.generate()
    pub_hex = priv.public_key().public_bytes_raw().hex()
    unsigned = {
        "schema": SIGNED_MEASUREMENTS_SCHEMA,
        "release": 52,
        "key_id": "sealed-hotels-kms-1",
        "generated_at": now.isoformat().replace("+00:00", "Z"),
        "valid_from": (now - timedelta(hours=1)).isoformat().replace("+00:00", "Z"),
        "valid_until": (now + timedelta(hours=23)).isoformat().replace("+00:00", "Z"),
        "hotels": {
            hotel_id: {
                "chip_id": chip_id_hex,
                "measurements": [measurement_hex],
            }
        },
    }
    canonical = json.dumps(
        unsigned, sort_keys=True, separators=(",", ":"), ensure_ascii=True
    ).encode("ascii")
    sig = priv.sign(canonical)
    release = {
        **unsigned,
        "signature": {
            "algorithm": "ed25519",
            "value_base64": base64.b64encode(sig).decode("ascii"),
        },
    }
    return release, pub_hex


def test_cross_language_golden_commitment_matches_go() -> None:
    score_sha = compute_score_report_sha256(
        run_id="run-enclave-001",
        seed=4935166585897398224,
        bench_version=18,
        composite=0.7425,
        composite_stderr=0.0185,
        tool_mean=0.81,
        memory_mean=0.675,
        n=350,
        base_evidence_sha256="a" * 64,
        dataset_sha256="b" * 64,
    )
    assert score_sha == _GO_GOLDEN_SCORE_SHA256
    commitment = compute_enclave_commitment(
        EnclaveCommitmentInputs(
            bench_version=18,
            agent_id="f8797182-374d-4ab4-8c18-405fd2f16b54",
            screened_image_sha256="1" * 64,
            dataset_sha256="b" * 64,
            dueling_slice_sha256="2" * 64,
            seed="4935166585897398224",
            egress_policy_sha256="3" * 64,
            relay_receipt_set_sha256="4" * 64,
            score_report_sha256=score_sha,
        )
    )
    assert commitment == _GO_GOLDEN_COMMITMENT_SHA256
    assert compute_relay_receipt_set_sha256(
        ["BBB", "aaa", "bbb"]
    ) == compute_relay_receipt_set_sha256(["aaa", "bbb"])


def _valid_fixture() -> dict[str, Any]:
    now = datetime(2026, 12, 5, 19, 0, tzinfo=UTC)
    ark, ask, vcek, vcek_key, ark_sha = _make_amd_chain()
    measurement = bytes.fromhex("ab" * 48)
    chip_id = bytes.fromhex("cd" * 64)
    hotel_id = "ditto-sn118-hotel-1"
    release, pub_hex = _sign_measurements_release(
        hotel_id=hotel_id,
        chip_id_hex=chip_id.hex(),
        measurement_hex=measurement.hex(),
        now=now,
    )
    nonce_hex = "ef" * 32
    report_data = bytes.fromhex(_GO_GOLDEN_COMMITMENT_SHA256 + nonce_hex)
    raw_report = _build_signed_sev_snp_report(
        vcek_key,
        report_data=report_data,
        measurement=measurement,
        chip_id=chip_id,
    )
    evidence = {
        "schema": ENCLAVE_ATTESTATION_SCHEMA,
        "commitment_sha256": _GO_GOLDEN_COMMITMENT_SHA256,
        "nonce_hex": nonce_hex,
        "report_data_hex": report_data.hex(),
        "hotel_id": hotel_id,
        "sandbox_id": "sbx-ded-1",
        "measurement": measurement.hex(),
        "report_b64": base64.b64encode(raw_report).decode("ascii"),
        "generated_at": now.isoformat().replace("+00:00", "Z"),
        "bench_version": 18,
        "agent_id": "f8797182-374d-4ab4-8c18-405fd2f16b54",
        "screened_image_sha256": "1" * 64,
        "dataset_sha256": "b" * 64,
        "dueling_slice_sha256": "2" * 64,
        "seed": "4935166585897398224",
        "egress_policy_sha256": "3" * 64,
        "relay_receipt_set_sha256": "4" * 64,
        "score_report_sha256": _GO_GOLDEN_SCORE_SHA256,
    }
    score_fields = {
        "run_id": "run-enclave-001",
        "seed": 4935166585897398224,
        "bench_version": 18,
        "composite": 0.7425,
        "composite_stderr": 0.0185,
        "tool_mean": 0.81,
        "memory_mean": 0.675,
        "n": 350,
        "base_evidence_sha256": "a" * 64,
    }
    return {
        "now": now,
        "ark": ark,
        "ask": ask,
        "vcek": vcek,
        "vcek_key": vcek_key,
        "ark_sha": ark_sha,
        "measurement": measurement,
        "chip_id": chip_id,
        "hotel_id": hotel_id,
        "release": release,
        "pub_hex": pub_hex,
        "report_data": report_data,
        "evidence": evidence,
        "score_fields": score_fields,
    }


def test_full_offline_verification_passes() -> None:
    fx = _valid_fixture()
    verdict = verify_enclave_attestation(
        evidence=fx["evidence"],
        score_report_fields=fx["score_fields"],
        expected_agent_id="f8797182-374d-4ab4-8c18-405fd2f16b54",
        expected_screened_image_sha256="1" * 64,
        expected_dataset_sha256="b" * 64,
        expected_dueling_slice_sha256="2" * 64,
        expected_seed="4935166585897398224",
        expected_egress_policy_sha256="3" * 64,
        expected_relay_receipt_set_sha256="4" * 64,
        ark_cert=fx["ark"],
        ask_cert=fx["ask"],
        vcek_cert=fx["vcek"],
        approved_measurements_release=fx["release"],
        pinned_ark_sha256=fx["ark_sha"],
        pinned_measurements_pubkey_hex=fx["pub_hex"],
        now=fx["now"],
    )
    assert verdict.passed is True
    assert verdict.code == "verified"
    assert verdict.commitment_sha256 == _GO_GOLDEN_COMMITMENT_SHA256


@pytest.mark.parametrize(
    ("mutator", "expected_code"),
    [
        ("wrong_ark", "amd_ark_mismatch"),
        ("debug_policy", "sev_snp_debug_enabled"),
        ("migrate_ma", "sev_snp_migration_agent_enabled"),
        ("nonzero_vmpl", "sev_snp_nonzero_vmpl"),
        ("low_tcb", "sev_snp_tcb_below_floor"),
        ("low_committed_tcb_abi_offset", "sev_snp_tcb_below_floor"),
        ("unapproved_measurement", "measurement_not_approved"),
        ("expired_measurements", "measurements_expired"),
        ("tampered_score", "report_data_mismatch"),
        ("tampered_slice", "evidence_claim_mismatch"),
        ("tampered_relay", "evidence_claim_mismatch"),
        ("tampered_agent", "evidence_claim_mismatch"),
    ],
)
def test_offline_verifier_rejects_every_tamper_vector(
    mutator: str, expected_code: str
) -> None:
    fx = _valid_fixture()
    kwargs: dict[str, Any] = {
        "evidence": dict(fx["evidence"]),
        "score_report_fields": dict(fx["score_fields"]),
        "expected_agent_id": "f8797182-374d-4ab4-8c18-405fd2f16b54",
        "expected_screened_image_sha256": "1" * 64,
        "expected_dataset_sha256": "b" * 64,
        "expected_dueling_slice_sha256": "2" * 64,
        "expected_seed": "4935166585897398224",
        "expected_egress_policy_sha256": "3" * 64,
        "expected_relay_receipt_set_sha256": "4" * 64,
        "ark_cert": fx["ark"],
        "ask_cert": fx["ask"],
        "vcek_cert": fx["vcek"],
        "approved_measurements_release": fx["release"],
        "pinned_ark_sha256": fx["ark_sha"],
        "pinned_measurements_pubkey_hex": fx["pub_hex"],
        "now": fx["now"],
    }
    if mutator == "wrong_ark":
        kwargs["pinned_ark_sha256"] = "0" * 64
    elif mutator == "debug_policy":
        raw = _build_signed_sev_snp_report(
            fx["vcek_key"],
            report_data=fx["report_data"],
            measurement=fx["measurement"],
            chip_id=fx["chip_id"],
            policy=0x30000 | SEV_SNP_POLICY_DEBUG_BIT,
        )
        kwargs["evidence"]["report_b64"] = base64.b64encode(raw).decode("ascii")
    elif mutator == "migrate_ma":
        raw = _build_signed_sev_snp_report(
            fx["vcek_key"],
            report_data=fx["report_data"],
            measurement=fx["measurement"],
            chip_id=fx["chip_id"],
            policy=0x30000 | SEV_SNP_POLICY_MIGRATE_MA_BIT,
        )
        kwargs["evidence"]["report_b64"] = base64.b64encode(raw).decode("ascii")
    elif mutator == "nonzero_vmpl":
        raw = _build_signed_sev_snp_report(
            fx["vcek_key"],
            report_data=fx["report_data"],
            measurement=fx["measurement"],
            chip_id=fx["chip_id"],
            vmpl=1,
        )
        kwargs["evidence"]["report_b64"] = base64.b64encode(raw).decode("ascii")
    elif mutator == "low_tcb":
        raw = _build_signed_sev_snp_report(
            fx["vcek_key"],
            report_data=fx["report_data"],
            measurement=fx["measurement"],
            chip_id=fx["chip_id"],
            tcb_u64=_pack_tcb(snp=29),
        )
        kwargs["evidence"]["report_b64"] = base64.b64encode(raw).decode("ascii")
    elif mutator == "low_committed_tcb_abi_offset":
        raw = _build_signed_sev_snp_report(
            fx["vcek_key"],
            report_data=fx["report_data"],
            measurement=fx["measurement"],
            chip_id=fx["chip_id"],
            committed_tcb_u64=_pack_tcb(ucode=87),
        )
        kwargs["evidence"]["report_b64"] = base64.b64encode(raw).decode("ascii")
    elif mutator == "unapproved_measurement":
        raw = _build_signed_sev_snp_report(
            fx["vcek_key"],
            report_data=fx["report_data"],
            measurement=bytes.fromhex("ff" * 48),
            chip_id=fx["chip_id"],
        )
        kwargs["evidence"]["report_b64"] = base64.b64encode(raw).decode("ascii")
    elif mutator == "expired_measurements":
        kwargs["now"] = fx["now"] + timedelta(days=2)
    elif mutator == "tampered_score":
        kwargs["score_report_fields"]["composite"] = 0.9999
    elif mutator == "tampered_slice":
        kwargs["expected_dueling_slice_sha256"] = "9" * 64
    elif mutator == "tampered_relay":
        kwargs["expected_relay_receipt_set_sha256"] = "9" * 64
    elif mutator == "tampered_agent":
        kwargs["expected_agent_id"] = "00000000-0000-0000-0000-000000000000"

    with pytest.raises(EnclaveAttestationError) as exc_info:
        verify_enclave_attestation(**kwargs)
    assert exc_info.value.code == expected_code


def test_guest_receipt_chain_verifies_and_catches_gaps() -> None:
    priv = ed25519.Ed25519PrivateKey.generate()
    pub_hex = priv.public_key().public_bytes_raw().hex()

    def signed_entry(seq: int, event: str) -> dict[str, Any]:
        body = {"room_sequence": seq, "event": event}
        canonical = json.dumps(body, sort_keys=True, separators=(",", ":")).encode()
        return {
            **body,
            "signature_b64": base64.b64encode(priv.sign(canonical)).decode("ascii"),
        }

    chain = [
        signed_entry(1, "create"),
        signed_entry(2, "exec"),
        signed_entry(3, "delete"),
    ]
    verify_guest_receipt_chain(chain, guest_pubkey_hex=pub_hex)

    with pytest.raises(EnclaveAttestationError) as gap:
        verify_guest_receipt_chain([chain[0], chain[2]], guest_pubkey_hex=pub_hex)
    assert gap.value.code == "guest_receipt_sequence_gap"


def test_score_report_offline_bundle_wrapper(tmp_path: Path) -> None:
    fx = _valid_fixture()
    pem_path = tmp_path / "amd-chain.pem"
    pem_bytes = b"".join(
        cert.public_bytes(serialization.Encoding.PEM)
        for cert in (fx["vcek"], fx["ask"], fx["ark"])
    )
    pem_path.write_bytes(pem_bytes)
    rel_path = tmp_path / "approved-measurements.signed.json"
    rel_path.write_text(json.dumps(fx["release"]), encoding="utf-8")

    report = ScoreReport.model_construct(
        run_id="run-enclave-001",
        seed=4935166585897398224,
        bench_version=18,
        generated_at="2026-12-05T19:00:00Z",
        composite=0.7425,
        composite_stderr=0.0185,
        tool_mean=0.81,
        memory_mean=0.675,
        median_ms=100,
        n=350,
        base_evidence_sha256="a" * 64,
        details={
            "bench_version": 18,
            "dataset_sha256": "b" * 64,
            "enclave_attestation": fx["evidence"],
        },
    )
    verdict = verify_score_report_enclave_attestation(
        report,
        cert_bundle_path=str(pem_path),
        approved_measurements_path=str(rel_path),
        expected_bench_version=18,
        expected_agent_id="f8797182-374d-4ab4-8c18-405fd2f16b54",
        expected_screened_image_sha256="1" * 64,
        expected_dataset_sha256="b" * 64,
        expected_seed=4935166585897398224,
        expected_egress_policy_sha256="3" * 64,
        expected_dueling_slice_sha256="2" * 64,
        expected_relay_receipt_set_sha256="4" * 64,
        pinned_ark_sha256=fx["ark_sha"],
        pinned_measurements_pubkey_hex=fx["pub_hex"],
        now=fx["now"],
    )
    assert verdict.passed is True
    assert verdict.hotel_id == fx["hotel_id"]

    # Missing authoritative inputs MUST fail closed (no fallback to evidence).
    unanchored = verify_score_report_enclave_attestation(
        report,
        cert_bundle_path=str(pem_path),
        approved_measurements_path=str(rel_path),
        expected_bench_version=18,
        expected_agent_id="f8797182-374d-4ab4-8c18-405fd2f16b54",
        expected_screened_image_sha256=None,
        expected_dataset_sha256="b" * 64,
        expected_seed=4935166585897398224,
        expected_egress_policy_sha256="3" * 64,
        expected_dueling_slice_sha256="2" * 64,
        expected_relay_receipt_set_sha256="4" * 64,
        pinned_ark_sha256=fx["ark_sha"],
        pinned_measurements_pubkey_hex=fx["pub_hex"],
        now=fx["now"],
    )
    assert unanchored.passed is False
    assert unanchored.code == "expected_input_missing"

    # Valid chip signature over a different image/dataset/seed MUST fail closed
    # when authoritative validator inputs do not match.
    for field_name, bad_val in (
        ("expected_agent_id", "00000000-0000-0000-0000-000000000000"),
        ("expected_screened_image_sha256", "9" * 64),
        ("expected_dataset_sha256", "9" * 64),
        ("expected_seed", 999),
        ("expected_egress_policy_sha256", "9" * 64),
        ("expected_relay_receipt_set_sha256", "9" * 64),
    ):
        call_kwargs: dict[str, Any] = {
            "cert_bundle_path": str(pem_path),
            "approved_measurements_path": str(rel_path),
            "expected_bench_version": 18,
            "expected_agent_id": "f8797182-374d-4ab4-8c18-405fd2f16b54",
            "expected_screened_image_sha256": "1" * 64,
            "expected_dataset_sha256": "b" * 64,
            "expected_seed": 4935166585897398224,
            "expected_egress_policy_sha256": "3" * 64,
            "expected_dueling_slice_sha256": "2" * 64,
            "expected_relay_receipt_set_sha256": "4" * 64,
            "pinned_ark_sha256": fx["ark_sha"],
            "pinned_measurements_pubkey_hex": fx["pub_hex"],
            "now": fx["now"],
        }
        call_kwargs[field_name] = bad_val
        rejected = verify_score_report_enclave_attestation(report, **call_kwargs)
        assert rejected.passed is False, field_name


def test_html_escaped_canonical_json_matches_go_golden() -> None:
    got = compute_score_report_sha256(
        run_id="run-a&b<c>d\u2028\u2029",
        seed=4935166585897398224,
        bench_version=18,
        composite=0.7425,
        composite_stderr=0.0185,
        tool_mean=0.81,
        memory_mean=0.675,
        n=350,
        base_evidence_sha256="a" * 64,
        dataset_sha256="b" * 64,
    )
    assert got == "7332cfb924d26de7426c683ea0cd9abce5499e63e380af6cf674513a06d17bbe"


def test_expired_ask_or_vcek_certificate_is_rejected() -> None:
    fx = _valid_fixture()
    now = fx["now"]
    ark_key = ec.generate_private_key(ec.SECP384R1())
    ask_key = ec.generate_private_key(ec.SECP384R1())
    vcek_key = ec.generate_private_key(ec.SECP384R1())
    ark = _make_cert("AMD-ARK", None, ark_key, ark_key, is_ca=True)
    expired_ask = _make_cert(
        "AMD-ASK-EXPIRED",
        ark,
        ark_key,
        ask_key,
        is_ca=True,
        not_valid_before=now - timedelta(days=10),
        not_valid_after=now - timedelta(days=1),
    )
    vcek = _make_cert("AMD-VCEK", expired_ask, ask_key, vcek_key, is_ca=False)
    ark_sha = hashlib.sha256(ark.public_bytes(serialization.Encoding.DER)).hexdigest()
    raw = _build_signed_sev_snp_report(
        vcek_key,
        report_data=fx["report_data"],
        measurement=fx["measurement"],
        chip_id=fx["chip_id"],
    )
    ev = {**fx["evidence"], "report_b64": base64.b64encode(raw).decode("ascii")}
    with pytest.raises(EnclaveAttestationError) as exc_info:
        verify_enclave_attestation(
            evidence=ev,
            score_report_fields=fx["score_fields"],
            expected_agent_id="f8797182-374d-4ab4-8c18-405fd2f16b54",
            expected_screened_image_sha256="1" * 64,
            expected_dataset_sha256="b" * 64,
            expected_dueling_slice_sha256="2" * 64,
            expected_seed="4935166585897398224",
            expected_egress_policy_sha256="3" * 64,
            expected_relay_receipt_set_sha256="4" * 64,
            ark_cert=ark,
            ask_cert=expired_ask,
            vcek_cert=vcek,
            approved_measurements_release=fx["release"],
            pinned_ark_sha256=ark_sha,
            pinned_measurements_pubkey_hex=fx["pub_hex"],
            now=now,
        )
    assert exc_info.value.code == "amd_chain_invalid"


@pytest.mark.parametrize(
    ("valid_from", "valid_until"),
    [
        ("2026-12-05T00:00:00", "2026-12-06T00:00:00Z"),
        ("not-a-timestamp", "2026-12-06T00:00:00Z"),
    ],
)
def test_naive_or_malformed_measurements_timestamps_fail_closed(
    valid_from: str, valid_until: str
) -> None:
    from ditto.validator.cathedral_attestation import (
        verify_approved_measurements_release,
    )

    priv = ed25519.Ed25519PrivateKey.generate()
    pub_hex = priv.public_key().public_bytes_raw().hex()
    unsigned = {
        "schema": SIGNED_MEASUREMENTS_SCHEMA,
        "release": 52,
        "valid_from": valid_from,
        "valid_until": valid_until,
        "hotels": {},
    }
    canonical = json.dumps(
        unsigned, sort_keys=True, separators=(",", ":"), ensure_ascii=True
    ).encode("ascii")
    release = {
        **unsigned,
        "signature": {
            "algorithm": "ed25519",
            "value_base64": base64.b64encode(priv.sign(canonical)).decode("ascii"),
        },
    }
    with pytest.raises(EnclaveAttestationError) as exc_info:
        verify_approved_measurements_release(
            release,
            pinned_pubkey_hex=pub_hex,
            now=datetime(2026, 12, 5, 12, 0, tzinfo=UTC),
        )
    assert exc_info.value.code == "measurements_malformed"


def _base_validator_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VALIDATOR_DITTOBENCH_MOCK", "true")
    monkeypatch.setenv(
        "VALIDATOR_HOTKEY", "5GrwvaEF5zXb26Fz9rcQpDWS57CtERHpNehXCPcNoHGKutQY"
    )
    monkeypatch.setenv("VALIDATOR_WALLET_NAME", "coldkey")
    monkeypatch.setenv("VALIDATOR_WALLET_HOTKEY", "hotkey")
    monkeypatch.setenv("PYLON_IDENTITY_NAME", "ditto")
    monkeypatch.setenv("PYLON_TOKEN", "tok")


def test_validator_config_requires_64_hex_egress_hash_when_attestation_enabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from ditto.validator.config import (
        ValidatorConfigError,
        parse_validator_config_from_env,
    )

    _base_validator_env(monkeypatch)
    monkeypatch.setenv("VALIDATOR_CATHEDRAL_ATTESTATION_MODE", "shadow")
    monkeypatch.setenv("VALIDATOR_CATHEDRAL_CERT_BUNDLE_PATH", "/etc/ditto/amd.pem")
    monkeypatch.setenv(
        "VALIDATOR_CATHEDRAL_APPROVED_MEASUREMENTS_PATH",
        "/etc/ditto/measurements.json",
    )
    monkeypatch.delenv("VALIDATOR_CATHEDRAL_EGRESS_POLICY_SHA256", raising=False)
    with pytest.raises(
        ValidatorConfigError, match="VALIDATOR_CATHEDRAL_EGRESS_POLICY_SHA256"
    ):
        parse_validator_config_from_env()

    monkeypatch.setenv("VALIDATOR_CATHEDRAL_EGRESS_POLICY_SHA256", "not-hex")
    with pytest.raises(
        ValidatorConfigError, match="VALIDATOR_CATHEDRAL_EGRESS_POLICY_SHA256"
    ):
        parse_validator_config_from_env()

    monkeypatch.setenv("VALIDATOR_CATHEDRAL_EGRESS_POLICY_SHA256", "3" * 64)
    cfg = parse_validator_config_from_env()
    assert cfg.cathedral_attestation_mode == "shadow"
    assert cfg.cathedral_egress_policy_sha256 == "3" * 64


@pytest.mark.asyncio
async def test_dittobench_enforce_mode_rejects_mismatched_submitted_inputs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from dataclasses import replace

    from ditto.validator.config import parse_validator_config_from_env
    from ditto.validator.dittobench import (
        DittobenchClient,
        ValidatorInfrastructureError,
    )

    fx = _valid_fixture()
    pem_path = tmp_path / "amd-chain.pem"
    pem_path.write_bytes(
        b"".join(
            cert.public_bytes(serialization.Encoding.PEM)
            for cert in (fx["vcek"], fx["ask"], fx["ark"])
        )
    )
    rel_path = tmp_path / "approved-measurements.signed.json"
    rel_path.write_text(json.dumps(fx["release"]), encoding="utf-8")

    _base_validator_env(monkeypatch)
    monkeypatch.delenv("VALIDATOR_CATHEDRAL_ATTESTATION_MODE", raising=False)
    cfg = replace(
        parse_validator_config_from_env(),
        cathedral_attestation_mode="enforce",
        cathedral_cert_bundle_path=str(pem_path),
        cathedral_approved_measurements_path=str(rel_path),
        cathedral_ark_sha256=fx["ark_sha"],
        cathedral_measurements_pubkey_hex=fx["pub_hex"],
        cathedral_egress_policy_sha256="3" * 64,
    )
    import httpx

    http_client = httpx.AsyncClient()
    client = DittobenchClient(cfg, http_client)
    report = ScoreReport.model_construct(
        run_id="run-enclave-001",
        seed=4935166585897398224,
        bench_version=18,
        generated_at="2026-12-05T19:00:00Z",
        composite=0.7425,
        composite_stderr=0.0185,
        tool_mean=0.81,
        memory_mean=0.675,
        median_ms=100,
        n=350,
        base_evidence_sha256="a" * 64,
        details={
            "bench_version": 18,
            "dataset_sha256": "b" * 64,
            "enclave_attestation": fx["evidence"],
        },
    )

    async def fake_poll(*_args: Any, **_kwargs: Any) -> ScoreReport:
        return report

    client._poll = fake_poll  # type: ignore[method-assign]
    try:
        with pytest.raises(ValidatorInfrastructureError, match="enclave attestation"):
            await client._poll_attaching_memory(
                "run-enclave-001",
                expected_bench_version=18,
                expected_agent_id="f8797182-374d-4ab4-8c18-405fd2f16b54",
                expected_screened_image_sha256="9" * 64,  # mismatch vs attested "1"*64
                expected_dataset_sha256="b" * 64,
                expected_seed=4935166585897398224,
                expected_relay_receipt_set_sha256="4" * 64,
            )
    finally:
        await http_client.aclose()
