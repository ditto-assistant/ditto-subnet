"""Tests for SN118 Shadow-Mode Mac Compute Sub-IM attestation, weights, and API."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ditto.api_models.mac_compute import (
    DEFAULT_EXPECTED_TEAM_ID,
    DEFAULT_V126_BINARY_SHA256,
    DEFAULT_V1261_BINARY_SHA256,
    MacComputeAttestationReportWire,
    MacComputeSettingsUpdate,
    MacComputeSettingsValues,
    mac_compute_settings_confirmation,
)
from ditto.api_server import mac_compute as mac_lane
from ditto.api_server.dependencies import get_session
from ditto.db.models import MacComputeNode

ADMIN_TOKEN = "test-mac-compute-admin-token-at-least-32-chars"
ADMIN_HEADERS = {"Authorization": f"Bearer {ADMIN_TOKEN}"}


def _make_signed_v126_report(
    *,
    private_key: ec.EllipticCurvePrivateKey | None = None,
    challenge: str,
    timestamp: datetime | None = None,
    key_backing: str = "secure-enclave",
    dev_override: bool = False,
    sip_enabled: bool = True,
    sip_raw_config: int = 0,
    sip_relaxed_flags: list[str] | None = None,
    ssv_auth_root: bool = True,
    ssv_sealed: bool = True,
    boot_security: str = "full-security",
    sig_valid: bool = True,
    hardened_runtime: bool = True,
    has_get_task_allow: bool = False,
    is_ad_hoc: bool = False,
    team_id: str | None = DEFAULT_EXPECTED_TEAM_ID,
    binary_sha256: str | None = DEFAULT_V126_BINARY_SHA256,
    posture_binary_sha256: str | None = None,
    debugger_attached: bool = False,
    se_posture_backed: bool = True,
    vm_lockdown_compliant: bool = True,
    job_isolation: str | None = "virtual-machine",
    mdm_enrolled: bool = False,
    mdm_ade: bool = False,
    mdm_cert_valid: bool = False,
    hardware_fingerprint: str = "hw-apple-m4-max-001",
    escape_slashes: bool = True,
    posture_key: str = "hostSecurityPosture",
) -> tuple[dict[str, Any], ec.EllipticCurvePrivateKey, str]:
    """Generate a real P-256 ECDSA-SHA256 signed mac-runner v1.26.0 report."""
    key = private_key or ec.generate_private_key(ec.SECP256R1())
    pub = key.public_key()
    x963 = pub.public_bytes(
        serialization.Encoding.X962,
        serialization.PublicFormat.UncompressedPoint,
    )
    pem = pub.public_bytes(
        serialization.Encoding.PEM,
        serialization.PublicFormat.SubjectPublicKeyInfo,
    ).decode("utf-8")
    node_id = "node-" + hashlib.sha256(x963).hexdigest()[:32]
    ts_str = (
        (timestamp or datetime.now(UTC))
        .replace(microsecond=0)
        .isoformat()
        .replace("+00:00", "Z")
    )
    eff_posture_sha = (
        posture_binary_sha256 if posture_binary_sha256 is not None else binary_sha256
    )

    posture: dict[str, Any] = {
        "collectedAt": ts_str,
        "sip": {
            "isEnabled": sip_enabled,
            "rawConfig": sip_raw_config,
            "relaxedFlags": sip_relaxed_flags or [],
            "csrutilOutput": "System Integrity Protection status: enabled.",
            "source": "csr_get_active_config+csrutil",
        },
        "ssv": {
            "authenticatedRootEnabled": ssv_auth_root,
            "rootMountedFromSealedSnapshot": ssv_sealed,
            "rootMountSource": "/dev/disk3s1s1",
            "statusOutput": "Authenticated Root status: enabled",
        },
        "bootSecurity": boot_security,
        "bootSecuritySource": "IODeviceTree:/chosen",
        "codeSignature": {
            "isValid": sig_valid,
            "isHardenedRuntime": hardened_runtime,
            "hasGetTaskAllow": has_get_task_allow,
            "isAdHocSigned": is_ad_hoc,
            "teamIdentifier": team_id,
            "signingIdentifier": "com.omniaura.mac-runner",
            "binarySHA256": eff_posture_sha,
            "executablePath": "/usr/local/bin/mac-runner",
        },
        "debuggerAttached": debugger_attached,
        "denyAttachResult": "enforced",
        "mdm": {
            "isEnrolled": mdm_enrolled,
            "isADESupervised": mdm_ade,
            "attestationCertificateChainValid": mdm_cert_valid,
        },
        "secureEnclaveAvailable": True,
        "secureEnclaveKeyBacked": se_posture_backed,
        "vmLockdownCompliant": vm_lockdown_compliant,
        "highestEligibleTier": "tier2-mdm"
        if mdm_enrolled and mdm_ade and mdm_cert_valid
        else "tier2",
        "tier2Eligible": True,
        "tier2StrictMDMEligible": bool(mdm_enrolled and mdm_ade and mdm_cert_valid),
        "blockingReasons": [],
        "strictMDMBlockingReasons": [],
    }
    if job_isolation is not None:
        posture["jobIsolation"] = job_isolation
    payload: dict[str, Any] = {
        "schemaVersion": 2,
        "nodeId": node_id,
        "timestamp": ts_str,
        "challengeNonce": challenge,
        "hardwareFingerprint": hardware_fingerprint,
        "capabilitiesDigest": "c" * 64,
        "keyBacking": key_backing,
        "securityTier": "tier2",
        "tier2Eligible": True,
        "runnerBinarySHA256": binary_sha256,
        "blockingReasons": [],
        posture_key: posture,
        "devOverride": dev_override,
    }
    canonical = json.dumps(
        payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )
    if escape_slashes:
        canonical = canonical.replace("/", "\\/")
    der_sig = key.sign(canonical.encode("utf-8"), ec.ECDSA(hashes.SHA256()))
    report = {
        "payload": payload,
        "publicKeyPEM": pem,
        "publicKeyBase64": base64.b64encode(x963).decode("ascii"),
        "signatureAlgorithm": "ECDSA-P256-SHA256",
        "signatureBase64": base64.b64encode(der_sig).decode("ascii"),
    }
    return report, key, node_id


def _heartbeat(
    key: ec.EllipticCurvePrivateKey,
    node_id: str,
    hotkey: str,
    *,
    slots: int = 2,
    now: datetime | None = None,
    **fields: Any,
) -> dict[str, Any]:
    """Sign a heartbeat the way mac-runner does, spelled out byte for byte."""
    body: dict[str, Any] = {
        "node_id": node_id,
        "miner_hotkey": hotkey,
        "available_vm_slots": slots,
        "sequence": int((now or datetime.now(UTC)).timestamp() * 1000),
        **fields,
    }
    max_slots = body.get("max_vm_slots")
    report = body.get("attestation_report")
    attestation = (
        hashlib.sha256(report["signatureBase64"].encode()).hexdigest() if report else ""
    )
    message = (
        "mac-runner:sn118-heartbeat:v1\n"
        f"node_id={node_id}\n"
        f"miner_hotkey={hotkey}\n"
        f"sequence={body['sequence']}\n"
        f"available_vm_slots={slots}\n"
        f"max_vm_slots={'' if max_slots is None else max_slots}\n"
        f"paused={1 if body.get('paused') else 0}\n"
        f"draining={1 if body.get('draining') else 0}\n"
        f"unscheduled_restart={1 if body.get('unscheduled_restart') else 0}\n"
        f"challenge={body.get('challenge') or ''}\n"
        f"attestation_sha256={attestation}"
    )
    signature = key.sign(message.encode("ascii"), ec.ECDSA(hashes.SHA256()))
    body["signature_base64"] = base64.b64encode(signature).decode("ascii")
    return body


def _full_hours(count: int, *, now: datetime | None = None) -> dict[str, int]:
    hour = int((now or datetime.now(UTC)).timestamp()) // 3600
    return {str(hour - i): 3600 for i in range(count)}


async def _set_node(
    session_maker: async_sessionmaker[AsyncSession], node_id: str, **values: Any
) -> None:
    async with session_maker() as session, session.begin():
        node = await session.get(MacComputeNode, node_id)
        assert node is not None
        for name, value in values.items():
            setattr(node, name, value)


# ---------------------------------------------------------------------------
# Pure Cryptographic & Posture Gate Unit Tests
# ---------------------------------------------------------------------------


def test_verify_v126_tier2_valid_escaped_and_unescaped_slashes() -> None:
    settings = MacComputeSettingsValues()
    challenge = "a" * 64

    # 1. Apple JSONEncoder escaped slashes (`\/` in /dev/disk3s1s1, mac-runner path)
    raw_escaped, _, node_id = _make_signed_v126_report(
        challenge=challenge, escape_slashes=True
    )
    res1 = mac_lane.verify_mac_runner_attestation(
        MacComputeAttestationReportWire.model_validate(raw_escaped),
        expected_challenge=challenge,
        settings=settings,
    )
    assert res1.is_valid is True
    assert res1.crypto_valid is True
    assert res1.tier2_eligible is True
    assert res1.tier2_strict_mdm_eligible is False
    assert res1.security_tier == "tier2"
    assert res1.node_id == node_id
    assert res1.team_identifier == DEFAULT_EXPECTED_TEAM_ID
    assert res1.runner_binary_sha256 == DEFAULT_V126_BINARY_SHA256
    assert res1.blocking_reasons == ()

    # 2. Unescaped slashes + securityPosture alias also verifies cleanly
    raw_unescaped, _, _ = _make_signed_v126_report(
        challenge=challenge, escape_slashes=False, posture_key="securityPosture"
    )
    res2 = mac_lane.verify_mac_runner_attestation(
        MacComputeAttestationReportWire.model_validate(raw_unescaped),
        expected_challenge=challenge,
        settings=settings,
    )
    assert res2.is_valid is True
    assert res2.tier2_eligible is True


def test_verify_rejects_tampered_signature_and_key_confusion() -> None:
    settings = MacComputeSettingsValues()
    challenge = "b" * 64
    raw, _, _ = _make_signed_v126_report(challenge=challenge)

    # Tamper payload after signing -> ECDSA signature fails
    tampered = json.loads(json.dumps(raw))
    tampered["payload"]["hardwareFingerprint"] = "spoofed-fingerprint"
    res = mac_lane.verify_mac_runner_attestation(
        MacComputeAttestationReportWire.model_validate(tampered),
        expected_challenge=challenge,
        settings=settings,
    )
    assert res.is_valid is False
    assert res.crypto_valid is False
    assert "invalid-attestation-signature" in res.failure_reasons

    # Mismatched PEM vs x963 base64 key -> rejected
    other_key = ec.generate_private_key(ec.SECP256R1())
    other_pem = (
        other_key.public_key()
        .public_bytes(
            serialization.Encoding.PEM,
            serialization.PublicFormat.SubjectPublicKeyInfo,
        )
        .decode("utf-8")
    )
    confused = json.loads(json.dumps(raw))
    confused["publicKeyPEM"] = other_pem
    res_conf = mac_lane.verify_mac_runner_attestation(
        MacComputeAttestationReportWire.model_validate(confused),
        expected_challenge=challenge,
        settings=settings,
    )
    assert res_conf.is_valid is False
    assert "public-key-pem-base64-mismatch" in res_conf.failure_reasons


def test_verify_rejects_dev_override_sip_off_get_task_allow_and_debugger() -> None:
    settings = MacComputeSettingsValues()
    challenge = "c" * 64

    # devOverride: true
    raw_dev, _, _ = _make_signed_v126_report(challenge=challenge, dev_override=True)
    r_dev = mac_lane.verify_mac_runner_attestation(
        MacComputeAttestationReportWire.model_validate(raw_dev),
        expected_challenge=challenge,
        settings=settings,
    )
    assert r_dev.is_valid is False
    assert "dev-override-rejected" in r_dev.failure_reasons

    # SIP disabled / relaxed CSR bits
    raw_sip, _, _ = _make_signed_v126_report(
        challenge=challenge,
        sip_enabled=True,
        sip_raw_config=0x0004,
        sip_relaxed_flags=["CSR_ALLOW_TASK_FOR_PID"],
    )
    r_sip = mac_lane.verify_mac_runner_attestation(
        MacComputeAttestationReportWire.model_validate(raw_sip),
        expected_challenge=challenge,
        settings=settings,
    )
    assert r_sip.is_valid is False
    assert r_sip.tier2_eligible is False
    assert any("sip-relaxed-flags" in x for x in r_sip.failure_reasons)

    # get-task-allow entitlement present
    raw_gta, _, _ = _make_signed_v126_report(
        challenge=challenge, has_get_task_allow=True
    )
    r_gta = mac_lane.verify_mac_runner_attestation(
        MacComputeAttestationReportWire.model_validate(raw_gta),
        expected_challenge=challenge,
        settings=settings,
    )
    assert r_gta.is_valid is False
    assert "get-task-allow-entitlement-present" in r_gta.failure_reasons

    # Reduced boot security & debugger attached
    raw_boot, _, _ = _make_signed_v126_report(
        challenge=challenge,
        boot_security="reduced-security",
        debugger_attached=True,
    )
    r_boot = mac_lane.verify_mac_runner_attestation(
        MacComputeAttestationReportWire.model_validate(raw_boot),
        expected_challenge=challenge,
        settings=settings,
    )
    assert r_boot.is_valid is False
    assert "boot-security-not-verified-full:reduced-security" in r_boot.failure_reasons
    assert "debugger-attached-p-traced" in r_boot.failure_reasons


def test_verify_rejects_wrong_team_id_unpinned_binary_and_enforces_strict_mdm() -> None:
    challenge = "d" * 64
    default_settings = MacComputeSettingsValues()

    # Wrong Team ID
    raw_team, _, _ = _make_signed_v126_report(challenge=challenge, team_id="BADTEAM999")
    r_team = mac_lane.verify_mac_runner_attestation(
        MacComputeAttestationReportWire.model_validate(raw_team),
        expected_challenge=challenge,
        settings=default_settings,
    )
    assert r_team.is_valid is False
    assert any(x.startswith("team-id-mismatch:") for x in r_team.failure_reasons)

    # Unpinned binary SHA-256
    raw_bin, _, _ = _make_signed_v126_report(
        challenge=challenge, binary_sha256="f" * 64
    )
    r_bin = mac_lane.verify_mac_runner_attestation(
        MacComputeAttestationReportWire.model_validate(raw_bin),
        expected_challenge=challenge,
        settings=default_settings,
    )
    assert r_bin.is_valid is False
    assert "binary-sha256-not-allowlisted" in r_bin.failure_reasons

    # Strict MDM required: unenrolled fails, ADE + valid MDA cert passes
    strict_settings = MacComputeSettingsValues(require_strict_mdm=True)
    raw_no_mdm, _, _ = _make_signed_v126_report(challenge=challenge)
    r_no_mdm = mac_lane.verify_mac_runner_attestation(
        MacComputeAttestationReportWire.model_validate(raw_no_mdm),
        expected_challenge=challenge,
        settings=strict_settings,
    )
    assert r_no_mdm.is_valid is False
    assert r_no_mdm.tier2_eligible is True
    assert r_no_mdm.tier2_strict_mdm_eligible is False
    assert "mdm-not-enrolled" in r_no_mdm.failure_reasons
    assert "mdm-not-ade-supervised" in r_no_mdm.failure_reasons

    raw_mdm, _, _ = _make_signed_v126_report(
        challenge=challenge,
        mdm_enrolled=True,
        mdm_ade=True,
        mdm_cert_valid=True,
    )
    r_mdm = mac_lane.verify_mac_runner_attestation(
        MacComputeAttestationReportWire.model_validate(raw_mdm),
        expected_challenge=challenge,
        settings=strict_settings,
    )
    assert r_mdm.is_valid is True
    assert r_mdm.tier2_strict_mdm_eligible is True
    assert r_mdm.security_tier == "tier2-mdm"


# ---------------------------------------------------------------------------
# End-to-End Postgres + FastAPI Shadow-Mode Flow
# ---------------------------------------------------------------------------


@pytest.fixture
def mac_compute_client(
    app: FastAPI,
    client: AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
) -> AsyncClient:
    app.state.config = replace(app.state.config, admin_api_token=ADMIN_TOKEN)
    app.state.session_maker = session_maker

    async def _session() -> AsyncIterator[AsyncSession]:
        async with session_maker() as session:
            yield session

    app.dependency_overrides[get_session] = _session
    return client


@pytest.mark.asyncio
async def test_mac_compute_shadow_mode_e2e_flow(
    mac_compute_client: AsyncClient,
) -> None:
    client = mac_compute_client

    # 0. Initial status defaults to shadow mode with 0% live emissions
    st0 = await client.get("/api/v1/mac-compute/status")
    assert st0.status_code == 200
    st0_body = st0.json()
    assert st0_body["mode"] == "shadow"
    assert st0_body["live_emissions_active"] is False
    assert st0_body["shadow_emission_share_bps"] == 1000
    assert st0_body["live_emission_share_bps"] == 0
    assert st0_body["expected_team_id"] == DEFAULT_EXPECTED_TEAM_ID
    assert DEFAULT_V126_BINARY_SHA256 in st0_body["allowed_binary_sha256s"]
    assert DEFAULT_V1261_BINARY_SHA256 in st0_body["allowed_binary_sha256s"]
    assert st0_body["require_strict_mdm"] is False

    # 1. Mint challenge & register Peyton's MacBook via Ditto Desktop sidecar
    ch1_resp = await client.post(
        "/api/v1/mac-compute/challenge",
        json={"miner_hotkey": "hk_peyton_macbook"},
    )
    assert ch1_resp.status_code == 201
    ch1 = ch1_resp.json()["challenge"]
    assert len(ch1) == 64

    report1, key1, node1_id = _make_signed_v126_report(
        challenge=ch1, hardware_fingerprint="fp-macbook-m4-max"
    )
    reg1 = await client.post(
        "/api/v1/mac-compute/register",
        json={
            "miner_hotkey": "hk_peyton_macbook",
            "challenge": ch1,
            "source": "ditto_desktop_sidecar",
            "attestation_report": report1,
            "capabilities": {
                "chip_model": "Apple M4 Max",
                "hardware_model": "Mac16,5",
                "unified_memory_bytes": 128 * 1024**3,
                "total_physical_cores": 16,
                "metal_gflops": 18200.0,
                "max_vm_slots": 2,
                "available_vm_slots": 2,
            },
        },
    )
    assert reg1.status_code == 201
    reg1_body = reg1.json()
    assert reg1_body["node_id"] == node1_id
    assert reg1_body["tier2_eligible"] is True
    assert reg1_body["source"] == "ditto_desktop_sidecar"
    assert reg1_body["shadow_score"] > 0.0
    assert reg1_body["shadow_weight_bps"] == 1000
    assert reg1_body["live_weight_bps"] == 0

    # 2. Replaying the exact same challenge must fail closed with 409
    replay = await client.post(
        "/api/v1/mac-compute/register",
        json={
            "miner_hotkey": "hk_peyton_macbook",
            "challenge": ch1,
            "source": "ditto_desktop_sidecar",
            "attestation_report": report1,
            "capabilities": {
                "chip_model": "Apple M4 Max",
                "hardware_model": "Mac16,5",
                "unified_memory_bytes": 128 * 1024**3,
                "total_physical_cores": 16,
                "metal_gflops": 18200.0,
                "max_vm_slots": 2,
                "available_vm_slots": 2,
            },
        },
    )
    assert replay.status_code == 409

    # 3. Non-compliant node (SIP off) rejected on register
    ch_bad = (
        await client.post(
            "/api/v1/mac-compute/challenge",
            json={"miner_hotkey": "hk_bad_node"},
        )
    ).json()["challenge"]
    bad_report, _, _ = _make_signed_v126_report(
        challenge=ch_bad,
        sip_enabled=False,
        sip_raw_config=0x77,
        hardware_fingerprint="fp-bad-node",
    )
    reg_bad = await client.post(
        "/api/v1/mac-compute/register",
        json={
            "miner_hotkey": "hk_bad_node",
            "challenge": ch_bad,
            "source": "standalone_miner",
            "attestation_report": bad_report,
        },
    )
    assert reg_bad.status_code == 403
    assert "sip-disabled-or-unverified" in reg_bad.text

    # 4. Register a second standalone miner node (Mac Mini M4 Pro)
    ch2 = (
        await client.post(
            "/api/v1/mac-compute/challenge",
            json={"miner_hotkey": "hk_ext_miner"},
        )
    ).json()["challenge"]
    report2, _, node2_id = _make_signed_v126_report(
        challenge=ch2, hardware_fingerprint="fp-mac-mini-m4-pro"
    )
    reg2 = await client.post(
        "/api/v1/mac-compute/register",
        json={
            "miner_hotkey": "hk_ext_miner",
            "challenge": ch2,
            "source": "standalone_miner",
            "attestation_report": report2,
            "capabilities": {
                "chip_model": "Apple M4 Pro",
                "hardware_model": "Mac16,11",
                "unified_memory_bytes": 64 * 1024**3,
                "total_physical_cores": 14,
                "metal_gflops": 9100.0,
                "max_vm_slots": 2,
                "available_vm_slots": 2,
            },
        },
    )
    assert reg2.status_code == 201

    # 5. Heartbeat updates slot availability & uptime; probe receipt lifts score
    hb1 = await client.post(
        "/api/v1/mac-compute/heartbeat",
        json=_heartbeat(
            key1, node1_id, "hk_peyton_macbook", slots=1, uptime_seconds_24h=43200
        ),
    )
    assert hb1.status_code == 200
    assert hb1.json()["available_vm_slots"] == 1
    # Claimed uptime is ignored: the server only counts what it observed.
    assert hb1.json()["uptime_seconds_24h"] < 60
    assert hb1.json()["live_weight_bps"] == 0

    probe_resp = await client.post(
        "/api/v1/admin/mac-compute/probe-receipt",
        headers=ADMIN_HEADERS,
        json={
            "node_id": node1_id,
            "probe_type": "benchmark",
            "passed": True,
            "metal_gflops": 19000.0,
            "latency_ms": 42.5,
            "details": {"kernel": "metal-gemm-fp32"},
            "actor": "peyton@heyditto.ai",
        },
    )
    assert probe_resp.status_code == 201

    # 6. Public leaderboard & status confirm shadow > 0 and live == 0 bps
    lb = await client.get("/api/v1/mac-compute/leaderboard")
    assert lb.status_code == 200
    lb_body = lb.json()
    assert lb_body["mode"] == "shadow"
    assert lb_body["live_emissions_active"] is False
    assert lb_body["active_tier2_nodes"] == 2
    assert lb_body["total_vm_slots"] == 4
    assert lb_body["available_vm_slots"] == 3
    assert sum(n["shadow_weight_bps"] for n in lb_body["nodes"]) == 1000
    assert all(n["shadow_weight_bps"] > 0 for n in lb_body["nodes"])
    assert all(n["live_weight_bps"] == 0 for n in lb_body["nodes"])
    assert sum(h["shadow_weight_bps"] for h in lb_body["hotkeys"]) == 1000
    assert all(h["live_weight_bps"] == 0 for h in lb_body["hotkeys"])

    st = await client.get("/api/v1/mac-compute/status")
    assert st.status_code == 200
    st_body = st.json()
    assert st_body["total_shadow_weight_bps"] == 1000
    assert st_body["total_live_weight_bps"] == 0
    assert st_body["ditto_desktop_nodes"] == 1
    assert st_body["standalone_miner_nodes"] == 1
    assert st_body["passed_probe_receipts"] == 1

    # 7. Admin settings CAS update with confirmation guard
    # (require_strict_mdm=True zeroes non-MDM shadow weights)
    cur_settings_resp = await client.get(
        "/api/v1/admin/mac-compute/settings",
        headers=ADMIN_HEADERS,
    )
    assert cur_settings_resp.status_code == 200
    initial_version = cur_settings_resp.json()["version"]

    bad_conf = await client.post(
        "/api/v1/admin/mac-compute/settings",
        headers=ADMIN_HEADERS,
        json={
            "expected_version": initial_version,
            "settings": {
                "mode": "shadow",
                "shadow_emission_share_bps": 1000,
                "expected_team_id": DEFAULT_EXPECTED_TEAM_ID,
                "allowed_binary_sha256s": [
                    DEFAULT_V1261_BINARY_SHA256,
                    DEFAULT_V126_BINARY_SHA256,
                ],
                "require_strict_mdm": True,
                "min_tier": "tier2",
            },
            "reason": "Toggle strict MDM for colo fleet verification",
            "actor": "peyton@heyditto.ai",
            "confirmation": "WRONG PHRASE",
        },
    )
    assert bad_conf.status_code == 400

    ok_mdm = await client.post(
        "/api/v1/admin/mac-compute/settings",
        headers=ADMIN_HEADERS,
        json={
            "expected_version": initial_version,
            "settings": {
                "mode": "shadow",
                "shadow_emission_share_bps": 1000,
                "expected_team_id": DEFAULT_EXPECTED_TEAM_ID,
                "allowed_binary_sha256s": [
                    DEFAULT_V1261_BINARY_SHA256,
                    DEFAULT_V126_BINARY_SHA256,
                ],
                "require_strict_mdm": True,
                "min_tier": "tier2",
            },
            "reason": "Toggle strict MDM for colo fleet verification",
            "actor": "peyton@heyditto.ai",
            "confirmation": mac_compute_settings_confirmation("shadow"),
        },
    )
    assert ok_mdm.status_code == 200
    assert ok_mdm.json()["version"] == initial_version + 1
    assert ok_mdm.json()["settings"]["require_strict_mdm"] is True
    assert ok_mdm.json()["live_emissions_active"] is False

    # Re-attesting node1 via heartbeat with MDM posture keeps it active under strict MDM
    ch_hb = (
        await client.post(
            "/api/v1/mac-compute/challenge",
            json={"miner_hotkey": "hk_peyton_macbook"},
        )
    ).json()["challenge"]
    report1_mdm, _, _ = _make_signed_v126_report(
        private_key=key1,
        challenge=ch_hb,
        hardware_fingerprint="fp-macbook-m4-max",
        mdm_enrolled=True,
        mdm_ade=True,
        mdm_cert_valid=True,
    )
    hb_mdm = await client.post(
        "/api/v1/mac-compute/heartbeat",
        json=_heartbeat(
            key1,
            node1_id,
            "hk_peyton_macbook",
            challenge=ch_hb,
            attestation_report=report1_mdm,
        ),
    )
    assert hb_mdm.status_code == 200
    assert hb_mdm.json()["tier2_strict_mdm_eligible"] is True
    assert hb_mdm.json()["shadow_weight_bps"] == 1000
    assert hb_mdm.json()["live_weight_bps"] == 0

    # Admin nodes listing filter
    nodes_page = await client.get(
        "/api/v1/admin/mac-compute/nodes",
        headers=ADMIN_HEADERS,
        params={"source": "ditto_desktop_sidecar", "tier2_only": "true"},
    )
    assert nodes_page.status_code == 200
    assert nodes_page.json()["count"] == 1
    assert nodes_page.json()["items"][0]["node_id"] == node1_id

    # Stale timestamp fails closed
    expired_report, _, _ = _make_signed_v126_report(
        challenge=ch_hb,
        timestamp=datetime.now(UTC) - timedelta(seconds=600),
    )
    res_expired = mac_lane.verify_mac_runner_attestation(
        MacComputeAttestationReportWire.model_validate(expired_report),
        expected_challenge=ch_hb,
        settings=MacComputeSettingsValues(),
    )
    assert res_expired.is_valid is False
    assert "attestation-expired" in res_expired.failure_reasons


# ---------------------------------------------------------------------------
# IM v2 Multi-Factor Scoring Unit Tests
# ---------------------------------------------------------------------------


def _make_node(**overrides: Any) -> Any:
    """Build an in-memory ``MacComputeNode`` fixture for deterministic IM v2 tests."""
    from ditto.db.models import MacComputeNode

    now = datetime(2026, 12, 21, 18, 0, 0, tzinfo=UTC)
    defaults: dict[str, Any] = {
        "node_id": "node-00000000000000000000000000000001",
        "node_fingerprint": "fp-m4-pro-001",
        "owner_hotkey": "hk_operator_1",
        "source": "standalone_miner",
        "public_key_pem": "pem",
        "public_key_base64": "b64",
        "key_backing": "secure-enclave",
        "chip_model": "Apple M4 Pro",
        "hardware_model": "Mac16,11",
        "unified_memory_bytes": 64 * 1024**3,
        "total_physical_cores": 14,
        "metal_gflops": 9100.0,
        "max_vm_slots": 2,
        "available_vm_slots": 2,
        "security_tier": "tier2",
        "tier2_eligible": True,
        "tier2_strict_mdm_eligible": False,
        "runner_binary_sha256": DEFAULT_V1261_BINARY_SHA256,
        "team_identifier": DEFAULT_EXPECTED_TEAM_ID,
        "blocking_reasons": [],
        "job_isolation": "virtual-machine",
        "status": "active",
        "last_attestation_at": now,
        "last_heartbeat_at": now,
        "uptime_seconds_24h": 86_400,
        "uptime_seconds_7d": 604_800,
        "consecutive_uptime_seconds": 604_800,
        "unscheduled_restarts_7d": 0,
        "network_latency_ewma_ms": 12.0,
        "network_latency_p95_ms": 18.0,
        "network_jitter_ms": 2.0,
        "network_upload_mbps": 900.0,
        "network_download_mbps": 950.0,
        "last_network_probe_at": now,
        "lease_completed_count": 20,
        "lease_failed_start_count": 0,
        "lease_node_lost_count": 0,
        "lease_graceful_drain_count": 0,
        "last_node_lost_at": None,
        "verified_probe_passes": 10,
        "score_breakdown_json": {},
        "shadow_score": 0.0,
        "shadow_weight_bps": 0,
        "created_at": now,
        "updated_at": now,
    }
    defaults.update(overrides)
    # Scoring reads hourly buckets; spell the totals above out as buckets.
    hour = int(now.timestamp()) // 3600
    day, week = defaults["uptime_seconds_24h"], defaults["uptime_seconds_7d"]
    buckets: dict[str, int] = {}
    for start, count, seconds in ((0, 24, day), (24, 144, week - day)):
        for i in range(start, start + count):
            take = min(3600, max(0, seconds))
            buckets[str(hour - i)] = take
            seconds -= take
    defaults.setdefault("uptime_hours", buckets)
    defaults.setdefault(
        "restart_hours", {str(hour): defaults["unscheduled_restarts_7d"]}
    )
    return MacComputeNode(**defaults)


def test_im_v2_fiber_m4_pro_strongly_beats_flaky_wifi_m4_pro() -> None:
    """Identical Apple M4 Pro hardware: rock-solid fiber vs flaky Wi-Fi."""
    settings = MacComputeSettingsValues()
    now = datetime(2026, 12, 21, 18, 0, 0, tzinfo=UTC)

    fiber_node = _make_node(
        node_id="node-fiber-m4-pro",
        uptime_seconds_24h=86_400,
        uptime_seconds_7d=604_800,
        consecutive_uptime_seconds=604_800,
        unscheduled_restarts_7d=0,
        network_latency_ewma_ms=12.0,
        network_latency_p95_ms=18.0,
        network_jitter_ms=2.0,
        network_upload_mbps=900.0,
        network_download_mbps=950.0,
        lease_completed_count=20,
        lease_node_lost_count=0,
    )
    wifi_flaky_node = _make_node(
        node_id="node-wifi-flaky-m4-pro",
        uptime_seconds_24h=50_000,
        uptime_seconds_7d=240_000,
        consecutive_uptime_seconds=3 * 3600,
        unscheduled_restarts_7d=4,
        network_latency_ewma_ms=180.0,
        network_latency_p95_ms=310.0,
        network_jitter_ms=55.0,
        network_upload_mbps=20.0,
        network_download_mbps=60.0,
        lease_completed_count=5,
        lease_failed_start_count=1,
        lease_node_lost_count=1,
        last_node_lost_at=now - timedelta(hours=2),
    )

    bd_fiber = mac_lane.compute_node_score_breakdown(
        fiber_node, settings=settings, probe_total=10, probe_passed=10, now=now
    )
    bd_wifi = mac_lane.compute_node_score_breakdown(
        wifi_flaky_node, settings=settings, probe_total=10, probe_passed=7, now=now
    )

    assert bd_fiber.capacity_factor == pytest.approx(bd_wifi.capacity_factor)
    assert bd_fiber.uptime_factor == 1.0
    assert bd_fiber.network_factor == 1.0
    assert bd_fiber.reliability_factor == pytest.approx(1.10)
    assert bd_wifi.uptime_factor < 0.25
    assert bd_wifi.network_factor < 0.35
    assert bd_wifi.reliability_factor < 0.60
    # Clear >20x separation on identical hardware
    assert bd_fiber.composite_score > bd_wifi.composite_score * 20.0

    # Largest-remainder allocation in shadow mode gives fiber >95% of shadow pool
    weights = mac_lane.allocate_bps_largest_remainder(
        {
            fiber_node.node_id: bd_fiber.composite_score,
            wifi_flaky_node.node_id: bd_wifi.composite_score,
        },
        settings.shadow_emission_share_bps,
    )
    assert sum(weights.values()) == settings.shadow_emission_share_bps
    assert weights[fiber_node.node_id] > 950
    assert weights[wifi_flaky_node.node_id] < 50


def test_im_v2_node_lost_slash_vs_graceful_drain_and_time_decay_recovery() -> None:
    """Abrupt node_lost slashes & decays over time; graceful drain does not."""
    from ditto.db.models import MacComputeLeaseOutcome

    settings = MacComputeSettingsValues()
    t0 = datetime(2026, 12, 21, 18, 0, 0, tzinfo=UTC)

    clean_node = _make_node(lease_completed_count=10, lease_graceful_drain_count=0)
    drained_node = _make_node(lease_completed_count=10, lease_graceful_drain_count=8)

    bd_clean = mac_lane.compute_node_score_breakdown(
        clean_node, settings=settings, now=t0, lease_outcomes=[]
    )
    drain_events = [
        MacComputeLeaseOutcome(
            event_id=f"drain-{i}",
            node_id=drained_node.node_id,
            lease_id=f"lease-{i}",
            outcome="lease_graceful_drain",
            recorded_by="compute_router",
            occurred_at=t0 - timedelta(minutes=i),
            recorded_at=t0,
        )
        for i in range(8)
    ]
    bd_drained = mac_lane.compute_node_score_breakdown(
        drained_node, settings=settings, now=t0, lease_outcomes=drain_events
    )
    # Graceful drain must suffer ZERO reliability slash
    assert bd_drained.reliability_factor == bd_clean.reliability_factor
    assert bd_drained.composite_score == bd_clean.composite_score
    assert bd_drained.decayed_node_lost_faults == 0.0

    # 1 abrupt mid-lease node_lost event slashes ~45% immediately
    lost_event = MacComputeLeaseOutcome(
        event_id="lost-1",
        node_id=clean_node.node_id,
        lease_id="lease-lost-1",
        outcome="lease_node_lost",
        recorded_by="compute_router",
        occurred_at=t0,
        recorded_at=t0,
    )
    bd_t0 = mac_lane.compute_node_score_breakdown(
        clean_node, settings=settings, now=t0, lease_outcomes=[lost_event]
    )
    assert bd_t0.decayed_node_lost_faults == pytest.approx(1.0)
    assert bd_t0.reliability_factor == pytest.approx(1.05 * 0.55, rel=1e-4)

    # Time-decay recovery over 72h (1 half-life), 144h (2 half-lives), 336h (2 weeks)
    def still_reporting_after(hours: int) -> Any:
        at = t0 + timedelta(hours=hours)
        return mac_lane.compute_node_score_breakdown(
            _make_node(
                lease_completed_count=10,
                lease_graceful_drain_count=0,
                last_heartbeat_at=at,
            ),
            settings=settings,
            now=at,
            lease_outcomes=[lost_event],
        )

    bd_72h = still_reporting_after(72)
    bd_144h = still_reporting_after(144)
    bd_336h = still_reporting_after(336)

    assert bd_72h.decayed_node_lost_faults == pytest.approx(0.5, rel=1e-4)
    assert bd_144h.decayed_node_lost_faults == pytest.approx(0.25, rel=1e-4)
    assert (
        bd_t0.reliability_factor
        < bd_72h.reliability_factor
        < bd_144h.reliability_factor
        < bd_336h.reliability_factor
        < bd_clean.reliability_factor
    )
    assert bd_336h.reliability_factor > 1.0

    # Repeated abrupt drops hit reliability floor cleanly
    many_lost = [
        MacComputeLeaseOutcome(
            event_id=f"lost-many-{i}",
            node_id=clean_node.node_id,
            lease_id=f"lease-many-{i}",
            outcome="lease_node_lost",
            recorded_by="compute_router",
            occurred_at=t0,
            recorded_at=t0,
        )
        for i in range(10)
    ]
    bd_floor = mac_lane.compute_node_score_breakdown(
        clean_node, settings=settings, now=t0, lease_outcomes=many_lost
    )
    assert bd_floor.reliability_factor == settings.scoring_params.reliability_floor


def test_im_v2_multi_day_uptime_ramp_and_restart_penalty() -> None:
    """Freshly rebooted node cannot match a 7-day rock-solid node."""
    settings = MacComputeSettingsValues()
    now = datetime(2026, 12, 21, 18, 0, 0, tzinfo=UTC)

    rock_solid = _make_node(
        uptime_seconds_24h=86_400,
        uptime_seconds_7d=604_800,
        consecutive_uptime_seconds=168 * 3600,
        unscheduled_restarts_7d=0,
    )
    ramping_24h = _make_node(
        uptime_seconds_24h=86_400,
        uptime_seconds_7d=86_400,
        consecutive_uptime_seconds=24 * 3600,
        unscheduled_restarts_7d=0,
    )
    freshly_rebooted = _make_node(
        uptime_seconds_24h=86_400,
        uptime_seconds_7d=86_400,
        consecutive_uptime_seconds=1800,
        unscheduled_restarts_7d=3,
    )
    chronic_crasher = _make_node(
        uptime_seconds_24h=86_400,
        uptime_seconds_7d=86_400,
        consecutive_uptime_seconds=600,
        unscheduled_restarts_7d=12,
    )

    bd_solid = mac_lane.compute_node_score_breakdown(
        rock_solid, settings=settings, now=now
    )
    bd_24h = mac_lane.compute_node_score_breakdown(
        ramping_24h, settings=settings, now=now
    )
    bd_reboot = mac_lane.compute_node_score_breakdown(
        freshly_rebooted, settings=settings, now=now
    )
    bd_crash = mac_lane.compute_node_score_breakdown(
        chronic_crasher, settings=settings, now=now
    )

    assert bd_solid.uptime_factor == 1.0
    assert bd_solid.uptime_streak_multiplier == 1.0
    assert bd_solid.uptime_restart_multiplier == 1.0
    assert (
        bd_solid.uptime_factor
        > bd_24h.uptime_factor
        > bd_reboot.uptime_factor
        > bd_crash.uptime_factor
    )
    assert bd_solid.uptime_factor > bd_reboot.uptime_factor * 4.0


def test_im_v2_network_edge_cases_and_anti_gaming_bounds() -> None:
    """Handle 0, missing, extreme outliers, NaN/Inf, hardware caps, and anti-Sybil."""
    import math

    settings = MacComputeSettingsValues()
    now = datetime(2026, 12, 21, 18, 0, 0, tzinfo=UTC)

    # 1. Missing telemetry -> network_unprobed_factor (0.65)
    unprobed = _make_node(
        network_latency_ewma_ms=None,
        network_latency_p95_ms=None,
        network_jitter_ms=None,
        network_upload_mbps=None,
        network_download_mbps=None,
    )
    bd_unprobed = mac_lane.compute_node_score_breakdown(
        unprobed, settings=settings, now=now
    )
    assert bd_unprobed.network_probed is False
    assert bd_unprobed.network_factor == settings.scoring_params.network_unprobed_factor

    # 2. Zero bandwidth + extreme latency/jitter -> clamped at network_floor
    awful_net = _make_node(
        network_latency_ewma_ms=10_000.0,
        network_latency_p95_ms=50_000.0,
        network_jitter_ms=5_000.0,
        network_upload_mbps=0.0,
        network_download_mbps=0.0,
    )
    bd_awful = mac_lane.compute_node_score_breakdown(
        awful_net, settings=settings, now=now
    )
    assert bd_awful.network_probed is True
    assert bd_awful.network_factor == settings.scoring_params.network_floor

    # 3. Zero latency/jitter + gigabit fiber -> clamped at 1.0
    perfect_net = _make_node(
        network_latency_ewma_ms=0.0,
        network_latency_p95_ms=0.0,
        network_jitter_ms=0.0,
        network_upload_mbps=10_000.0,
        network_download_mbps=10_000.0,
    )
    bd_perfect = mac_lane.compute_node_score_breakdown(
        perfect_net, settings=settings, now=now
    )
    assert bd_perfect.network_factor == 1.0

    # 4. NaN, +Inf, -Inf, negative values NEVER yield NaN/Inf or boost scores
    poisoned = _make_node(
        metal_gflops=float("nan"),
        network_latency_ewma_ms=float("nan"),
        network_latency_p95_ms=float("-inf"),
        network_jitter_ms=-50.0,
        network_upload_mbps=float("inf"),
        network_download_mbps=float("nan"),
    )
    bd_poison = mac_lane.compute_node_score_breakdown(
        poisoned, settings=settings, now=now
    )
    assert math.isfinite(bd_poison.composite_score)
    assert bd_poison.composite_score >= 0.0
    assert bd_poison.network_probed is False
    assert bd_poison.network_factor == settings.scoring_params.network_unprobed_factor

    # 5. Anti-gaming hardware caps: inflated 1e9 GFLOPS / 64 VM slots are capped
    huge_cap = _make_node(
        metal_gflops=1e9,
        unified_memory_bytes=100 * 1024**4,
        max_vm_slots=64,
        available_vm_slots=64,
    )
    capped_ref = _make_node(
        metal_gflops=60_000.0,
        unified_memory_bytes=256 * 1024**3,
        max_vm_slots=2,
        available_vm_slots=2,
    )
    bd_huge = mac_lane.compute_node_score_breakdown(
        huge_cap, settings=settings, now=now
    )
    bd_ref = mac_lane.compute_node_score_breakdown(
        capped_ref, settings=settings, now=now
    )
    assert bd_huge.capacity_factor == pytest.approx(bd_ref.capacity_factor)

    # 6. Anti-Sybil per-hotkey normalization above diminishing_returns_start
    bd_hk_8 = mac_lane.compute_node_score_breakdown(
        perfect_net, settings=settings, now=now, hotkey_active_node_count=8
    )
    bd_hk_20 = mac_lane.compute_node_score_breakdown(
        perfect_net, settings=settings, now=now, hotkey_active_node_count=20
    )
    assert bd_hk_8.sybil_factor == 1.0
    assert 0.0 < bd_hk_20.sybil_factor < 1.0
    assert bd_hk_20.composite_score < bd_hk_8.composite_score


def test_largest_remainder_bps_conservation_and_non_finite_safety() -> None:
    """BPS allocation always sums exactly to target_bps and ignores NaN/Inf/<=0."""
    for n in (1, 3, 7, 13):
        scores = {f"node-{i}": 1.0 + (i * 0.137) for i in range(n)}
        for target in (0, 1000, 10_000):
            alloc = mac_lane.allocate_bps_largest_remainder(scores, target)
            assert sum(alloc.values()) == target
            assert all(v >= 0 for v in alloc.values())

    dirty = {
        "good-a": 2.0,
        "good-b": 1.0,
        "nan-node": float("nan"),
        "inf-node": float("inf"),
        "neg-node": -5.0,
        "zero-node": 0.0,
    }
    alloc_dirty = mac_lane.allocate_bps_largest_remainder(dirty, 1000)
    assert sum(alloc_dirty.values()) == 1000
    assert alloc_dirty["good-a"] == 667
    assert alloc_dirty["good-b"] == 333
    assert alloc_dirty["nan-node"] == 0
    assert alloc_dirty["inf-node"] == 0
    assert alloc_dirty["neg-node"] == 0
    assert alloc_dirty["zero-node"] == 0


# ---------------------------------------------------------------------------
# IM v2 End-to-End API Integration Tests (Network, Leases, Audit Settings)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_im_v2_e2e_network_probes_lease_outcomes_and_audit_settings(
    mac_compute_client: AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    client = mac_compute_client

    # Register two identical Apple M4 Pro nodes: fiber_node vs flaky_node
    async def _register(hotkey: str, fp: str) -> tuple[str, ec.EllipticCurvePrivateKey]:
        ch = (
            await client.post(
                "/api/v1/mac-compute/challenge", json={"miner_hotkey": hotkey}
            )
        ).json()["challenge"]
        report, key, nid = _make_signed_v126_report(
            challenge=ch,
            hardware_fingerprint=fp,
            binary_sha256=DEFAULT_V1261_BINARY_SHA256,
        )
        resp = await client.post(
            "/api/v1/mac-compute/register",
            json={
                "miner_hotkey": hotkey,
                "challenge": ch,
                "source": "standalone_miner",
                "attestation_report": report,
                "capabilities": {
                    "chip_model": "Apple M4 Pro",
                    "hardware_model": "Mac16,11",
                    "unified_memory_bytes": 64 * 1024**3,
                    "total_physical_cores": 14,
                    "metal_gflops": 9100.0,
                    "max_vm_slots": 2,
                    "available_vm_slots": 2,
                },
            },
        )
        assert resp.status_code == 201
        return nid, key

    fiber_id, fiber_key = await _register("hk_fiber_operator", "fp-e2e-fiber-m4")
    flaky_id, flaky_key = await _register("hk_flaky_operator", "fp-e2e-flaky-m4")

    # 1. Multi-window uptime observed by the server
    await _set_node(
        session_maker,
        fiber_id,
        uptime_hours=_full_hours(168),
        uptime_seconds_24h=86_400,
        uptime_seconds_7d=604_800,
        consecutive_uptime_seconds=604_800,
    )
    await _set_node(
        session_maker,
        flaky_id,
        uptime_hours=_full_hours(12),
        uptime_seconds_24h=43_200,
        uptime_seconds_7d=200_000,
        consecutive_uptime_seconds=7200,
        restart_hours={str(int(datetime.now(UTC).timestamp()) // 3600): 4},
    )

    # 2. Active network probes: fiber vs high-latency low-bandwidth Wi-Fi
    for lat, jit in ((10.0, 1.5), (14.0, 2.0), (12.0, 1.8)):
        r = await client.post(
            "/api/v1/admin/mac-compute/probe-receipt",
            headers=ADMIN_HEADERS,
            json={
                "node_id": fiber_id,
                "probe_type": "network",
                "passed": True,
                "latency_ms": lat,
                "jitter_ms": jit,
                "upload_mbps": 900.0,
                "download_mbps": 950.0,
                "actor": "network-prober",
            },
        )
        assert r.status_code == 201
        assert r.json()["upload_mbps"] == 900.0

    for lat, jit in ((190.0, 48.0), (260.0, 58.0), (220.0, 52.0)):
        r = await client.post(
            "/api/v1/admin/mac-compute/probe-receipt",
            headers=ADMIN_HEADERS,
            json={
                "node_id": flaky_id,
                "probe_type": "network",
                "passed": True,
                "latency_ms": lat,
                "jitter_ms": jit,
                "upload_mbps": 25.0,
                "download_mbps": 60.0,
                "actor": "network-prober",
            },
        )
        assert r.status_code == 201

    # 3. Lease outcomes: completed + graceful drain on fiber vs node_lost on flaky
    comp = await client.post(
        "/api/v1/admin/mac-compute/lease-outcome",
        headers=ADMIN_HEADERS,
        json={
            "event_id": "evt-fiber-complete-1",
            "node_id": fiber_id,
            "lease_id": "lease-f-1",
            "outcome": "lease_completed",
            "duration_seconds": 1800.0,
            "actor": "compute_router",
        },
    )
    assert comp.status_code == 201
    assert comp.json()["idempotent_replay"] is False

    # Replay exact event_id -> idempotent_replay=True, no double counting
    comp_replay = await client.post(
        "/api/v1/admin/mac-compute/lease-outcome",
        headers=ADMIN_HEADERS,
        json={
            "event_id": "evt-fiber-complete-1",
            "node_id": fiber_id,
            "lease_id": "lease-f-1",
            "outcome": "lease_completed",
            "duration_seconds": 1800.0,
            "actor": "compute_router",
        },
    )
    assert comp_replay.status_code == 201
    assert comp_replay.json()["idempotent_replay"] is True

    # Conflicting payload for same event_id -> 409 Conflict
    comp_conflict = await client.post(
        "/api/v1/admin/mac-compute/lease-outcome",
        headers=ADMIN_HEADERS,
        json={
            "event_id": "evt-fiber-complete-1",
            "node_id": fiber_id,
            "lease_id": "lease-f-1",
            "outcome": "lease_node_lost",
            "actor": "compute_router",
        },
    )
    assert comp_conflict.status_code == 409

    # Graceful drain on fiber -> no slash
    before_drain = (await client.get(f"/api/v1/mac-compute/nodes/{fiber_id}")).json()
    drain_resp = await client.post(
        "/api/v1/admin/mac-compute/lease-outcome",
        headers=ADMIN_HEADERS,
        json={
            "event_id": "evt-fiber-drain-1",
            "node_id": fiber_id,
            "lease_id": "lease-f-2",
            "outcome": "lease_graceful_drain",
            "actor": "compute_router",
        },
    )
    assert drain_resp.status_code == 201
    after_drain = (await client.get(f"/api/v1/mac-compute/nodes/{fiber_id}")).json()
    assert after_drain["lease_completed_count"] == 1  # replay did not double-count
    assert after_drain["lease_graceful_drain_count"] == 1
    assert (
        after_drain["score_breakdown"]["reliability_factor"]
        == before_drain["score_breakdown"]["reliability_factor"]
    )

    # Abrupt mid-lease drop on flaky -> steep reliability slash
    lost_resp = await client.post(
        "/api/v1/admin/mac-compute/lease-outcome",
        headers=ADMIN_HEADERS,
        json={
            "event_id": "evt-flaky-lost-1",
            "node_id": flaky_id,
            "lease_id": "lease-k-1",
            "outcome": "lease_node_lost",
            "actor": "compute_router",
        },
    )
    assert lost_resp.status_code == 201
    assert lost_resp.json()["node_score_breakdown"]["reliability_factor"] < 0.60

    # Verify leaderboard separation, score_breakdown exposure & strict shadow safety
    lb = (await client.get("/api/v1/mac-compute/leaderboard")).json()
    assert lb["mode"] == "shadow"
    assert lb["live_emissions_active"] is False
    assert lb["live_emission_share_bps"] == 0
    nodes_by_id = {n["node_id"]: n for n in lb["nodes"]}
    fiber_row = nodes_by_id[fiber_id]
    flaky_row = nodes_by_id[flaky_id]

    assert fiber_row["score_breakdown"]["formula_version"] == "v2"
    assert fiber_row["score_breakdown"]["network_probed"] is True
    assert fiber_row["score_breakdown"]["network_factor"] == pytest.approx(1.0)
    assert flaky_row["score_breakdown"]["network_factor"] < 0.40
    assert fiber_row["shadow_score"] > flaky_row["shadow_score"] * 15.0
    assert fiber_row["shadow_weight_bps"] + flaky_row["shadow_weight_bps"] == 1000
    assert fiber_row["shadow_weight_bps"] > 900
    assert fiber_row["live_weight_bps"] == 0
    assert flaky_row["live_weight_bps"] == 0

    # Lease outcomes listing & status totals
    outcomes_page = (
        await client.get(
            "/api/v1/admin/mac-compute/lease-outcomes",
            headers=ADMIN_HEADERS,
            params={"outcome": "lease_node_lost"},
        )
    ).json()
    assert outcomes_page["count"] == 1
    assert outcomes_page["items"][0]["node_id"] == flaky_id

    st = (await client.get("/api/v1/mac-compute/status")).json()
    assert st["total_lease_outcomes"] == 3
    assert st["total_lease_node_lost"] == 1
    assert st["total_live_weight_bps"] == 0

    # 4. Audit-logged configurable IM v2 weights via settings update
    cur_cfg = (
        await client.get("/api/v1/admin/mac-compute/settings", headers=ADMIN_HEADERS)
    ).json()
    ver0 = cur_cfg["version"]
    new_settings = dict(cur_cfg["settings"])
    new_params = dict(new_settings["scoring_params"])
    new_params["reliability_node_lost_slash"] = 0.70
    new_settings["scoring_params"] = new_params

    upd = await client.post(
        "/api/v1/admin/mac-compute/settings",
        headers=ADMIN_HEADERS,
        json={
            "expected_version": ver0,
            "settings": new_settings,
            "reason": "Increase node_lost slash to 70% in IM v2 shadow calibration",
            "actor": "peyton@omniaura.ai",
            "confirmation": mac_compute_settings_confirmation("shadow"),
        },
    )
    assert upd.status_code == 200
    upd_body = upd.json()
    assert upd_body["version"] == ver0 + 1
    assert upd_body["live_emissions_active"] is False
    assert upd_body["settings"]["mode"] == "shadow"
    assert upd_body["settings"]["scoring_params"]["reliability_node_lost_slash"] == 0.70
    assert len(upd_body["history"]) == 1
    assert upd_body["history"][0]["version"] == ver0 + 1
    assert upd_body["history"][0]["actor"] == "peyton@omniaura.ai"

    # Fleet weights were immediately recomputed with the stricter 70% slash
    flaky_after = (await client.get(f"/api/v1/mac-compute/nodes/{flaky_id}")).json()
    assert flaky_after["score_breakdown"]["reliability_factor"] == pytest.approx(
        0.30, rel=1e-3
    )
    assert flaky_after["live_weight_bps"] == 0

    # 5. Wire API rejects negative & non-finite telemetry on network probe
    bad_neg = await client.post(
        "/api/v1/admin/mac-compute/probe-receipt",
        headers=ADMIN_HEADERS,
        json={
            "node_id": fiber_id,
            "probe_type": "network",
            "passed": True,
            "latency_ms": -5.0,
        },
    )
    assert bad_neg.status_code == 422

    bad_inf = await client.post(
        "/api/v1/admin/mac-compute/probe-receipt",
        headers={**ADMIN_HEADERS, "Content-Type": "application/json"},
        content=(
            f'{{"node_id": "{fiber_id}", "probe_type": "network", '
            f'"passed": true, "upload_mbps": Infinity}}'
        ),
    )
    assert bad_inf.status_code == 422

    # 6. Heartbeat graceful drain vs unscheduled restart tracking
    drain_hb = await client.post(
        "/api/v1/mac-compute/heartbeat",
        json=_heartbeat(
            fiber_key, fiber_id, "hk_fiber_operator", slots=0, draining=True
        ),
    )
    assert drain_hb.status_code == 200
    assert drain_hb.json()["status"] == "drained"
    assert drain_hb.json()["unscheduled_restarts_7d"] == 0

    crash_hb = await client.post(
        "/api/v1/mac-compute/heartbeat",
        json=_heartbeat(
            flaky_key, flaky_id, "hk_flaky_operator", unscheduled_restart=True
        ),
    )
    assert crash_hb.status_code == 200
    assert crash_hb.json()["unscheduled_restarts_7d"] == 5
    assert crash_hb.json()["consecutive_uptime_seconds"] == 0


def test_im_v2_uptime_factor_respects_configured_floor() -> None:
    """Severe streak and restart penalties must never breach uptime_floor."""
    from ditto.api_models.mac_compute import MacComputeScoringParams

    now = datetime(2026, 12, 21, 18, 0, 0, tzinfo=UTC)
    settings = MacComputeSettingsValues(
        scoring_params=MacComputeScoringParams(uptime_floor=0.22)
    )
    worst_case_node = _make_node(
        uptime_seconds_24h=0,
        uptime_seconds_7d=0,
        consecutive_uptime_seconds=0,
        unscheduled_restarts_7d=20,
    )
    bd = mac_lane.compute_node_score_breakdown(
        worst_case_node, settings=settings, now=now
    )
    assert bd.uptime_factor == pytest.approx(0.22)


def test_silent_node_goes_offline_and_scores_zero() -> None:
    """A node that stops reporting loses its score with no write to its row."""
    settings = MacComputeSettingsValues()
    seen = datetime(2026, 12, 21, 18, 0, 0, tzinfo=UTC)
    node = _make_node(last_heartbeat_at=seen)
    limit = timedelta(seconds=mac_lane.NODE_OFFLINE_AFTER_SECONDS)

    def score(at: datetime) -> float:
        return mac_lane.compute_node_shadow_score(node, settings=settings, now=at)

    assert mac_lane.effective_node_status(node, now=seen + limit) == "active"
    assert score(seen + limit) > 0.0

    late = seen + limit + timedelta(seconds=1)
    assert mac_lane.effective_node_status(node, now=late) == "offline"
    assert score(late) == 0.0
    assert node.status == "active"

    never_reported = _make_node(last_heartbeat_at=None)
    assert mac_lane.effective_node_status(never_reported, now=seen) == "offline"
    # A deliberate state is kept however long the node stays silent.
    paused = _make_node(status="paused", last_heartbeat_at=seen)
    assert mac_lane.effective_node_status(paused, now=late) == "paused"


@pytest.mark.asyncio
async def test_offline_node_yields_weight_and_capacity_on_reads(
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    """Reads drop a silent node without waiting for another node to write."""
    now = datetime.now(UTC)
    settings = MacComputeSettingsValues()
    async with session_maker() as session:
        session.add_all(
            [
                _make_node(
                    node_id="node-live",
                    node_fingerprint="fp-live",
                    owner_hotkey="hk_live",
                    last_heartbeat_at=now,
                ),
                _make_node(
                    node_id="node-silent",
                    node_fingerprint="fp-silent",
                    owner_hotkey="hk_silent",
                    last_heartbeat_at=now - timedelta(days=2),
                    # What the last write before the silence left behind.
                    shadow_score=0.33,
                    shadow_weight_bps=1000,
                ),
            ]
        )
        await session.commit()

        board = await mac_lane.build_leaderboard(session)
        rows = {n.node_id: n for n in board.nodes}
        assert rows["node-silent"].status == "offline"
        assert rows["node-silent"].shadow_weight_bps == 0
        assert rows["node-silent"].shadow_score == 0.0
        assert rows["node-live"].shadow_weight_bps == settings.shadow_emission_share_bps
        assert board.active_tier2_nodes == 1
        assert board.available_vm_slots == 2
        assert board.nodes[0].node_id == "node-live"

        status = await mac_lane.build_status(session)
        assert (status.total_nodes, status.active_nodes) == (2, 1)
        assert status.total_shadow_weight_bps == settings.shadow_emission_share_bps

        for wanted, expected in (("active", "node-live"), ("offline", "node-silent")):
            page = await mac_lane.list_nodes(session, status=wanted)
            assert [n.node_id for n in page.items] == [expected]
            assert page.count == 1
        assert (await mac_lane.get_node(session, "node-silent")).status == "offline"


@pytest.mark.asyncio
async def test_im_v2_delayed_heartbeat_not_counted_as_unscheduled_restart(
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    """A long gap is not a restart, but it ends the streak and earns nothing."""
    from ditto.api_models.mac_compute import (
        MacComputeChallengeRequest,
        MacComputeHeartbeatRequest,
        MacComputeRegisterRequest,
    )

    t0 = datetime(2026, 12, 21, 18, 0, 0, tzinfo=UTC)
    async with session_maker() as session:
        ch = await mac_lane.mint_challenge(
            session,
            MacComputeChallengeRequest(miner_hotkey="hk_gap_test"),
            now=t0,
        )
        raw_report, key, node_id = _make_signed_v126_report(
            challenge=ch.challenge,
            timestamp=t0,
            hardware_fingerprint="fp-gap-test-001",
            binary_sha256=DEFAULT_V1261_BINARY_SHA256,
        )
        await mac_lane.register_node(
            session,
            MacComputeRegisterRequest.model_validate(
                {
                    "miner_hotkey": "hk_gap_test",
                    "challenge": ch.challenge,
                    "source": "standalone_miner",
                    "attestation_report": raw_report,
                }
            ),
            now=t0,
        )
        node = await session.get(MacComputeNode, node_id)
        assert node is not None
        node.uptime_hours = _full_hours(2, now=t0 - timedelta(hours=1))
        node.consecutive_uptime_seconds = 7200

        # Delayed heartbeat 1800s later (>900s) without explicit restart flag
        delayed = await mac_lane.heartbeat_node(
            session,
            MacComputeHeartbeatRequest.model_validate(
                _heartbeat(
                    key, node_id, "hk_gap_test", now=t0 + timedelta(seconds=1800)
                )
            ),
            now=t0 + timedelta(seconds=1800),
        )
        assert delayed.unscheduled_restarts_7d == 0
        assert delayed.consecutive_uptime_seconds == 0
        assert delayed.uptime_seconds_24h == 7200
        assert delayed.uptime_seconds_7d == 7200

        # Explicit unscheduled_restart still increments counter and resets streak
        restarted = await mac_lane.heartbeat_node(
            session,
            MacComputeHeartbeatRequest.model_validate(
                _heartbeat(
                    key,
                    node_id,
                    "hk_gap_test",
                    now=t0 + timedelta(seconds=1860),
                    unscheduled_restart=True,
                )
            ),
            now=t0 + timedelta(seconds=1860),
        )
        assert restarted.unscheduled_restarts_7d == 1
        assert restarted.consecutive_uptime_seconds == 0
        await session.commit()


@pytest.mark.asyncio
async def test_im_v2_future_dated_lease_outcome_capped_at_server_time(
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    """Future occurred_at is capped at server ts; >30d old events stay excluded."""
    from ditto.api_models.mac_compute import (
        MacComputeChallengeRequest,
        MacComputeHeartbeatRequest,
        MacComputeLeaseOutcomeRequest,
        MacComputeRegisterRequest,
    )

    t0 = datetime(2026, 12, 21, 18, 0, 0, tzinfo=UTC)
    async with session_maker() as session:
        ch = await mac_lane.mint_challenge(
            session,
            MacComputeChallengeRequest(miner_hotkey="hk_future_evt"),
            now=t0,
        )
        raw_report, key, node_id = _make_signed_v126_report(
            challenge=ch.challenge,
            timestamp=t0,
            hardware_fingerprint="fp-future-evt-001",
            binary_sha256=DEFAULT_V1261_BINARY_SHA256,
        )
        await mac_lane.register_node(
            session,
            MacComputeRegisterRequest.model_validate(
                {
                    "miner_hotkey": "hk_future_evt",
                    "challenge": ch.challenge,
                    "source": "standalone_miner",
                    "attestation_report": raw_report,
                }
            ),
            now=t0,
        )

        # 1. Event older than the 30-day lookback stays old & excluded from scoring
        old_res = await mac_lane.record_lease_outcome(
            session,
            MacComputeLeaseOutcomeRequest(
                event_id="evt-ancient-lost",
                node_id=node_id,
                lease_id="lease-ancient",
                outcome="lease_node_lost",
                occurred_at=t0 - timedelta(days=45),
                actor="compute_router",
            ),
            now=t0,
        )
        assert old_res.occurred_at == t0 - timedelta(days=45)
        assert old_res.node_score_breakdown is not None
        assert old_res.node_score_breakdown.decayed_node_lost_faults == 0.0

        # 2. Future-dated lease_node_lost is capped at server timestamp t0
        future_res = await mac_lane.record_lease_outcome(
            session,
            MacComputeLeaseOutcomeRequest(
                event_id="evt-future-lost",
                node_id=node_id,
                lease_id="lease-future",
                outcome="lease_node_lost",
                occurred_at=t0 + timedelta(days=10),
                actor="compute_router",
            ),
            now=t0,
        )
        assert future_res.occurred_at == t0
        assert future_res.node_score_breakdown is not None
        assert (
            future_res.node_score_breakdown.decayed_node_lost_faults
            == pytest.approx(1.0)
        )

        # 3. After one 72h half-life, the fault decays to 0.5 instead of staying at 1.0
        settings, _ = await mac_lane.load_settings(session)
        later = t0 + timedelta(hours=72)
        await mac_lane.heartbeat_node(
            session,
            MacComputeHeartbeatRequest.model_validate(
                _heartbeat(key, node_id, "hk_future_evt", now=later)
            ),
            now=later,
        )
        fleet = await mac_lane.score_fleet(session, settings=settings, now=later)
        assert fleet.breakdowns[node_id].decayed_node_lost_faults == pytest.approx(
            0.5, rel=1e-3
        )
        await session.commit()


@pytest.mark.asyncio
async def test_im_v2_concurrent_duplicate_lease_outcomes_are_idempotent(
    mac_compute_client: AsyncClient,
) -> None:
    """Concurrent submissions of the same event_id never 500 or double-count."""
    client = mac_compute_client

    async def _register(hotkey: str, fp: str) -> str:
        ch = (
            await client.post(
                "/api/v1/mac-compute/challenge", json={"miner_hotkey": hotkey}
            )
        ).json()["challenge"]
        report, _, nid = _make_signed_v126_report(
            challenge=ch,
            hardware_fingerprint=fp,
            binary_sha256=DEFAULT_V1261_BINARY_SHA256,
        )
        resp = await client.post(
            "/api/v1/mac-compute/register",
            json={
                "miner_hotkey": hotkey,
                "challenge": ch,
                "source": "standalone_miner",
                "attestation_report": report,
            },
        )
        assert resp.status_code == 201
        return nid

    node_a = await _register("hk_conc_a", "fp-conc-a")
    node_b = await _register("hk_conc_b", "fp-conc-b")

    # 1. Six concurrent identical submissions -> all 201, exactly 1 non-replay
    identical_payload = {
        "event_id": "evt-concurrent-same-1",
        "node_id": node_a,
        "lease_id": "lease-conc-1",
        "outcome": "lease_completed",
        "duration_seconds": 300.0,
        "actor": "compute_router",
    }
    responses = await asyncio.gather(
        *[
            client.post(
                "/api/v1/admin/mac-compute/lease-outcome",
                headers=ADMIN_HEADERS,
                json=identical_payload,
            )
            for _ in range(6)
        ]
    )
    assert all(r.status_code == 201 for r in responses)
    replays = [r.json()["idempotent_replay"] for r in responses]
    assert replays.count(False) == 1
    assert replays.count(True) == 5

    node_a_after = (await client.get(f"/api/v1/mac-compute/nodes/{node_a}")).json()
    assert node_a_after["lease_completed_count"] == 1

    # 2. Concurrent conflicting submissions across two nodes -> one 201, one 409
    conflict_responses = await asyncio.gather(
        client.post(
            "/api/v1/admin/mac-compute/lease-outcome",
            headers=ADMIN_HEADERS,
            json={
                "event_id": "evt-concurrent-conflict-1",
                "node_id": node_a,
                "lease_id": "lease-conc-2",
                "outcome": "lease_completed",
                "actor": "compute_router",
            },
        ),
        client.post(
            "/api/v1/admin/mac-compute/lease-outcome",
            headers=ADMIN_HEADERS,
            json={
                "event_id": "evt-concurrent-conflict-1",
                "node_id": node_b,
                "lease_id": "lease-conc-2",
                "outcome": "lease_node_lost",
                "actor": "compute_router",
            },
        ),
    )
    statuses = sorted(r.status_code for r in conflict_responses)
    assert statuses == [201, 409]


async def _register(
    client: AsyncClient,
    hotkey: str,
    *,
    fp: str,
    key: ec.EllipticCurvePrivateKey | None = None,
    job_isolation: str | None = "virtual-machine",
) -> tuple[Any, ec.EllipticCurvePrivateKey, str]:
    challenge = (
        await client.post(
            "/api/v1/mac-compute/challenge", json={"miner_hotkey": hotkey}
        )
    ).json()["challenge"]
    report, used_key, node_id = _make_signed_v126_report(
        private_key=key,
        challenge=challenge,
        hardware_fingerprint=fp,
        job_isolation=job_isolation,
    )
    response = await client.post(
        "/api/v1/mac-compute/register",
        json={
            "miner_hotkey": hotkey,
            "challenge": challenge,
            "attestation_report": report,
        },
    )
    return response, used_key, node_id


@pytest.mark.asyncio
async def test_heartbeat_requires_the_registered_node_key(
    mac_compute_client: AsyncClient,
) -> None:
    """The public node id and hotkey cannot drain a Mac or change its record."""
    client = mac_compute_client
    url = "/api/v1/mac-compute/heartbeat"
    created, key, node_id = await _register(client, "hk_owner", fp="fp-signed")
    assert created.status_code == 201

    good = _heartbeat(key, node_id, "hk_owner")
    unsigned = {k: v for k, v in good.items() if k != "signature_base64"}
    assert (await client.post(url, json=unsigned)).status_code == 422

    attacker = ec.generate_private_key(ec.SECP256R1())
    forged = _heartbeat(attacker, node_id, "hk_owner", slots=0, draining=True)
    assert (await client.post(url, json=forged)).status_code == 403

    # Every signed field is covered: changing one invalidates the signature.
    for change in (
        {"draining": True},
        {"paused": True},
        {"unscheduled_restart": True},
        {"available_vm_slots": 0},
        {"max_vm_slots": 1},
        {"sequence": good["sequence"] + 1},
        {"signature_base64": "not base64"},
    ):
        tampered = await client.post(url, json={**good, **change})
        assert tampered.status_code == 403, change

    node = (await client.get(f"/api/v1/mac-compute/nodes/{node_id}")).json()
    assert node["status"] == "active"
    assert (await client.post(url, json=good)).status_code == 200


@pytest.mark.asyncio
async def test_heartbeat_replays_and_stale_sequences_are_refused(
    mac_compute_client: AsyncClient,
) -> None:
    client = mac_compute_client
    url = "/api/v1/mac-compute/heartbeat"
    _, key, node_id = await _register(client, "hk_replay", fp="fp-replay")
    now = datetime.now(UTC)

    first = _heartbeat(key, node_id, "hk_replay", now=now)
    assert (await client.post(url, json=first)).status_code == 200
    assert (await client.post(url, json=first)).status_code == 409
    older = _heartbeat(key, node_id, "hk_replay", now=now - timedelta(seconds=5))
    assert (await client.post(url, json=older)).status_code == 409
    for offset in (-300, 300):
        body = _heartbeat(
            key, node_id, "hk_replay", now=now + timedelta(seconds=offset)
        )
        assert (await client.post(url, json=body)).status_code == 403

    concurrent = _heartbeat(
        key, node_id, "hk_replay", now=now + timedelta(milliseconds=1500)
    )
    results = await asyncio.gather(
        *[client.post(url, json=concurrent) for _ in range(5)]
    )
    assert sorted(r.status_code for r in results) == [200, 409, 409, 409, 409]


@pytest.mark.asyncio
async def test_public_fingerprint_and_hotkey_cannot_replace_a_node_key(
    mac_compute_client: AsyncClient,
) -> None:
    client = mac_compute_client
    _, key, node_id = await _register(client, "hk_victim", fp="fp-victim")

    takeover, _, _ = await _register(client, "hk_victim", fp="fp-victim")
    assert takeover.status_code == 409
    renewed, _, renewed_id = await _register(
        client, "hk_victim", fp="fp-victim", key=key
    )
    assert renewed.status_code == 201
    assert renewed_id == node_id
    beat = await client.post(
        "/api/v1/mac-compute/heartbeat", json=_heartbeat(key, node_id, "hk_victim")
    )
    assert beat.status_code == 200


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("attested", "listed", "reason"),
    [
        (None, "unattested", "job-isolation-not-attested"),
        ("os-sandbox", "os-sandbox", "job-isolation-os-sandbox-only"),
        ("none", "none", "job-isolation-no-job-runtime"),
        ("made-up", "unattested", "job-isolation-not-attested"),
    ],
)
async def test_only_virtual_machine_isolation_is_listed_as_tier2(
    mac_compute_client: AsyncClient,
    attested: str | None,
    listed: str,
    reason: str,
) -> None:
    """Old runners set vmLockdownCompliant without a VM; it proves nothing alone."""
    client = mac_compute_client
    created, _, _ = await _register(
        client, "hk_label", fp="fp-label", job_isolation=attested
    )
    assert created.status_code == 201
    node = created.json()
    assert node["job_isolation"] == listed
    assert node["security_tier"] == "tier1"
    assert node["tier2_eligible"] is False
    assert reason in node["blocking_reasons"]
    assert node["shadow_score"] == 0
    assert node["shadow_weight_bps"] == 0


def test_uptime_buckets_age_out_and_never_exceed_their_window() -> None:
    now = datetime(2026, 12, 27, 18, 30, 0, tzinfo=UTC)
    hours: dict[str, int] = {}
    for minute in range(0, 9 * 24 * 60):
        end = now + timedelta(minutes=minute)
        hours = mac_lane.record_uptime(hours, end=end, seconds=60)
    end = now + timedelta(days=9)
    day, week = mac_lane.uptime_windows(hours, now=end)
    # Up to one clock hour is still in progress.
    assert 86_400 - 3600 <= day <= 86_400
    assert 604_800 - 3600 <= week <= 604_800
    assert len(hours) <= 168

    assert mac_lane.uptime_windows(hours, now=end + timedelta(days=1))[0] == 0
    assert mac_lane.uptime_windows(hours, now=end + timedelta(days=7)) == (0, 0)
    # Crediting the same time twice cannot overfill an hour.
    twice = mac_lane.record_uptime({}, end=now, seconds=1800)
    for _ in range(5):
        twice = mac_lane.record_uptime(twice, end=now, seconds=1800)
    assert max(twice.values()) <= 3600


@pytest.mark.asyncio
@pytest.mark.parametrize("idle", ["paused", "draining"])
async def test_uptime_cannot_be_farmed_by_toggling_or_sparse_heartbeats(
    session_maker: async_sessionmaker[AsyncSession], idle: str
) -> None:
    from ditto.api_models.mac_compute import (
        MacComputeChallengeRequest,
        MacComputeHeartbeatRequest,
        MacComputeRegisterRequest,
    )

    t0 = datetime(2026, 12, 21, 18, 0, 0, tzinfo=UTC)
    async with session_maker() as session:

        async def register(at: datetime) -> str:
            challenge = await mac_lane.mint_challenge(
                session, MacComputeChallengeRequest(miner_hotkey="hk_farm"), now=at
            )
            report, _, node_id = _make_signed_v126_report(
                private_key=key,
                challenge=challenge.challenge,
                timestamp=at,
                hardware_fingerprint="fp-farm",
            )
            await mac_lane.register_node(
                session,
                MacComputeRegisterRequest.model_validate(
                    {
                        "miner_hotkey": "hk_farm",
                        "challenge": challenge.challenge,
                        "attestation_report": report,
                    }
                ),
                now=at,
            )
            return node_id

        async def beat(at: datetime, **fields: Any) -> Any:
            return await mac_lane.heartbeat_node(
                session,
                MacComputeHeartbeatRequest.model_validate(
                    _heartbeat(key, node_id, "hk_farm", now=at, **fields)
                ),
                now=at,
            )

        key = ec.generate_private_key(ec.SECP256R1())
        node_id = await register(t0)

        # Idle for five minutes, active for a millisecond, repeated.
        at = t0
        for _ in range(12):
            await beat(at + timedelta(milliseconds=1), **{idle: True})
            at += timedelta(minutes=5)
            # Re-registering while idle must not count as being active either.
            await register(at - timedelta(milliseconds=5))
            row = await beat(at)
        assert row.uptime_seconds_24h == 0
        assert row.consecutive_uptime_seconds == 0

        # One heartbeat every ten minutes earns two minutes, not ten.
        for _ in range(6):
            at += timedelta(minutes=10)
            row = await beat(at)
        assert row.uptime_seconds_24h == 6 * 120

        # Coming back through registration does not hide a week offline.
        at += timedelta(days=8)
        await register(at)
        silent = await mac_lane.score_fleet(
            session, settings=MacComputeSettingsValues(), now=at
        )
        assert silent.breakdowns[node_id].policy_eligible is False
        row = await beat(at + timedelta(seconds=1))
        assert row.uptime_seconds_7d == 0
        assert row.consecutive_uptime_seconds == 0


@pytest.mark.asyncio
async def test_heartbeat_attestation_cannot_be_stripped_or_swapped(
    mac_compute_client: AsyncClient,
) -> None:
    client = mac_compute_client
    url = "/api/v1/mac-compute/heartbeat"
    _, key, node_id = await _register(client, "hk_strip", fp="fp-strip")

    async def attested() -> dict[str, Any]:
        challenge = (
            await client.post(
                "/api/v1/mac-compute/challenge", json={"miner_hotkey": "hk_strip"}
            )
        ).json()["challenge"]
        report, _, _ = _make_signed_v126_report(
            private_key=key,
            challenge=challenge,
            hardware_fingerprint="fp-strip",
            job_isolation="os-sandbox",
        )
        return _heartbeat(
            key, node_id, "hk_strip", challenge=challenge, attestation_report=report
        )

    first, second = await attested(), await attested()
    no_report = {k: v for k, v in first.items() if k != "attestation_report"}
    assert (await client.post(url, json=no_report)).status_code == 422
    del no_report["challenge"]
    assert (await client.post(url, json=no_report)).status_code == 403
    swapped = {**first, "attestation_report": second["attestation_report"]}
    assert (await client.post(url, json=swapped)).status_code == 403

    accepted = await client.post(url, json=first)
    assert accepted.status_code == 200
    assert accepted.json()["tier2_eligible"] is False
    assert accepted.json()["job_isolation"] == "os-sandbox"


@pytest.mark.asyncio
async def test_nodes_without_vm_isolation_are_not_counted_as_vm_capacity(
    mac_compute_client: AsyncClient,
) -> None:
    client = mac_compute_client
    await _register(client, "hk_vm", fp="fp-vm")
    for isolation in ("os-sandbox", "none", None):
        await _register(
            client, f"hk_{isolation}", fp=f"fp-{isolation}", job_isolation=isolation
        )
    status = (await client.get("/api/v1/mac-compute/status")).json()
    board = (await client.get("/api/v1/mac-compute/leaderboard")).json()
    assert status["active_nodes"] == 4
    assert status["active_tier2_nodes"] == 1
    assert status["total_vm_slots"] == board["total_vm_slots"] == 2
    by_hotkey = {h["owner_hotkey"]: h for h in board["hotkeys"]}
    assert by_hotkey["hk_os-sandbox"]["total_vm_slots"] == 0


@pytest.mark.asyncio
async def test_revoked_node_cannot_re_register(
    mac_compute_client: AsyncClient, session_maker: async_sessionmaker[AsyncSession]
) -> None:
    _, key, node_id = await _register(mac_compute_client, "hk_gone", fp="fp-gone")
    await _set_node(session_maker, node_id, status="revoked")
    again, _, _ = await _register(mac_compute_client, "hk_gone", fp="fp-gone", key=key)
    assert again.status_code == 403


@pytest.mark.asyncio
async def test_concurrent_heartbeats_from_different_nodes_do_not_deadlock(
    mac_compute_client: AsyncClient,
) -> None:
    client = mac_compute_client
    nodes = [await _register(client, f"hk_{i}", fp=f"fp-many-{i}") for i in range(6)]
    for _ in range(3):
        results = await asyncio.gather(
            *[
                client.post(
                    "/api/v1/mac-compute/heartbeat",
                    json=_heartbeat(key, node_id, f"hk_{i}"),
                )
                for i, (_, key, node_id) in enumerate(nodes)
            ]
        )
        assert [r.status_code for r in results] == [200] * len(nodes)


REPORTER_TOKEN = "test-mac-compute-reporter-token-32-characters"


def _report(node_id: str, **overrides: Any) -> dict[str, Any]:
    return {
        "event_id": str(uuid4()),
        "node_id": node_id,
        "lease_id": str(uuid4()),
        "outcome": "lease_completed",
        "duration_seconds": 12.5,
        "occurred_at": datetime.now(UTC).isoformat(),
        "jobs_completed": 3,
        "jobs_failed": 0,
        "self_requested": False,
        **overrides,
    }


@pytest.mark.asyncio
async def test_job_reports_need_their_own_token_and_grant_nothing_else(
    app: FastAPI, mac_compute_client: AsyncClient
) -> None:
    client = mac_compute_client
    url = "/api/v1/mac-compute/lease-outcomes"
    _, _, node_id = await _register(client, "hk_report", fp="fp-report")
    reporter = {"Authorization": f"Bearer {REPORTER_TOKEN}"}
    body = _report(node_id)

    assert (await client.post(url, json=body, headers=reporter)).status_code == 503
    app.state.config = replace(
        app.state.config, mac_compute_reporter_token=REPORTER_TOKEN
    )
    for headers in (
        {},
        ADMIN_HEADERS,
        {"Authorization": "Bearer "},
        {"Authorization": REPORTER_TOKEN},
        {"Authorization": f"Basic {REPORTER_TOKEN}"},
        {"Authorization": f"Bearer {REPORTER_TOKEN} "},
    ):
        assert (await client.post(url, json=body, headers=headers)).status_code == 401
    for bad in (
        {"outcome": "lease_graceful_drain"},
        {"node_id": "not-a-node"},
    ):
        refused = await client.post(url, json={**body, **bad}, headers=reporter)
        assert refused.status_code == 422, bad

    # Unknown fields are ignored, and cannot replace what the server sets.
    extra = {**body, "actor": "someone", "details": {"self_requested": True}}
    first = await client.post(url, json=extra, headers=reporter)
    assert first.status_code == 201
    assert first.json()["recorded_by"] == "compute_router"
    assert first.json()["details"] == {
        "jobs_completed": 3,
        "jobs_failed": 0,
        "self_requested": False,
    }
    again = await client.post(url, json=body, headers=reporter)
    assert again.json()["idempotent_replay"] is True
    node = (await client.get(f"/api/v1/mac-compute/nodes/{node_id}")).json()
    assert node["lease_completed_count"] == 1

    unknown = _report("node-" + "0" * 32)
    assert (await client.post(url, json=unknown, headers=reporter)).status_code == 404
    admin = await client.get("/api/v1/admin/mac-compute/settings", headers=reporter)
    assert admin.status_code in (401, 403)


@pytest.mark.asyncio
async def test_work_for_yourself_is_recorded_but_never_scored(
    app: FastAPI, mac_compute_client: AsyncClient
) -> None:
    client = mac_compute_client
    app.state.config = replace(
        app.state.config, mac_compute_reporter_token=REPORTER_TOKEN
    )
    headers = {"Authorization": f"Bearer {REPORTER_TOKEN}"}
    _, _, node_id = await _register(client, "hk_self", fp="fp-self")
    node_url = f"/api/v1/mac-compute/nodes/{node_id}"
    before = (await client.get(node_url)).json()
    for outcome in ("lease_completed", "lease_failed_start", "lease_node_lost"):
        sent = await client.post(
            "/api/v1/mac-compute/lease-outcomes",
            json=_report(node_id, outcome=outcome, self_requested=True),
            headers=headers,
        )
        assert sent.status_code == 201
        assert sent.json()["details"]["self_requested"] is True
    after = (await client.get(node_url)).json()
    for field in (
        "lease_completed_count",
        "lease_failed_start_count",
        "lease_node_lost_count",
    ):
        assert after[field] == 0
    assert (
        after["score_breakdown"]["reliability_factor"]
        == before["score_breakdown"]["reliability_factor"]
    )
    listed = await client.get(
        "/api/v1/admin/mac-compute/lease-outcomes",
        headers=ADMIN_HEADERS,
        params={"node_id": node_id},
    )
    assert listed.json()["count"] == 3


@pytest.mark.parametrize("isolation", ["none", "unattested"])
def test_tier1_policy_never_admits_a_node_that_cannot_say_where_jobs_run(
    isolation: str,
) -> None:
    now = datetime(2026, 12, 21, 18, 0, 0, tzinfo=UTC)
    settings = MacComputeSettingsValues(min_tier="tier1")
    assert mac_lane.node_meets_policy(_make_node(), settings, now=now)
    assert not mac_lane.node_meets_policy(
        _make_node(job_isolation=isolation), settings, now=now
    )


def test_empty_runner_allowlist_is_refused_and_never_fails_open() -> None:
    empty = MacComputeSettingsValues(allowed_binary_sha256s=[])
    with pytest.raises(ValueError, match="at least one runner"):
        MacComputeSettingsUpdate(
            expected_version=1,
            settings=empty,
            reason="remove every runner",
            confirmation=mac_compute_settings_confirmation("shadow"),
        )
    challenge = "d" * 64
    raw, _, _ = _make_signed_v126_report(challenge=challenge)
    verdict = mac_lane.verify_mac_runner_attestation(
        MacComputeAttestationReportWire.model_validate(raw),
        expected_challenge=challenge,
        settings=empty,
    )
    assert verdict.is_valid is False


def test_restarts_expire_after_seven_days_and_time_never_counts_twice() -> None:
    now = datetime(2026, 12, 27, 18, 0, 30, tzinfo=UTC)
    hour = int(now.timestamp()) // 3600
    assert mac_lane.restarts_7d({str(hour): 2, str(hour - 168): 9}, now=now) == 2
    # A minute that crosses the hour is split between the two hours.
    split = mac_lane.record_uptime({}, end=now, seconds=60)
    assert split == {str(hour): 30, str(hour - 1): 30}


@pytest.mark.asyncio
async def test_re_registration_keeps_measured_speed_and_bad_hotkeys_are_refused(
    mac_compute_client: AsyncClient, session_maker: async_sessionmaker[AsyncSession]
) -> None:
    client = mac_compute_client
    _, key, node_id = await _register(client, "hk_speed", fp="fp-speed")
    await _set_node(session_maker, node_id, metal_gflops=5000.0)
    await _set_node(session_maker, node_id, verified_probe_passes=1)
    again, _, _ = await _register(client, "hk_speed", fp="fp-speed", key=key)
    assert again.json()["metal_gflops"] == 5000.0
    for hotkey in ("a b", "a\nb", "ü"):
        refused = await client.post(
            "/api/v1/mac-compute/challenge", json={"miner_hotkey": hotkey}
        )
        assert refused.status_code == 422


@pytest.mark.asyncio
@pytest.mark.parametrize("value", ["", "unknown", "true", 2, {}, [], None])
async def test_odd_outcome_details_cannot_break_scoring(
    mac_compute_client: AsyncClient, value: Any
) -> None:
    client = mac_compute_client
    _, _, node_id = await _register(client, "hk_odd", fp="fp-odd")
    recorded = await client.post(
        "/api/v1/admin/mac-compute/lease-outcome",
        headers=ADMIN_HEADERS,
        json={
            "event_id": "odd",
            "node_id": node_id,
            "lease_id": "odd",
            "outcome": "lease_node_lost",
            "details": {"self_requested": value},
        },
    )
    assert recorded.status_code == 201
    node = await client.get(f"/api/v1/mac-compute/nodes/{node_id}")
    assert node.status_code == 200
    # Only a real true skips scoring, in the counter and in the score alike.
    assert node.json()["lease_node_lost_count"] == 1
    assert node.json()["score_breakdown"]["decayed_node_lost_faults"] > 0.9


@pytest.mark.asyncio
async def test_revoked_or_mismatched_heartbeats_never_take_the_fleet_lock(
    mac_compute_client: AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = mac_compute_client
    _, key, node_id = await _register(client, "hk_lock", fp="fp-lock")

    async def no_lock(_: AsyncSession) -> None:
        raise AssertionError("refused heartbeat took the fleet lock")

    monkeypatch.setattr(mac_lane, "lock_fleet", no_lock)
    url = "/api/v1/mac-compute/heartbeat"
    other = _heartbeat(key, node_id, "hk_someone_else")
    assert (await client.post(url, json=other)).status_code == 403
    await _set_node(session_maker, node_id, status="revoked")
    revoked = _heartbeat(key, node_id, "hk_lock")
    assert (await client.post(url, json=revoked)).status_code == 403
