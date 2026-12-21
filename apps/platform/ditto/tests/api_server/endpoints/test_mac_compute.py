"""Tests for SN118 Shadow-Mode Mac Compute Sub-IM attestation, weights, and API."""

from __future__ import annotations

import base64
import hashlib
import json
from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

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
    MacComputeSettingsValues,
    mac_compute_settings_confirmation,
)
from ditto.api_server import mac_compute as mac_lane
from ditto.api_server.dependencies import get_session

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
        json={
            "node_id": node1_id,
            "miner_hotkey": "hk_peyton_macbook",
            "available_vm_slots": 1,
            "paused": False,
            "uptime_seconds_24h": 43200,
        },
    )
    assert hb1.status_code == 200
    assert hb1.json()["available_vm_slots"] == 1
    assert hb1.json()["uptime_seconds_24h"] == 43200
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
        json={
            "node_id": node1_id,
            "miner_hotkey": "hk_peyton_macbook",
            "available_vm_slots": 2,
            "paused": False,
            "challenge": ch_hb,
            "attestation_report": report1_mdm,
        },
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
