"""Synthetic, fully signed bundles for tests in every component.

Builds a throwaway ARK -> ASK -> VCEK chain (ECDSA P-384), a SEV-SNP report
signed by that VCEK whose REPORT_DATA binds a hotel binding, and an Ed25519
guest receipt chain of the exact shape the verifier accepts. Pin
``FakeCathedral.ark_sha256`` in the test policy. Never use outside tests.
"""

from __future__ import annotations

import base64
import copy
import datetime as dt
import hashlib
import struct
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from typing import Any
from urllib.parse import quote

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, ed25519
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
from cryptography.x509.oid import NameOID

from .canonical import canonical_json, sha256_hex
from .policy import LEASE_PATH, PER_CASE_PATH, STATEMENT_PATH, RunnerPolicy
from .snp import TcbVersion
from .statement import (
    BUNDLE_SCHEMA,
    LeasePublic,
    encode_per_case,
    encode_statement,
)

MEASUREMENT = "ab" * 48
ROOM_IMAGE_DIGEST = "sha256:" + "d2" * 32
RUNNER_IMAGE = "ghcr.io/ditto-assistant/ditto-validator@sha256:" + "11" * 32
SCORER_IMAGE = "ghcr.io/ditto-assistant/dittobench-api@sha256:" + "22" * 32
T0 = 1_800_000_000


def _name(cn: str) -> x509.Name:
    return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)])


CHIP_ID = bytes([0x42]) * 64


def _vcek_extensions(tcb: TcbVersion) -> list[x509.UnrecognizedExtension]:
    def der_int(v: int) -> bytes:
        body = v.to_bytes(max(1, (v.bit_length() + 8) // 8), "big")
        return bytes([0x02, len(body)]) + body

    oid = "1.3.6.1.4.1.3704.1."
    fields = {
        "3.1": tcb.boot_loader,
        "3.2": tcb.tee,
        "3.3": tcb.snp,
        "3.8": tcb.microcode,
    }
    exts = [
        x509.UnrecognizedExtension(x509.ObjectIdentifier(oid + k), der_int(v))
        for k, v in fields.items()
    ]
    exts.append(x509.UnrecognizedExtension(x509.ObjectIdentifier(oid + "4"), CHIP_ID))
    return exts


def _cert(
    subject: str,
    key: ec.EllipticCurvePrivateKey,
    issuer: str,
    issuer_key: ec.EllipticCurvePrivateKey,
    extensions: list[x509.UnrecognizedExtension] | None = None,
) -> x509.Certificate:
    now = dt.datetime.fromtimestamp(T0, dt.UTC)
    builder = x509.CertificateBuilder()
    for ext in extensions or []:
        builder = builder.add_extension(ext, critical=False)
    return (
        builder.subject_name(_name(subject))
        .issuer_name(_name(issuer))
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(days=365))
        .not_valid_after(now + dt.timedelta(days=3650))
        .sign(issuer_key, hashes.SHA384())
    )


def _tcb(t: TcbVersion) -> int:
    return t.boot_loader | (t.tee << 8) | (t.snp << 48) | (t.microcode << 56)


@dataclass
class FakeCathedral:
    """One fake hotel: AMD chain, receipt key, measurement."""

    tenancy: str = "dedicated"
    measurement: str = MEASUREMENT
    policy_bits: int = 0x30000
    vmpl: int = 0
    tcb: TcbVersion = field(default_factory=lambda: TcbVersion(12, 0, 28, 88))
    vcek_tcb: TcbVersion | None = None
    hotel_name: str | None = "test-sealed-1"
    _ark_key: ec.EllipticCurvePrivateKey = field(
        default_factory=lambda: ec.generate_private_key(ec.SECP384R1())
    )
    _ask_key: ec.EllipticCurvePrivateKey = field(
        default_factory=lambda: ec.generate_private_key(ec.SECP384R1())
    )
    _vcek_key: ec.EllipticCurvePrivateKey = field(
        default_factory=lambda: ec.generate_private_key(ec.SECP384R1())
    )
    receipt_key: ed25519.Ed25519PrivateKey = field(
        default_factory=ed25519.Ed25519PrivateKey.generate
    )

    def __post_init__(self) -> None:
        self.ark = _cert("ARK-Test", self._ark_key, "ARK-Test", self._ark_key)
        self.ask = _cert("SEV-Test", self._ask_key, "ARK-Test", self._ark_key)
        self.vcek = _cert(
            "VCEK-Test",
            self._vcek_key,
            "SEV-Test",
            self._ask_key,
            _vcek_extensions(self.vcek_tcb or self.tcb),
        )

    @property
    def ark_sha256(self) -> str:
        return hashlib.sha256(
            self.ark.public_bytes(serialization.Encoding.DER)
        ).hexdigest()

    def binding(self) -> dict[str, Any]:
        pub = self.receipt_key.public_key().public_bytes(
            serialization.Encoding.Raw, serialization.PublicFormat.Raw
        )
        return {
            "schema": "cathedral_sealed_hotel_binding_v1",
            "hotel": self.hotel_name,
            "boot_id": "00000000-0000-0000-0000-000000000001",
            "measurement": self.measurement,
            "policy": hex(self.policy_bits),
            "tenancy": self.tenancy,
            "receipt_key_ed25519_b64": base64.b64encode(pub).decode(),
        }

    def report(self, report_data: bytes) -> bytes:
        raw = bytearray(1184)
        struct.pack_into("<IIQ", raw, 0, 3, 0, self.policy_bits)
        struct.pack_into("<II", raw, 0x30, self.vmpl, 1)
        for off in (0x38, 0x180, 0x1E0, 0x1F8):
            struct.pack_into("<Q", raw, off, _tcb(self.tcb))
        raw[0x50:0x90] = report_data.ljust(64, b"\0")
        raw[0x90:0xC0] = bytes.fromhex(self.measurement)
        raw[0x1A0:0x1E0] = CHIP_ID
        der = self._vcek_key.sign(bytes(raw[:0x2A0]), ec.ECDSA(hashes.SHA384()))
        r, s = decode_dss_signature(der)
        raw[0x2A0:0x2E8] = r.to_bytes(72, "little")
        raw[0x2E8:0x330] = s.to_bytes(72, "little")
        return bytes(raw)

    def sign_receipts(self, statements: list[dict[str, Any]]) -> list[dict[str, Any]]:
        out = []
        prev: str | None = None
        binding_sha = sha256_hex(canonical_json(self.binding()))
        for seq, st in enumerate(statements, start=1):
            st = {
                **st,
                "schema": "cathedral_sealed_hotel_receipt_v1",
                "binding_sha256": binding_sha,
                "hotel": self.hotel_name,
                "sandbox_id": st.get("sandbox_id", "sbx_test"),
                "room_sequence": st.get("room_sequence", seq),
                "room_previous_receipt_sha256": st.get(
                    "room_previous_receipt_sha256", prev
                ),
            }
            body = canonical_json(st)
            digest = sha256_hex(body)
            wrapped = {
                "receipt_sha256": digest,
                "signature_b64": base64.b64encode(self.receipt_key.sign(body)).decode(),
                "statement": st,
            }
            out.append(
                {
                    "event": st["action"],
                    "hotel": "test-sealed-1",
                    "hotel_receipt_b64": base64.b64encode(
                        canonical_json(wrapped)
                    ).decode(),
                }
            )
            prev = digest
        return out

    def evidence(self, statements: list[dict[str, Any]]) -> dict[str, Any]:
        binding = self.binding()
        pem = (
            self.ask.public_bytes(serialization.Encoding.PEM)
            + self.ark.public_bytes(serialization.Encoding.PEM)
        ).decode()
        return {
            "amd": {
                "certificates": {
                    "cert_chain_pem": pem,
                    "vcek_der_b64": base64.b64encode(
                        self.vcek.public_bytes(serialization.Encoding.DER)
                    ).decode(),
                }
            },
            "attestation": {
                "binding": binding,
                "report_b64": base64.b64encode(
                    self.report(bytes.fromhex(sha256_hex(canonical_json(binding))))
                ).decode(),
            },
            "guest_receipts": {
                "capture": "full",
                "receipts": self.sign_receipts(statements),
            },
        }


def test_policy(hotel: FakeCathedral, **overrides: Any) -> RunnerPolicy:
    policy = RunnerPolicy(
        room_image_digest=ROOM_IMAGE_DIGEST,
        runner_image=RUNNER_IMAGE,
        scorer_image=SCORER_IMAGE,
        allowed_measurements=frozenset({MEASUREMENT}),
        pinned_ark_sha256=hotel.ark_sha256,
    )
    return replace(policy, **overrides)


def test_lease(policy: RunnerPolicy, **overrides: Any) -> LeasePublic:
    base = LeasePublic(
        lease_id="lease-1",
        nonce_hex="5e" * 32,
        agent_id="agent-1",
        miner_hotkey="5Fminer",
        screened_image_sha256="aa" * 32,
        bench_version=19,
        seed=42,
        seed_scope="cathedral",
        dataset_sha256="bb" * 32,
        dueling_season_id="season-7",
        dueling_slice_sha256="cc" * 32,
        generator_round_id=None,
        replicate=0,
        issued_at=T0,
        deadline=T0 + 4 * 3600,
        runner_policy_digest=policy.digest(),
        weight_eligible=False,
    )
    return replace(base, **overrides)


def per_case_rows(n: int = 3) -> list[dict[str, Any]]:
    return [
        {"case_id": f"case-{i}", "kind": "tool", "score_micros": 500_000 + i}
        for i in range(n)
    ]


def statement_for(
    lease: LeasePublic, policy: RunnerPolicy, per_case: bytes, lease_bundle: bytes
) -> dict[str, Any]:
    return {
        "lease_id": lease.lease_id,
        "lease_nonce_hex": lease.nonce_hex,
        "lease_bundle_sha256": sha256_hex(lease_bundle),
        "runner_policy_digest": lease.runner_policy_digest,
        "agent_id": lease.agent_id,
        "miner_hotkey": lease.miner_hotkey,
        "screened_image_sha256": lease.screened_image_sha256,
        "bench_version": lease.bench_version,
        "seed": lease.seed,
        "seed_scope": lease.seed_scope,
        "replicate": lease.replicate,
        "dataset_sha256": lease.dataset_sha256 or "bb" * 32,
        "dueling_season_id": lease.dueling_season_id,
        "dueling_slice_sha256": lease.dueling_slice_sha256,
        "generator_round_id": lease.generator_round_id,
        "scorer_image": policy.scorer_image,
        "scorer_revision": "test",
        "per_case_sha256": sha256_hex(per_case),
        "n_cases": per_case.count(b"\n"),
        "composite_micros": 500_001,
        "composite_stderr_micros": 10_000,
        "tool_mean_micros": 500_001,
        "memory_mean_micros": 0,
        "cost_nano_usd": 460_000_000,
        "prompt_tokens": 1000,
        "completion_tokens": 100,
        "requests": 12,
        "wall_ms": 600_000,
        "p50_case_ms": 2000,
        "p95_case_ms": 9000,
        "started_at_ms": (T0 + 60) * 1000,
        "finished_at_ms": (T0 + 660) * 1000,
        "run_id": "run-1",
    }


def receipt_statements(
    policy: RunnerPolicy, lease_bundle: bytes, statement: bytes, per_case: bytes
) -> list[dict[str, Any]]:
    def get(path: str, body: bytes) -> dict[str, Any]:
        return {
            "action": "file_get",
            "target": f"GET /v1/sandboxes/sbx_test/files?max_bytes=67108864&path={quote(path, safe='')}",
            "result_sha256": sha256_hex(body),
            "status": 200,
            "issued_at": T0 + 700,
        }

    return [
        {
            "action": "create",
            "image": "docker:27-dind",
            "image_digest": policy.room_image_digest,
            "cathedral_sandbox_id": "00000000-0000-0000-0000-00000000aaaa",
            "status": 200,
            "issued_at": T0 + 10,
        },
        {
            "action": "file_put",
            "target": f"PUT /v1/sandboxes/sbx_test/files?mode=600&path={quote(LEASE_PATH, safe='')}",
            "customer_request_sha256": sha256_hex(lease_bundle),
            "status": 200,
            "issued_at": T0 + 20,
        },
        {
            "action": "exec",
            "target": "POST /v1/sandboxes/sbx_test/exec",
            "command_sha256": policy.room_command_sha256(),
            "status": 200,
            "issued_at": T0 + 30,
        },
        get(STATEMENT_PATH, statement),
        get(PER_CASE_PATH, per_case),
        {
            "action": "delete",
            "target": "DELETE /v1/sandboxes/sbx_test",
            "status": 204,
            "issued_at": T0 + 720,
        },
    ]


@dataclass
class Scenario:
    hotel: FakeCathedral
    policy: RunnerPolicy
    lease: LeasePublic
    bundle: dict[str, Any]

    @property
    def now(self) -> dt.datetime:
        return dt.datetime.fromtimestamp(T0 + 3600, dt.UTC)


def build_scenario(
    *,
    hotel: FakeCathedral | None = None,
    lease_overrides: Mapping[str, Any] | None = None,
    statement_edit: Callable[[dict[str, Any]], None] | None = None,
    receipts_edit: Callable[[list[dict[str, Any]]], None] | None = None,
) -> Scenario:
    """A valid bundle, optionally tampered *before* signing.

    ``statement_edit`` changes the statement the room "wrote" (the receipts
    then honestly hash the edited bytes); ``receipts_edit`` changes the guest
    receipt statements before the fake hotel signs them.
    """
    hotel = hotel or FakeCathedral()
    policy = test_policy(hotel)
    lease = test_lease(policy, **dict(lease_overrides or {}))
    lease_bundle = canonical_json({**lease.to_json(), "relay_grant": "redacted"})
    per_case = encode_per_case(per_case_rows())
    stmt = statement_for(lease, policy, per_case, lease_bundle)
    if statement_edit:
        statement_edit(stmt)
    statement = encode_statement(stmt)
    receipts = receipt_statements(policy, lease_bundle, statement, per_case)
    if receipts_edit:
        receipts_edit(receipts)
    bundle = {
        "schema": BUNDLE_SCHEMA,
        "statement_b64": base64.b64encode(statement).decode(),
        "per_case_b64": base64.b64encode(per_case).decode(),
        "evidence": hotel.evidence(receipts),
    }
    return Scenario(hotel=hotel, policy=policy, lease=lease, bundle=bundle)


def tampered(bundle: Mapping[str, Any]) -> dict[str, Any]:
    return copy.deepcopy(dict(bundle))
