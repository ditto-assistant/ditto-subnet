"""Unit tests for AMD SEV-SNP multi-generation TCB & VCEK parsing (Milan/Genoa/Turin)."""

from __future__ import annotations

import datetime as dt
import struct

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
from cryptography.x509.oid import NameOID

from ditto_cathedral_attestation.errors import VerificationError
from ditto_cathedral_attestation.policy import RunnerPolicy
from ditto_cathedral_attestation.snp import (
    CPUID_FAMILY_MILAN_GENOA,
    CPUID_FAMILY_TURIN,
    TcbVersion,
    parse_report,
    verify_posture,
    verify_vcek_matches_report,
)
from ditto_cathedral_attestation.testing import (
    FakeCathedral,
)
from ditto_cathedral_attestation.testing import (
    test_policy as make_test_policy,
)


def _pack_milan_genoa_tcb(tcb: TcbVersion) -> int:
    return tcb.boot_loader | (tcb.tee << 8) | (tcb.snp << 48) | (tcb.microcode << 56)


def _pack_turin_tcb(tcb: TcbVersion) -> int:
    return (
        tcb.fmc
        | (tcb.boot_loader << 8)
        | (tcb.tee << 16)
        | (tcb.snp << 24)
        | (tcb.microcode << 56)
    )


def _der_int(value: int) -> bytes:
    body = value.to_bytes(max(1, (value.bit_length() + 8) // 8), "big")
    return bytes([0x02, len(body)]) + body


def _make_vcek(
    tcb: TcbVersion,
    *,
    hwid: bytes,
    include_fmc: bool = False,
) -> tuple[x509.Certificate, ec.EllipticCurvePrivateKey]:
    key = ec.generate_private_key(ec.SECP384R1())
    now = dt.datetime(2026, 11, 20, tzinfo=dt.UTC)
    oid = "1.3.6.1.4.1.3704.1."
    fields = {
        "3.1": tcb.boot_loader,
        "3.2": tcb.tee,
        "3.3": tcb.snp,
        "3.8": tcb.microcode,
    }
    if include_fmc:
        fields["3.9"] = tcb.fmc
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "VCEK-Test")])
    builder = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(days=1))
        .not_valid_after(now + dt.timedelta(days=1))
    )
    for suffix, val in fields.items():
        builder = builder.add_extension(
            x509.UnrecognizedExtension(
                x509.ObjectIdentifier(oid + suffix), _der_int(val)
            ),
            critical=False,
        )
    builder = builder.add_extension(
        x509.UnrecognizedExtension(x509.ObjectIdentifier(oid + "4"), hwid),
        critical=False,
    )
    return builder.sign(key, hashes.SHA384()), key


def _make_report(
    tcb: TcbVersion,
    key: ec.EllipticCurvePrivateKey,
    *,
    version: int = 3,
    cpuid_fam_id: int = CPUID_FAMILY_MILAN_GENOA,
    chip_id: bytes = bytes([0x42]) * 64,
) -> bytes:
    raw = bytearray(1184)
    struct.pack_into("<IIQ", raw, 0, version, 0, 0x30000)
    struct.pack_into("<II", raw, 0x30, 0, 1)
    if version >= 3:
        raw[0x188] = cpuid_fam_id
    packed = (
        _pack_turin_tcb(tcb)
        if cpuid_fam_id == CPUID_FAMILY_TURIN
        else _pack_milan_genoa_tcb(tcb)
    )
    for off in (0x38, 0x180, 0x1E0, 0x1F8):
        struct.pack_into("<Q", raw, off, packed)
    raw[0x1A0:0x1E0] = chip_id
    der = key.sign(bytes(raw[:0x2A0]), ec.ECDSA(hashes.SHA384()))
    r, s = decode_dss_signature(der)
    raw[0x2A0:0x2E8] = r.to_bytes(72, "little")
    raw[0x2E8:0x330] = s.to_bytes(72, "little")
    return bytes(raw)


def test_tcb_from_u64_milan_genoa_and_turin() -> None:
    mg = TcbVersion(boot_loader=12, tee=1, snp=28, microcode=88)
    assert TcbVersion.from_u64(_pack_milan_genoa_tcb(mg)) == mg
    assert (
        TcbVersion.from_u64(
            _pack_milan_genoa_tcb(mg), cpuid_fam_id=CPUID_FAMILY_MILAN_GENOA
        )
        == mg
    )

    turin = TcbVersion(boot_loader=7, tee=2, snp=15, microcode=44, fmc=3)
    assert (
        TcbVersion.from_u64(_pack_turin_tcb(turin), cpuid_fam_id=CPUID_FAMILY_TURIN)
        == turin
    )


def test_parse_report_rejects_unknown_cpuid_family() -> None:
    tcb = TcbVersion(12, 0, 28, 88)
    _, key = _make_vcek(tcb, hwid=bytes([0x42]) * 64)
    raw = _make_report(tcb, key, version=3, cpuid_fam_id=0x1B)
    with pytest.raises(VerificationError) as exc:
        parse_report(raw)
    assert exc.value.code == "report_malformed"


def test_milan_v2_and_genoa_v3_reports_verify() -> None:
    tcb = TcbVersion(boot_loader=4, tee=0, snp=22, microcode=213)
    hwid = bytes([0x11]) * 64
    vcek, key = _make_vcek(tcb, hwid=hwid, include_fmc=False)
    for version, fam in ((2, 0), (3, CPUID_FAMILY_MILAN_GENOA)):
        report = parse_report(
            _make_report(tcb, key, version=version, cpuid_fam_id=fam, chip_id=hwid)
        )
        assert report.reported_tcb == tcb
        verify_vcek_matches_report(vcek, report)
        verify_posture(report, tcb_floor=tcb)


def test_turin_v3_report_and_8_byte_hwid_verify() -> None:
    tcb = TcbVersion(boot_loader=6, tee=0, snp=9, microcode=18, fmc=2)
    hwid8 = b"\x01\x02\x03\x04\x05\x06\x07\x08"
    chip_id = hwid8 + b"\x00" * 56
    vcek, key = _make_vcek(tcb, hwid=hwid8, include_fmc=True)
    report = parse_report(
        _make_report(
            tcb,
            key,
            version=3,
            cpuid_fam_id=CPUID_FAMILY_TURIN,
            chip_id=chip_id,
        )
    )
    assert report.cpuid_fam_id == CPUID_FAMILY_TURIN
    assert report.reported_tcb == tcb
    verify_vcek_matches_report(vcek, report)
    verify_posture(report, tcb_floor=TcbVersion(6, 0, 9, 18, fmc=2))

    # Higher FMC floor rejects the report.
    with pytest.raises(VerificationError) as exc:
        verify_posture(report, tcb_floor=TcbVersion(6, 0, 9, 18, fmc=3))
    assert exc.value.code == "snp_posture_rejected"


def test_turin_vcek_missing_or_mismatched_fmc_rejected() -> None:
    tcb = TcbVersion(boot_loader=6, tee=0, snp=9, microcode=18, fmc=2)
    hwid8 = b"\xaa" * 8
    chip_id = hwid8 + b"\x00" * 56

    vcek_no_fmc, key1 = _make_vcek(tcb, hwid=hwid8, include_fmc=False)
    report1 = parse_report(
        _make_report(
            tcb, key1, version=3, cpuid_fam_id=CPUID_FAMILY_TURIN, chip_id=chip_id
        )
    )
    with pytest.raises(VerificationError, match="no fmc TCB"):
        verify_vcek_matches_report(vcek_no_fmc, report1)

    vcek_bad_fmc, key2 = _make_vcek(
        TcbVersion(6, 0, 9, 18, fmc=1), hwid=hwid8, include_fmc=True
    )
    report2 = parse_report(
        _make_report(
            tcb, key2, version=3, cpuid_fam_id=CPUID_FAMILY_TURIN, chip_id=chip_id
        )
    )
    with pytest.raises(VerificationError, match="fmc TCB differs"):
        verify_vcek_matches_report(vcek_bad_fmc, report2)


def test_milan_genoa_rejects_short_8_byte_hwid() -> None:
    tcb = TcbVersion(12, 0, 28, 88)
    hwid8 = b"\x01" * 8
    chip_id = hwid8 + b"\x00" * 56
    vcek, key = _make_vcek(tcb, hwid=hwid8, include_fmc=False)
    report = parse_report(
        _make_report(
            tcb,
            key,
            version=3,
            cpuid_fam_id=CPUID_FAMILY_MILAN_GENOA,
            chip_id=chip_id,
        )
    )
    with pytest.raises(VerificationError, match="another chip"):
        verify_vcek_matches_report(vcek, report)


def test_runner_policy_tcb_floor_round_trip_preserves_turin_fmc() -> None:
    hotel = FakeCathedral()
    genoa_policy = make_test_policy(hotel, tcb_floor=TcbVersion(12, 0, 28, 88))
    genoa_json = genoa_policy.to_json()
    assert genoa_json["tcb_floor"] == [12, 0, 28, 88]
    reloaded_genoa = RunnerPolicy.from_json(genoa_json)
    assert reloaded_genoa == genoa_policy
    assert reloaded_genoa.digest() == genoa_policy.digest()

    turin_floor = TcbVersion(6, 0, 9, 18, fmc=3)
    turin_policy = make_test_policy(hotel, tcb_floor=turin_floor)
    turin_json = turin_policy.to_json()
    assert turin_json["tcb_floor"] == [6, 0, 9, 18, 3]
    reloaded_turin = RunnerPolicy.from_json(turin_json)
    assert reloaded_turin == turin_policy
    assert reloaded_turin.tcb_floor.fmc == 3
    assert reloaded_turin.digest() == turin_policy.digest()
    assert (
        reloaded_turin.digest()
        != make_test_policy(hotel, tcb_floor=TcbVersion(6, 0, 9, 18, fmc=0)).digest()
    )

    # Reloaded Turin policy enforces its FMC floor during verify_posture.
    lower_tcb = TcbVersion(6, 0, 9, 18, fmc=2)
    hwid8 = b"\x01" * 8
    _, key = _make_vcek(lower_tcb, hwid=hwid8, include_fmc=True)
    report = parse_report(
        _make_report(
            lower_tcb,
            key,
            version=3,
            cpuid_fam_id=CPUID_FAMILY_TURIN,
            chip_id=hwid8 + b"\x00" * 56,
        )
    )
    with pytest.raises(VerificationError) as exc:
        verify_posture(report, tcb_floor=reloaded_turin.tcb_floor)
    assert exc.value.code == "snp_posture_rejected"

    bad_json = {**turin_json, "tcb_floor": [6, 0, 9]}
    with pytest.raises(VerificationError) as bad_exc:
        RunnerPolicy.from_json(bad_json)
    assert bad_exc.value.code == "policy_mismatch"
