"""AMD SEV-SNP report parsing, AMD certificate chain and guest posture checks.

Ported from #3709 (``ditto/validator/cathedral_attestation.py``) and
narrowed to what the eval verifier needs. Offline: the caller supplies the
certificates (Cathedral ships ASK/ARK PEM and the boot's VCEK DER inside every
evidence document) and the pinned ARK fingerprint.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import struct
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from cryptography import x509
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature

from .errors import VerificationError

# AMD Genoa ARK, SHA-256 of the DER certificate. Matches AMD KDS and the ARK
# shipped in Cathedral's production evidence.
AMD_GENOA_ARK_SHA256 = (
    "4c6598d19c18719c5dfd4a7d335f674e5bfe1d8f800cea2cf270c10d103db2f1"
)

REPORT_MIN_BYTES = 1184
SIGNED_BODY_END = 0x2A0
SIG_ALGO_ECDSA_P384_SHA384 = 1
POLICY_DEBUG_BIT = 1 << 19
POLICY_MIGRATE_MA_BIT = 1 << 18
CPUID_FAMILY_MILAN_GENOA = 0x19
CPUID_FAMILY_TURIN = 0x1A


@dataclass(frozen=True, order=True)
class TcbVersion:
    """AMD SEV-SNP TCB_VERSION (Milan/Genoa and Turin layouts)."""

    boot_loader: int
    tee: int
    snp: int
    microcode: int
    fmc: int = 0

    @classmethod
    def from_u64(
        cls, raw: int, *, cpuid_fam_id: int = CPUID_FAMILY_MILAN_GENOA
    ) -> TcbVersion:
        if cpuid_fam_id == CPUID_FAMILY_TURIN:
            return cls(
                boot_loader=(raw >> 8) & 0xFF,
                tee=(raw >> 16) & 0xFF,
                snp=(raw >> 24) & 0xFF,
                microcode=(raw >> 56) & 0xFF,
                fmc=raw & 0xFF,
            )
        if cpuid_fam_id in (0, CPUID_FAMILY_MILAN_GENOA):
            return cls(
                boot_loader=raw & 0xFF,
                tee=(raw >> 8) & 0xFF,
                snp=(raw >> 48) & 0xFF,
                microcode=(raw >> 56) & 0xFF,
            )
        raise VerificationError(
            "report_malformed", f"unsupported SEV-SNP CPUID family 0x{cpuid_fam_id:02x}"
        )

    def meets(self, floor: TcbVersion) -> bool:
        return (
            self.boot_loader >= floor.boot_loader
            and self.tee >= floor.tee
            and self.snp >= floor.snp
            and self.microcode >= floor.microcode
            and self.fmc >= floor.fmc
        )


# Shadow floor = what Cathedral's production Genoa hotels report today
# (c46-sealed-2 on 2026-11-19: bl 12, tee 0, snp 28, ucode 88). #3709 proposed
# snp >= 30, which rejects every production report. The cutover floor is an
# owner decision against AMD's current SEV-SNP bulletins (design §11); raise it
# here, in a release, once Cathedral's hotels run the required firmware.
GENOA_TCB_FLOOR = TcbVersion(boot_loader=12, tee=0, snp=28, microcode=88)

# AMD VCEK X.509 extensions (AMD SEV-SNP VCEK spec).
_VCEK_OID = "1.3.6.1.4.1.3704.1."
_VCEK_TCB_OIDS = {
    "boot_loader": _VCEK_OID + "3.1",
    "tee": _VCEK_OID + "3.2",
    "snp": _VCEK_OID + "3.3",
    "microcode": _VCEK_OID + "3.8",
}
_VCEK_FMC_OID = _VCEK_OID + "3.9"
_VCEK_HWID_OID = _VCEK_OID + "4"


@dataclass(frozen=True)
class SnpReport:
    raw: bytes
    version: int
    policy: int
    vmpl: int
    signature_algo: int
    current_tcb: TcbVersion
    reported_tcb: TcbVersion
    committed_tcb: TcbVersion
    launch_tcb: TcbVersion
    report_data: bytes
    measurement: bytes
    host_data: bytes
    chip_id: bytes
    signature_r: int
    signature_s: int
    cpuid_fam_id: int = 0


def parse_report(raw: bytes) -> SnpReport:
    if len(raw) < REPORT_MIN_BYTES:
        raise VerificationError(
            "report_malformed", f"SEV-SNP report is {len(raw)} bytes"
        )
    version, _guest_svn, policy = struct.unpack_from("<IIQ", raw, 0x00)
    if version < 2:
        raise VerificationError("report_malformed", f"report version {version}")
    vmpl, signature_algo = struct.unpack_from("<II", raw, 0x30)
    cpuid_fam_id = raw[0x188] if version >= 3 else 0
    (current,) = struct.unpack_from("<Q", raw, 0x38)
    (reported,) = struct.unpack_from("<Q", raw, 0x180)
    (committed,) = struct.unpack_from("<Q", raw, 0x1E0)
    (launch,) = struct.unpack_from("<Q", raw, 0x1F8)
    return SnpReport(
        raw=raw,
        version=version,
        policy=policy,
        vmpl=vmpl,
        signature_algo=signature_algo,
        current_tcb=TcbVersion.from_u64(current, cpuid_fam_id=cpuid_fam_id),
        reported_tcb=TcbVersion.from_u64(reported, cpuid_fam_id=cpuid_fam_id),
        committed_tcb=TcbVersion.from_u64(committed, cpuid_fam_id=cpuid_fam_id),
        launch_tcb=TcbVersion.from_u64(launch, cpuid_fam_id=cpuid_fam_id),
        report_data=raw[0x50:0x90],
        measurement=raw[0x90:0xC0],
        host_data=raw[0xC0:0xE0],
        chip_id=raw[0x1A0:0x1E0],
        # ECDSA r and s: 72-byte little-endian, zero-padded above 48 bytes.
        signature_r=int.from_bytes(raw[0x2A0:0x2E8], "little"),
        signature_s=int.from_bytes(raw[0x2E8:0x330], "little"),
        cpuid_fam_id=cpuid_fam_id,
    )


def _verify_signed_by(
    child: x509.Certificate, issuer: x509.Certificate, label: str
) -> None:
    pub = issuer.public_key()
    hash_alg = child.signature_hash_algorithm
    if hash_alg is None:
        raise VerificationError("amd_chain_invalid", f"{label}: no hash algorithm")
    try:
        if isinstance(pub, rsa.RSAPublicKey):
            params = child.signature_algorithm_parameters
            pad = params if isinstance(params, padding.PSS) else padding.PKCS1v15()
            pub.verify(child.signature, child.tbs_certificate_bytes, pad, hash_alg)
        elif isinstance(pub, ec.EllipticCurvePublicKey):
            pub.verify(child.signature, child.tbs_certificate_bytes, ec.ECDSA(hash_alg))
        else:
            raise VerificationError("amd_chain_invalid", f"{label}: key type")
    except InvalidSignature as exc:
        raise VerificationError("amd_chain_invalid", f"{label}: bad signature") from exc


@dataclass(frozen=True)
class AmdCertificates:
    ark: x509.Certificate
    ask: x509.Certificate
    vcek: x509.Certificate


def load_evidence_certificates(amd: Mapping[str, Any]) -> AmdCertificates:
    """Read ``evidence.amd.certificates`` (ASK+ARK PEM, VCEK DER base64)."""
    certs = amd.get("certificates")
    if not isinstance(certs, Mapping):
        raise VerificationError("amd_chain_invalid", "evidence has no certificates")
    try:
        chain = x509.load_pem_x509_certificates(str(certs["cert_chain_pem"]).encode())
        vcek = x509.load_der_x509_certificate(
            base64.b64decode(str(certs["vcek_der_b64"]), validate=True)
        )
    except (KeyError, ValueError, binascii.Error) as exc:
        raise VerificationError("amd_chain_invalid", "unreadable certificates") from exc
    ark = [c for c in chain if c.subject == c.issuer]
    ask = [c for c in chain if c.subject != c.issuer]
    if len(ark) != 1 or len(ask) != 1:
        raise VerificationError("amd_chain_invalid", "chain must be ASK + ARK")
    return AmdCertificates(ark=ark[0], ask=ask[0], vcek=vcek)


def verify_chain_and_report(
    report: SnpReport,
    certs: AmdCertificates,
    *,
    pinned_ark_sha256: str,
    now: datetime,
) -> None:
    ark_fp = hashlib.sha256(certs.ark.public_bytes(serialization.Encoding.DER))
    if ark_fp.hexdigest() != pinned_ark_sha256:
        raise VerificationError("amd_ark_mismatch", ark_fp.hexdigest())
    for label, cert in (("ARK", certs.ark), ("ASK", certs.ask), ("VCEK", certs.vcek)):
        if not cert.not_valid_before_utc <= now <= cert.not_valid_after_utc:
            raise VerificationError("amd_chain_invalid", f"{label} not valid now")
    _verify_signed_by(certs.ark, certs.ark, "ARK self")
    _verify_signed_by(certs.ask, certs.ark, "ASK<-ARK")
    _verify_signed_by(certs.vcek, certs.ask, "VCEK<-ASK")
    verify_vcek_matches_report(certs.vcek, report)
    if report.signature_algo != SIG_ALGO_ECDSA_P384_SHA384:
        raise VerificationError(
            "report_signature_invalid", f"signature_algo {report.signature_algo}"
        )
    vcek_pub = certs.vcek.public_key()
    if not isinstance(vcek_pub, ec.EllipticCurvePublicKey):
        raise VerificationError("amd_chain_invalid", "VCEK is not ECDSA")
    try:
        vcek_pub.verify(
            encode_dss_signature(report.signature_r, report.signature_s),
            report.raw[:SIGNED_BODY_END],
            ec.ECDSA(hashes.SHA384()),
        )
    except InvalidSignature as exc:
        raise VerificationError(
            "report_signature_invalid", "report not signed by VCEK"
        ) from exc


def _der_small_int(raw: bytes) -> int:
    # DER INTEGER with a one-byte length: 02 <len> <big-endian bytes>.
    if len(raw) < 3 or raw[0] != 0x02 or raw[1] != len(raw) - 2:
        raise VerificationError("amd_chain_invalid", "VCEK TCB extension not INTEGER")
    return int.from_bytes(raw[2:], "big")


def verify_vcek_matches_report(vcek: x509.Certificate, report: SnpReport) -> None:
    """The VCEK is derived for one chip and one TCB; both must be the report's."""
    exts = {e.oid.dotted_string: e.value for e in vcek.extensions}
    tcb_oids = dict(_VCEK_TCB_OIDS)
    if report.cpuid_fam_id == CPUID_FAMILY_TURIN:
        tcb_oids["fmc"] = _VCEK_FMC_OID
    for name, oid in tcb_oids.items():
        value = exts.get(oid)
        if not isinstance(value, x509.UnrecognizedExtension):
            raise VerificationError("amd_chain_invalid", f"VCEK has no {name} TCB")
        if _der_small_int(value.value) != getattr(report.reported_tcb, name):
            raise VerificationError(
                "amd_chain_invalid", f"VCEK {name} TCB differs from reported TCB"
            )
    hwid = exts.get(_VCEK_HWID_OID)
    if not isinstance(hwid, x509.UnrecognizedExtension):
        raise VerificationError("amd_chain_invalid", "VCEK is for another chip")
    hwid_matches = hwid.value == report.chip_id or (
        report.cpuid_fam_id == CPUID_FAMILY_TURIN
        and len(hwid.value) == 8
        and report.chip_id == hwid.value + b"\x00" * 56
    )
    if not hwid_matches:
        raise VerificationError("amd_chain_invalid", "VCEK is for another chip")


def verify_posture(report: SnpReport, *, tcb_floor: TcbVersion) -> None:
    if report.policy & POLICY_DEBUG_BIT:
        raise VerificationError("snp_posture_rejected", "debug policy enabled")
    if report.policy & POLICY_MIGRATE_MA_BIT:
        raise VerificationError("snp_posture_rejected", "migration agent allowed")
    if report.vmpl != 0:
        raise VerificationError("snp_posture_rejected", f"VMPL {report.vmpl}")
    for label, tcb in (
        ("current", report.current_tcb),
        ("reported", report.reported_tcb),
        ("committed", report.committed_tcb),
    ):
        # LAUNCH_TCB is not compared: production reports encode it differently
        # (0x0f on c46-sealed-2), and REPORTED_TCB is what the VCEK binds.
        if not tcb.meets(tcb_floor):
            raise VerificationError(
                "snp_posture_rejected", f"{label} TCB {tcb} below {tcb_floor}"
            )
