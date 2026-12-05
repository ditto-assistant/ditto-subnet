"""Offline AMD SEV-SNP & Cathedral attestation verifier for SN118 validators.

Verifies that a scored run executed inside an approved Dedicated Cathedral AMD
SEV-SNP hotel and that the chip-signed ``REPORT_DATA`` cryptographically binds:

1. Authentic AMD silicon: X.509 chain ``ARK -> ASK -> VCEK`` against a pinned
   ``ARK`` SHA-256 fingerprint, plus ECDSA-P384 verification over report bytes
   ``0x000..0x2A0`` (AMD SEV-SNP v2/v3 ABI little-endian ``r, s`` scalars).
2. Safe guest posture: non-debug policy (``policy & (1 << 19) == 0``), no
   migration agent (``policy & (1 << 18) == 0``), ``VMPL == 0``, and Genoa TCB
   floor (``bl >= 12, tee >= 0, snp >= 30, ucode >= 88``) across current,
   reported, committed, and launch TCB values.
3. Approved measurement: Ed25519 signature and time-window verification of
   Cathedral's ``cathedral_sealed_hotels_v1`` signed measurements list against
   a pinned public key, matching ``hotel_id``, ``chip_id``, and ``measurement``.
4. Execution commitment: ``REPORT_DATA == H || nonce_32B`` where ``H`` is the
   byte-identical domain-separated SHA-256 commitment computed in Go by
   ``services/dittobench-api/internal/enclaveattest`` over the scored agent
   image, dataset, dueling slice, seed, egress policy, relay receipt set, and
   canonical micro-scaled score summary.
5. Optional gapless guest receipt chain verification (sequence ``1..n`` signed
   by the guest key bound to the attestation).

Zero network I/O is performed here: all certificates, trusted keys, and signed
measurement releases are supplied offline by the caller.
"""

from __future__ import annotations

import base64
import hashlib
import json
import math
import struct
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from cryptography import x509
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, ed25519, padding, rsa
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature

ENCLAVE_ATTESTATION_SCHEMA = "ditto.sn118.enclave_attestation.v1"
ENCLAVE_COMMITMENT_DOMAIN = "ditto.sn118.enclave_score_commitment.v1"
SCORE_DIGEST_DOMAIN = "ditto.sn118.score_report_summary.v1"
RELAY_DIGEST_DOMAIN = "ditto.sn118.relay_receipt_set.v1"
SIGNED_MEASUREMENTS_SCHEMA = "cathedral_sealed_hotels_v1"

# AMD Genoa ARK SHA-256 fingerprint (DER bytes) published by AMD KDS & Cathedral.
DEFAULT_AMD_GENOA_ARK_SHA256 = (
    "4c6598d19c18719c5dfd4a7d335f674e5bfe1d8f800cea2cf270c10d103db2f1"
)
# Cathedral interim signing key `sealed-hotels-local-1` (until AWS KMS cutover).
DEFAULT_CATHEDRAL_MEASUREMENTS_PUBKEY_HEX = (
    "fce2eb94433c0d0766be0c9c186de252e7fa99d6956ff1850f3159af6002e358"
)

SEV_SNP_REPORT_MIN_BYTES = 1184
SEV_SNP_SIGNED_BODY_END = 0x2A0
SEV_SNP_SIG_ALGO_ECDSA_P384_SHA384 = 1
SEV_SNP_POLICY_DEBUG_BIT = 1 << 19
SEV_SNP_POLICY_MIGRATE_MA_BIT = 1 << 18


class EnclaveAttestationError(ValueError):
    """Raised when an AMD SEV-SNP enclave attestation fails verification."""

    def __init__(self, message: str, *, code: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class TcbVersion:
    """AMD SEV-SNP 64-bit TCB_VERSION field (Genoa layout)."""

    boot_loader: int
    tee: int
    snp: int
    microcode: int

    @classmethod
    def from_u64(cls, raw: int) -> TcbVersion:
        return cls(
            boot_loader=raw & 0xFF,
            tee=(raw >> 8) & 0xFF,
            snp=(raw >> 48) & 0xFF,
            microcode=(raw >> 56) & 0xFF,
        )

    def meets_floor(self, floor: TcbVersion) -> bool:
        return (
            self.boot_loader >= floor.boot_loader
            and self.tee >= floor.tee
            and self.snp >= floor.snp
            and self.microcode >= floor.microcode
        )


DEFAULT_GENOA_TCB_FLOOR = TcbVersion(boot_loader=12, tee=0, snp=30, microcode=88)


@dataclass(frozen=True)
class SevSnpReport:
    """Parsed fields of an AMD SEV-SNP v2/v3 attestation report."""

    raw: bytes
    version: int
    guest_svn: int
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

    @property
    def measurement_hex(self) -> str:
        return self.measurement.hex()

    @property
    def chip_id_hex(self) -> str:
        return self.chip_id.hex()

    @property
    def report_data_hex(self) -> str:
        return self.report_data.hex()


def parse_sev_snp_report(raw: bytes) -> SevSnpReport:
    """Parse an AMD SEV-SNP v2/v3 binary attestation report (1184+ bytes)."""
    if len(raw) < SEV_SNP_REPORT_MIN_BYTES:
        raise EnclaveAttestationError(
            f"SEV-SNP report truncated: {len(raw)} < {SEV_SNP_REPORT_MIN_BYTES} bytes",
            code="sev_snp_report_truncated",
        )
    version, guest_svn, policy = struct.unpack_from("<IIQ", raw, 0x00)
    if version < 2:
        raise EnclaveAttestationError(
            f"unsupported SEV-SNP report version {version}",
            code="sev_snp_report_version",
        )
    vmpl, signature_algo = struct.unpack_from("<II", raw, 0x30)
    (current_tcb_u64,) = struct.unpack_from("<Q", raw, 0x38)
    report_data = raw[0x50:0x90]
    measurement = raw[0x90:0xC0]
    host_data = raw[0xC0:0xE0]
    (reported_tcb_u64,) = struct.unpack_from("<Q", raw, 0x180)
    chip_id = raw[0x1A0:0x1E0]
    (committed_tcb_u64,) = struct.unpack_from("<Q", raw, 0x1E0)
    (launch_tcb_u64,) = struct.unpack_from("<Q", raw, 0x1F8)

    # AMD SEV-SNP ABI: ECDSA-P384 r and s are 72-byte little-endian unsigned ints
    # at 0x2A0 and 0x2E8 (zero-padded above 48 bytes).
    r_bytes = raw[0x2A0:0x2E8]
    s_bytes = raw[0x2E8:0x330]
    sig_r = int.from_bytes(r_bytes, "little")
    sig_s = int.from_bytes(s_bytes, "little")
    return SevSnpReport(
        raw=raw,
        version=version,
        guest_svn=guest_svn,
        policy=policy,
        vmpl=vmpl,
        signature_algo=signature_algo,
        current_tcb=TcbVersion.from_u64(current_tcb_u64),
        reported_tcb=TcbVersion.from_u64(reported_tcb_u64),
        committed_tcb=TcbVersion.from_u64(committed_tcb_u64),
        launch_tcb=TcbVersion.from_u64(launch_tcb_u64),
        report_data=report_data,
        measurement=measurement,
        host_data=host_data,
        chip_id=chip_id,
        signature_r=sig_r,
        signature_s=sig_s,
    )


def _is_lower_hex64(value: str) -> bool:
    return len(value) == 64 and all(c in "0123456789abcdef" for c in value)


def _scale_micros(value: float, name: str) -> int:
    if not math.isfinite(value):
        raise EnclaveAttestationError(
            f"non-finite {name}: {value!r}", code="commitment_invalid_float"
        )
    # Match Go math.Round(v * 1_000_000) (round half away from zero).
    scaled = value * 1_000_000.0
    if scaled >= 0:
        return int(math.floor(scaled + 0.5))
    return int(math.ceil(scaled - 0.5))


def _canonical_json_bytes(obj: Mapping[str, Any]) -> bytes:
    raw = json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return (
        raw.replace("&", "\\u0026")
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
        .encode("utf-8")
    )


def compute_score_report_sha256(
    *,
    run_id: str,
    seed: int | str,
    bench_version: int,
    composite: float,
    composite_stderr: float,
    tool_mean: float,
    memory_mean: float,
    n: int,
    base_evidence_sha256: str = "",
    dataset_sha256: str = "",
) -> str:
    """Byte-identical counterpart to Go ``enclaveattest.ComputeScoreReportSHA256``."""
    if not run_id.strip():
        raise EnclaveAttestationError(
            "score report missing run_id", code="commitment_missing_field"
        )
    payload = {
        "base_evidence_sha256": base_evidence_sha256.strip().lower(),
        "bench_version": int(bench_version),
        "composite_micros": _scale_micros(float(composite), "composite"),
        "composite_stderr_micros": _scale_micros(
            float(composite_stderr), "composite_stderr"
        ),
        "dataset_sha256": dataset_sha256.strip().lower(),
        "domain": SCORE_DIGEST_DOMAIN,
        "memory_mean_micros": _scale_micros(float(memory_mean), "memory_mean"),
        "n": int(n),
        "run_id": run_id,
        "seed": str(seed).strip(),
        "tool_mean_micros": _scale_micros(float(tool_mean), "tool_mean"),
    }
    return hashlib.sha256(_canonical_json_bytes(payload)).hexdigest()


def compute_relay_receipt_set_sha256(receipt_digests: Sequence[str]) -> str:
    """Match Go ``enclaveattest.ComputeRelayReceiptSetSHA256`` byte-for-byte."""
    unique = sorted({d.strip().lower() for d in receipt_digests if d and d.strip()})
    payload = {"domain": RELAY_DIGEST_DOMAIN, "receipts": unique}
    return hashlib.sha256(_canonical_json_bytes(payload)).hexdigest()


@dataclass(frozen=True)
class EnclaveCommitmentInputs:
    bench_version: int
    agent_id: str
    screened_image_sha256: str
    dataset_sha256: str
    dueling_slice_sha256: str
    seed: str
    egress_policy_sha256: str
    relay_receipt_set_sha256: str
    score_report_sha256: str


def compute_enclave_commitment(inputs: EnclaveCommitmentInputs) -> str:
    """Byte-identical counterpart to Go ``enclaveattest.ComputeCommitment``."""
    if inputs.bench_version <= 0:
        raise EnclaveAttestationError(
            "bench_version must be positive", code="commitment_invalid_field"
        )
    if not inputs.seed.strip():
        raise EnclaveAttestationError(
            "seed is required", code="commitment_invalid_field"
        )
    img = inputs.screened_image_sha256.strip().lower()
    ds = inputs.dataset_sha256.strip().lower()
    sl = inputs.dueling_slice_sha256.strip().lower()
    egress = inputs.egress_policy_sha256.strip().lower()
    relay = inputs.relay_receipt_set_sha256.strip().lower()
    score = inputs.score_report_sha256.strip().lower()
    for field_name, val in (
        ("screened_image_sha256", img),
        ("dataset_sha256", ds),
        ("egress_policy_sha256", egress),
        ("relay_receipt_set_sha256", relay),
        ("score_report_sha256", score),
    ):
        if not _is_lower_hex64(val):
            raise EnclaveAttestationError(
                f"{field_name} must be 64 lowercase hex chars",
                code="commitment_invalid_hash",
            )
    if sl and not _is_lower_hex64(sl):
        raise EnclaveAttestationError(
            "dueling_slice_sha256 must be empty or 64 lowercase hex chars",
            code="commitment_invalid_hash",
        )
    payload = {
        "agent_id": inputs.agent_id.strip(),
        "bench_version": int(inputs.bench_version),
        "dataset_sha256": ds,
        "domain": ENCLAVE_COMMITMENT_DOMAIN,
        "dueling_slice_sha256": sl,
        "egress_policy_sha256": egress,
        "relay_receipt_set_sha256": relay,
        "score_report_sha256": score,
        "screened_image_sha256": img,
        "seed": inputs.seed.strip(),
    }
    return hashlib.sha256(_canonical_json_bytes(payload)).hexdigest()


def _verify_cert_signed_by(
    child: x509.Certificate, issuer: x509.Certificate, *, label: str
) -> None:
    pub = issuer.public_key()
    sig = child.signature
    tbs = child.tbs_certificate_bytes
    hash_alg = child.signature_hash_algorithm
    if hash_alg is None:
        raise EnclaveAttestationError(
            f"{label}: missing signature hash algorithm", code="amd_chain_invalid"
        )
    try:
        if isinstance(pub, rsa.RSAPublicKey):
            if isinstance(child.signature_algorithm_parameters, padding.PSS):
                pub.verify(sig, tbs, child.signature_algorithm_parameters, hash_alg)
            else:
                pub.verify(sig, tbs, padding.PKCS1v15(), hash_alg)
        elif isinstance(pub, ec.EllipticCurvePublicKey):
            pub.verify(sig, tbs, ec.ECDSA(hash_alg))
        else:
            raise EnclaveAttestationError(
                f"{label}: unsupported issuer public key type", code="amd_chain_invalid"
            )
    except InvalidSignature as exc:
        raise EnclaveAttestationError(
            f"{label}: X.509 certificate signature invalid", code="amd_chain_invalid"
        ) from exc


def verify_amd_cert_chain_and_report_signature(
    report: SevSnpReport,
    *,
    ark_cert: x509.Certificate,
    ask_cert: x509.Certificate,
    vcek_cert: x509.Certificate,
    pinned_ark_sha256: str = DEFAULT_AMD_GENOA_ARK_SHA256,
    now: datetime | None = None,
) -> None:
    """Verify pinned ARK -> ASK -> VCEK -> AMD SEV-SNP ECDSA-P384 signature."""
    ark_der = ark_cert.public_bytes(serialization.Encoding.DER)
    actual_ark = hashlib.sha256(ark_der).hexdigest()
    if actual_ark != pinned_ark_sha256.strip().lower():
        raise EnclaveAttestationError(
            f"ARK fingerprint mismatch: got {actual_ark}, want {pinned_ark_sha256}",
            code="amd_ark_mismatch",
        )
    check_at = now or datetime.now(UTC)
    if check_at.tzinfo is None or check_at.utcoffset() is None:
        raise EnclaveAttestationError(
            "certificate check time must be timezone-aware",
            code="amd_chain_invalid",
        )
    for label, cert in (("ASK", ask_cert), ("VCEK", vcek_cert)):
        if cert.not_valid_before_utc > check_at or cert.not_valid_after_utc < check_at:
            raise EnclaveAttestationError(
                f"{label} certificate outside validity window at "
                f"{check_at.isoformat()}",
                code="amd_chain_invalid",
            )
    _verify_cert_signed_by(ark_cert, ark_cert, label="ARK self-signature")
    _verify_cert_signed_by(ask_cert, ark_cert, label="ASK->ARK")
    _verify_cert_signed_by(vcek_cert, ask_cert, label="VCEK->ASK")

    if report.signature_algo != SEV_SNP_SIG_ALGO_ECDSA_P384_SHA384:
        raise EnclaveAttestationError(
            f"unexpected SEV-SNP signature_algo {report.signature_algo}",
            code="sev_snp_signature_algo",
        )
    vcek_pub = vcek_cert.public_key()
    if not isinstance(vcek_pub, ec.EllipticCurvePublicKey):
        raise EnclaveAttestationError(
            "VCEK public key is not ECDSA", code="amd_vcek_key_type"
        )
    der_sig = encode_dss_signature(report.signature_r, report.signature_s)
    try:
        vcek_pub.verify(
            der_sig,
            report.raw[:SEV_SNP_SIGNED_BODY_END],
            ec.ECDSA(hashes.SHA384()),
        )
    except InvalidSignature as exc:
        raise EnclaveAttestationError(
            "SEV-SNP report signature invalid under VCEK",
            code="sev_snp_signature_invalid",
        ) from exc


def verify_sev_snp_posture(
    report: SevSnpReport,
    *,
    tcb_floor: TcbVersion = DEFAULT_GENOA_TCB_FLOOR,
) -> None:
    """Verify non-debug, non-migration policy, VMPL=0, and Genoa TCB floor."""
    if report.policy & SEV_SNP_POLICY_DEBUG_BIT:
        raise EnclaveAttestationError(
            f"SEV-SNP guest has debug policy enabled (policy=0x{report.policy:x})",
            code="sev_snp_debug_enabled",
        )
    if report.policy & SEV_SNP_POLICY_MIGRATE_MA_BIT:
        raise EnclaveAttestationError(
            f"SEV-SNP guest allows migration agent (policy=0x{report.policy:x})",
            code="sev_snp_migration_agent_enabled",
        )
    if report.vmpl != 0:
        raise EnclaveAttestationError(
            f"SEV-SNP report VMPL must be 0, got {report.vmpl}",
            code="sev_snp_nonzero_vmpl",
        )
    for label, tcb in (
        ("current_tcb", report.current_tcb),
        ("reported_tcb", report.reported_tcb),
        ("committed_tcb", report.committed_tcb),
        ("launch_tcb", report.launch_tcb),
    ):
        if not tcb.meets_floor(tcb_floor):
            raise EnclaveAttestationError(
                f"{label} {tcb} is below required Genoa TCB floor {tcb_floor}",
                code="sev_snp_tcb_below_floor",
            )


def verify_approved_measurements_release(
    release: Mapping[str, Any],
    *,
    pinned_pubkey_hex: str = DEFAULT_CATHEDRAL_MEASUREMENTS_PUBKEY_HEX,
    now: datetime | None = None,
) -> Mapping[str, Any]:
    """Verify Cathedral's Ed25519-signed ``cathedral_sealed_hotels_v1`` release."""
    if release.get("schema") != SIGNED_MEASUREMENTS_SCHEMA:
        raise EnclaveAttestationError(
            f"unexpected measurements schema {release.get('schema')!r}",
            code="measurements_schema_invalid",
        )
    sig_obj = release.get("signature")
    if not isinstance(sig_obj, Mapping) or sig_obj.get("algorithm") != "ed25519":
        raise EnclaveAttestationError(
            "measurements release missing ed25519 signature",
            code="measurements_signature_missing",
        )
    sig_b64 = sig_obj.get("value_base64")
    if not isinstance(sig_b64, str) or not sig_b64:
        raise EnclaveAttestationError(
            "measurements signature value_base64 missing",
            code="measurements_signature_missing",
        )
    unsigned = {k: v for k, v in release.items() if k != "signature"}
    canonical = json.dumps(
        unsigned, sort_keys=True, separators=(",", ":"), ensure_ascii=True
    ).encode("ascii")
    try:
        pub = ed25519.Ed25519PublicKey.from_public_bytes(
            bytes.fromhex(pinned_pubkey_hex.strip())
        )
        pub.verify(base64.b64decode(sig_b64), canonical)
    except (ValueError, InvalidSignature) as exc:
        raise EnclaveAttestationError(
            "approved measurements Ed25519 signature invalid",
            code="measurements_signature_invalid",
        ) from exc

    check_at = now or datetime.now(UTC)
    if check_at.tzinfo is None or check_at.utcoffset() is None:
        raise EnclaveAttestationError(
            "measurements check time must be timezone-aware",
            code="measurements_malformed",
        )

    def _parse_release_time(field: str) -> datetime:
        raw_ts = str(release.get(field, "")).replace("Z", "+00:00")
        try:
            parsed = datetime.fromisoformat(raw_ts)
        except ValueError as exc:
            raise EnclaveAttestationError(
                f"measurements release has invalid {field}: {raw_ts!r}",
                code="measurements_malformed",
            ) from exc
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            raise EnclaveAttestationError(
                f"measurements release {field} must be timezone-aware",
                code="measurements_malformed",
            )
        return parsed

    valid_from = _parse_release_time("valid_from")
    valid_until = _parse_release_time("valid_until")
    if check_at < valid_from or check_at > valid_until:
        raise EnclaveAttestationError(
            f"approved measurements release outside validity window "
            f"[{valid_from.isoformat()}, {valid_until.isoformat()}]",
            code="measurements_expired",
        )
    hotels = release.get("hotels")
    if not isinstance(hotels, Mapping):
        raise EnclaveAttestationError(
            "approved measurements release missing hotels map",
            code="measurements_malformed",
        )
    return hotels


def verify_guest_receipt_chain(
    receipts: Sequence[Mapping[str, Any]],
    *,
    guest_pubkey_hex: str,
) -> None:
    """Verify an ordered, gapless (1..n) guest-signed receipt chain."""
    if not receipts:
        raise EnclaveAttestationError(
            "guest receipt chain is empty", code="guest_receipts_empty"
        )
    pub = ed25519.Ed25519PublicKey.from_public_bytes(
        bytes.fromhex(guest_pubkey_hex.strip())
    )
    for expected_seq, entry in enumerate(receipts, start=1):
        seq = entry.get("room_sequence")
        if seq != expected_seq:
            raise EnclaveAttestationError(
                f"guest receipt sequence gap: got {seq!r}, want {expected_seq}",
                code="guest_receipt_sequence_gap",
            )
        sig_b64 = entry.get("signature_b64")
        if not isinstance(sig_b64, str) or not sig_b64:
            raise EnclaveAttestationError(
                f"guest receipt {expected_seq} missing signature_b64",
                code="guest_receipt_unsigned",
            )
        unsigned = {k: v for k, v in entry.items() if k != "signature_b64"}
        canonical = _canonical_json_bytes(unsigned)
        try:
            pub.verify(base64.b64decode(sig_b64), canonical)
        except (ValueError, InvalidSignature) as exc:
            raise EnclaveAttestationError(
                f"guest receipt {expected_seq} signature invalid",
                code="guest_receipt_signature_invalid",
            ) from exc


@dataclass(frozen=True)
class EnclaveVerificationResult:
    passed: bool
    code: str
    detail: str
    hotel_id: str | None = None
    measurement: str | None = None
    commitment_sha256: str | None = None


def verify_enclave_attestation(
    *,
    evidence: Mapping[str, Any],
    score_report_fields: Mapping[str, Any],
    expected_agent_id: str,
    expected_screened_image_sha256: str,
    expected_dataset_sha256: str,
    expected_dueling_slice_sha256: str,
    expected_seed: str,
    expected_egress_policy_sha256: str,
    expected_relay_receipt_set_sha256: str,
    ark_cert: x509.Certificate,
    ask_cert: x509.Certificate,
    vcek_cert: x509.Certificate,
    approved_measurements_release: Mapping[str, Any],
    pinned_ark_sha256: str = DEFAULT_AMD_GENOA_ARK_SHA256,
    pinned_measurements_pubkey_hex: str = DEFAULT_CATHEDRAL_MEASUREMENTS_PUBKEY_HEX,
    tcb_floor: TcbVersion = DEFAULT_GENOA_TCB_FLOOR,
    now: datetime | None = None,
) -> EnclaveVerificationResult:
    """Full offline verification of a Dedicated Hotel enclave scoring receipt."""
    if evidence.get("schema") != ENCLAVE_ATTESTATION_SCHEMA:
        raise EnclaveAttestationError(
            f"unsupported enclave attestation schema {evidence.get('schema')!r}",
            code="enclave_schema_invalid",
        )
    report_b64 = evidence.get("report_b64")
    if not isinstance(report_b64, str) or not report_b64:
        raise EnclaveAttestationError(
            "missing report_b64 in enclave evidence", code="enclave_report_missing"
        )
    try:
        raw_report = base64.b64decode(report_b64, validate=True)
    except ValueError as exc:
        raise EnclaveAttestationError(
            "report_b64 is not valid base64", code="enclave_report_malformed"
        ) from exc

    report = parse_sev_snp_report(raw_report)
    verify_amd_cert_chain_and_report_signature(
        report,
        ark_cert=ark_cert,
        ask_cert=ask_cert,
        vcek_cert=vcek_cert,
        pinned_ark_sha256=pinned_ark_sha256,
        now=now,
    )
    verify_sev_snp_posture(report, tcb_floor=tcb_floor)

    hotels = verify_approved_measurements_release(
        approved_measurements_release,
        pinned_pubkey_hex=pinned_measurements_pubkey_hex,
        now=now,
    )
    hotel_id = str(evidence.get("hotel_id") or "").strip()
    hotel_entry = hotels.get(hotel_id)
    if not isinstance(hotel_entry, Mapping):
        raise EnclaveAttestationError(
            f"hotel {hotel_id!r} not in approved measurements release",
            code="hotel_not_approved",
        )
    expected_chip_id = str(hotel_entry.get("chip_id") or "").strip().lower()
    if report.chip_id_hex != expected_chip_id:
        raise EnclaveAttestationError(
            f"chip_id mismatch for hotel {hotel_id!r}", code="chip_id_mismatch"
        )
    approved_set = {
        str(m).strip().lower() for m in (hotel_entry.get("measurements") or ())
    }
    if report.measurement_hex not in approved_set:
        raise EnclaveAttestationError(
            f"measurement {report.measurement_hex} not approved for hotel {hotel_id!r}",
            code="measurement_not_approved",
        )

    auth_agent_id = expected_agent_id.strip()
    if not auth_agent_id:
        raise EnclaveAttestationError(
            "expected_agent_id is required", code="expected_input_missing"
        )
    claimed_agent_id = str(evidence.get("agent_id") or "").strip()
    if claimed_agent_id and claimed_agent_id != auth_agent_id:
        raise EnclaveAttestationError(
            f"evidence agent_id {claimed_agent_id!r} does not match expected "
            f"{auth_agent_id!r}",
            code="evidence_claim_mismatch",
        )
    auth_seed = str(expected_seed).strip()
    if str(score_report_fields.get("seed", "")).strip() != auth_seed:
        raise EnclaveAttestationError(
            "score report seed does not match expected validator seed",
            code="evidence_claim_mismatch",
        )
    for claim_field, expected_val in (
        ("screened_image_sha256", expected_screened_image_sha256.strip().lower()),
        ("dataset_sha256", expected_dataset_sha256.strip().lower()),
        ("dueling_slice_sha256", expected_dueling_slice_sha256.strip().lower()),
        ("egress_policy_sha256", expected_egress_policy_sha256.strip().lower()),
        ("relay_receipt_set_sha256", expected_relay_receipt_set_sha256.strip().lower()),
    ):
        claimed = str(evidence.get(claim_field) or "").strip().lower()
        if claimed and claimed != expected_val:
            raise EnclaveAttestationError(
                f"evidence {claim_field} {claimed!r} does not match expected "
                f"{expected_val!r}",
                code="evidence_claim_mismatch",
            )

    score_sha = compute_score_report_sha256(
        run_id=str(score_report_fields["run_id"]),
        seed=auth_seed,
        bench_version=int(score_report_fields["bench_version"]),
        composite=float(score_report_fields["composite"]),
        composite_stderr=float(score_report_fields.get("composite_stderr") or 0.0),
        tool_mean=float(score_report_fields["tool_mean"]),
        memory_mean=float(score_report_fields["memory_mean"]),
        n=int(score_report_fields["n"]),
        base_evidence_sha256=str(score_report_fields.get("base_evidence_sha256") or ""),
        dataset_sha256=expected_dataset_sha256,
    )
    commitment = compute_enclave_commitment(
        EnclaveCommitmentInputs(
            bench_version=int(score_report_fields["bench_version"]),
            agent_id=auth_agent_id,
            screened_image_sha256=expected_screened_image_sha256,
            dataset_sha256=expected_dataset_sha256,
            dueling_slice_sha256=expected_dueling_slice_sha256,
            seed=auth_seed,
            egress_policy_sha256=expected_egress_policy_sha256,
            relay_receipt_set_sha256=expected_relay_receipt_set_sha256,
            score_report_sha256=score_sha,
        )
    )
    nonce_hex = str(evidence.get("nonce_hex") or "").strip().lower()
    if not _is_lower_hex64(nonce_hex):
        raise EnclaveAttestationError(
            "nonce_hex must be 64 lowercase hex chars", code="nonce_invalid"
        )
    expected_report_data = commitment + nonce_hex
    if report.report_data_hex != expected_report_data:
        raise EnclaveAttestationError(
            f"REPORT_DATA mismatch: got {report.report_data_hex}, "
            f"want {expected_report_data}",
            code="report_data_mismatch",
        )

    return EnclaveVerificationResult(
        passed=True,
        code="verified",
        detail=f"verified SEV-SNP enclave attestation for hotel={hotel_id}",
        hotel_id=hotel_id,
        measurement=report.measurement_hex,
        commitment_sha256=commitment,
    )


def load_amd_cert_chain_pem(
    pem_bytes: bytes,
) -> tuple[x509.Certificate, x509.Certificate, x509.Certificate]:
    """Load an offline ``[VCEK, ASK, ARK]`` or ``[ARK, ASK, VCEK]`` PEM bundle."""
    certs = x509.load_pem_x509_certificates(pem_bytes)
    if len(certs) != 3:
        raise EnclaveAttestationError(
            f"AMD cert bundle must contain exactly 3 certs (ARK, ASK, VCEK), "
            f"got {len(certs)}",
            code="amd_chain_incomplete",
        )
    # Identify root (self-signed), intermediate (issuer == root), leaf (VCEK).
    ark = next((c for c in certs if c.subject == c.issuer), None)
    if ark is None:
        raise EnclaveAttestationError(
            "AMD cert bundle has no self-signed ARK root", code="amd_chain_invalid"
        )
    remaining = [c for c in certs if c is not ark]
    ask = next((c for c in remaining if c.issuer == ark.subject), None)
    if ask is None:
        raise EnclaveAttestationError(
            "AMD cert bundle has no ASK signed by ARK", code="amd_chain_invalid"
        )
    vcek = next((c for c in remaining if c is not ask), None)
    if vcek is None:
        raise EnclaveAttestationError(
            "AMD cert bundle missing VCEK leaf certificate", code="amd_chain_invalid"
        )
    return ark, ask, vcek


def verify_score_report_enclave_attestation(
    report: Any,
    *,
    cert_bundle_path: str,
    approved_measurements_path: str,
    expected_bench_version: int,
    expected_agent_id: str | None,
    expected_screened_image_sha256: str | None,
    expected_dataset_sha256: str | None,
    expected_seed: int | str | None,
    expected_egress_policy_sha256: str,
    expected_relay_receipt_set_sha256: str | None,
    pinned_ark_sha256: str = DEFAULT_AMD_GENOA_ARK_SHA256,
    pinned_measurements_pubkey_hex: str = DEFAULT_CATHEDRAL_MEASUREMENTS_PUBKEY_HEX,
    expected_dueling_slice_sha256: str = "",
    now: datetime | None = None,
) -> EnclaveVerificationResult:
    """Verify ``report.details['enclave_attestation']`` from offline trust files.

    All commitment inputs (agent ID, screened image digest, dataset digest,
    seed, egress policy digest, dueling slice digest, and relay receipt-set
    digest) MUST come from validator-owned run/lease/config records — never
    from ``details`` or ``enclave_attestation`` claims. Missing authoritative
    inputs fail closed.
    """
    details = (
        report.details if isinstance(getattr(report, "details", None), dict) else {}
    )
    raw_ev = details.get("enclave_attestation")
    if not isinstance(raw_ev, Mapping):
        return EnclaveVerificationResult(
            passed=False,
            code="enclave_attestation_missing",
            detail="score report carries no details.enclave_attestation block",
        )

    missing: list[str] = []
    if not (expected_agent_id and expected_agent_id.strip()):
        missing.append("expected_agent_id")
    if not (expected_screened_image_sha256 and expected_screened_image_sha256.strip()):
        missing.append("expected_screened_image_sha256")
    if not (expected_dataset_sha256 and expected_dataset_sha256.strip()):
        missing.append("expected_dataset_sha256")
    if expected_seed is None or not str(expected_seed).strip():
        missing.append("expected_seed")
    if not (expected_egress_policy_sha256 and expected_egress_policy_sha256.strip()):
        missing.append("expected_egress_policy_sha256")
    if not (
        expected_relay_receipt_set_sha256 and expected_relay_receipt_set_sha256.strip()
    ):
        missing.append("expected_relay_receipt_set_sha256")
    if missing:
        return EnclaveVerificationResult(
            passed=False,
            code="expected_input_missing",
            detail=(
                "validator cannot anchor enclave attestation without authoritative "
                f"inputs: {', '.join(missing)}"
            ),
            hotel_id=str(raw_ev.get("hotel_id") or "") or None,
        )

    assert expected_agent_id is not None
    assert expected_screened_image_sha256 is not None
    assert expected_dataset_sha256 is not None
    assert expected_seed is not None
    assert expected_relay_receipt_set_sha256 is not None

    try:
        from pathlib import Path

        ark, ask, vcek = load_amd_cert_chain_pem(Path(cert_bundle_path).read_bytes())
        release = json.loads(
            Path(approved_measurements_path).read_text(encoding="utf-8")
        )
        return verify_enclave_attestation(
            evidence=raw_ev,
            score_report_fields={
                "run_id": report.run_id,
                "seed": report.seed,
                "bench_version": expected_bench_version,
                "composite": report.composite,
                "composite_stderr": getattr(report, "composite_stderr", 0.0) or 0.0,
                "tool_mean": report.tool_mean,
                "memory_mean": report.memory_mean,
                "n": report.n,
                "base_evidence_sha256": getattr(report, "base_evidence_sha256", "")
                or "",
            },
            expected_agent_id=expected_agent_id,
            expected_screened_image_sha256=expected_screened_image_sha256,
            expected_dataset_sha256=expected_dataset_sha256,
            expected_dueling_slice_sha256=expected_dueling_slice_sha256,
            expected_seed=str(expected_seed),
            expected_egress_policy_sha256=expected_egress_policy_sha256,
            expected_relay_receipt_set_sha256=expected_relay_receipt_set_sha256,
            ark_cert=ark,
            ask_cert=ask,
            vcek_cert=vcek,
            approved_measurements_release=release,
            pinned_ark_sha256=pinned_ark_sha256,
            pinned_measurements_pubkey_hex=pinned_measurements_pubkey_hex,
            now=now,
        )
    except EnclaveAttestationError as exc:
        return EnclaveVerificationResult(
            passed=False,
            code=exc.code,
            detail=str(exc),
            hotel_id=str(raw_ev.get("hotel_id") or "") or None,
        )
    except (OSError, ValueError, KeyError) as exc:
        return EnclaveVerificationResult(
            passed=False,
            code="enclave_verifier_io_error",
            detail=f"{type(exc).__name__}: {exc}",
        )
