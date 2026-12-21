"""Core domain logic for SN118 Shadow-Mode Mac Compute Sub-IM.

Implements:
1. Pure-Python ``cryptography`` ECDSA-P256-SHA256 verification of ``mac-runner``
   ``v1.26.0`` ``AttestationReport`` payloads (supporting both Apple
   ``JSONEncoder``'s escaped ``\\/`` canonicalization and unescaped ``/``).
2. Fail-closed independent host security posture verification (SIP, SSV,
   Full Boot Security, Hardened Runtime, no ``get-task-allow``, no debugger,
   Secure Enclave key backing, VM lockdown compliance, Team ID & binary SHA-256
   pinning, and optional strict MDM).
3. Single-use replay-protected 32-byte hex challenges.
4. Deterministic Shadow Weight Engine computing per-node and per-hotkey shadow
   scores and simulated basis-point weights with **zero live on-chain impact**
   while ``mode in ("off", "shadow")``.
"""

from __future__ import annotations

import base64
import hashlib
import json
import math
import secrets
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Final
from uuid import uuid4

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ditto.api_models.mac_compute import (
    BASIS_POINT_SCALE,
    MacComputeAttestationReportWire,
    MacComputeChallengeRequest,
    MacComputeChallengeResponse,
    MacComputeHeartbeatRequest,
    MacComputeHotkeyWeightRow,
    MacComputeLeaderboardResponse,
    MacComputeNodePage,
    MacComputeNodeRow,
    MacComputeProbeReceiptRequest,
    MacComputeProbeReceiptRow,
    MacComputeRegisterRequest,
    MacComputeSettingsUpdate,
    MacComputeSettingsValues,
    MacComputeSettingsView,
    MacComputeStatusResponse,
    MacComputeTier,
    mac_compute_settings_confirmation,
)
from ditto.db.models import (
    MacComputeChallenge,
    MacComputeImSettings,
    MacComputeNode,
    MacComputeProbeReceipt,
)

SETTINGS_ID: Final = 1
DEFAULT_SETTINGS: Final = MacComputeSettingsValues()
DEFAULT_CHALLENGE_TTL_SECONDS: Final = 300
DEFAULT_MAX_REPORT_AGE_SECONDS: Final = 300
DEFAULT_ALLOWED_FUTURE_SKEW_SECONDS: Final = 60
EXPECTED_SIGNATURE_ALGORITHM: Final = "ECDSA-P256-SHA256"

_TIER_RANK: Final[dict[str, int]] = {
    "tier1": 1,
    "tier2": 2,
    "tier2-mdm": 3,
}


# ---------------------------------------------------------------------------
# Cryptographic Attestation Verifier (mac-runner v1.26.0)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class AttestationVerificationResult:
    """Fail-closed verdict from verifying a ``mac-runner`` ``AttestationReport``."""

    is_valid: bool
    crypto_valid: bool
    node_id: str
    node_fingerprint: str
    public_key_pem: str
    public_key_base64: str
    key_backing: str
    security_tier: MacComputeTier
    tier2_eligible: bool
    tier2_strict_mdm_eligible: bool
    runner_binary_sha256: str | None
    team_identifier: str | None
    blocking_reasons: tuple[str, ...]
    failure_reasons: tuple[str, ...]


def canonical_payload_candidates(payload: Mapping[str, Any]) -> tuple[bytes, bytes]:
    """Return canonical sorted-key JSON byte encodings for Swift and standard JSON.

    Apple Foundation's ``JSONEncoder(outputFormatting: [.sortedKeys])`` escapes
    forward slashes (``/`` -> ``\\/``) unless ``.withoutEscapingSlashes`` is set.
    We verify the ECDSA signature against the exact raw payload dict in both the
    escaped-slash and unescaped-slash canonical forms.
    """
    unescaped = json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )
    escaped = unescaped.replace("/", "\\/")
    return escaped.encode("utf-8"), unescaped.encode("utf-8")


def _parse_iso8601(raw: Any) -> datetime | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    text = raw.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    return dt.astimezone(UTC) if dt.tzinfo else dt.replace(tzinfo=UTC)


def _load_p256_public_key(
    *,
    public_key_base64: str | None,
    public_key_pem: str | None,
) -> tuple[ec.EllipticCurvePublicKey | None, bytes | None, str | None, list[str]]:
    """Decode and cross-check P-256 public key from x963 base64 and/or PEM."""
    errors: list[str] = []
    key_from_b64: ec.EllipticCurvePublicKey | None = None
    key_from_pem: ec.EllipticCurvePublicKey | None = None

    if public_key_base64:
        try:
            raw_x963 = base64.b64decode(public_key_base64, validate=True)
            key_from_b64 = ec.EllipticCurvePublicKey.from_encoded_point(
                ec.SECP256R1(), raw_x963
            )
        except Exception:
            errors.append("invalid-public-key-base64")

    if public_key_pem:
        try:
            loaded = serialization.load_pem_public_key(public_key_pem.encode("utf-8"))
            if not isinstance(loaded, ec.EllipticCurvePublicKey) or not isinstance(
                loaded.curve, ec.SECP256R1
            ):
                errors.append("public-key-pem-not-p256")
            else:
                key_from_pem = loaded
        except Exception:
            errors.append("invalid-public-key-pem")

    if key_from_b64 is None and key_from_pem is None:
        if not errors:
            errors.append("missing-public-key")
        return None, None, None, errors

    if key_from_b64 is not None and key_from_pem is not None:
        x963_a = key_from_b64.public_bytes(
            serialization.Encoding.X962,
            serialization.PublicFormat.UncompressedPoint,
        )
        x963_b = key_from_pem.public_bytes(
            serialization.Encoding.X962,
            serialization.PublicFormat.UncompressedPoint,
        )
        if x963_a != x963_b:
            errors.append("public-key-pem-base64-mismatch")
            return None, None, None, errors

    pub = key_from_b64 or key_from_pem
    assert pub is not None
    canonical_x963 = pub.public_bytes(
        serialization.Encoding.X962,
        serialization.PublicFormat.UncompressedPoint,
    )
    canonical_pem = pub.public_bytes(
        serialization.Encoding.PEM,
        serialization.PublicFormat.SubjectPublicKeyInfo,
    ).decode("utf-8")
    return pub, canonical_x963, canonical_pem, errors


def _derive_node_id(x963_bytes: bytes) -> str:
    """Match Swift ``SHA256.hash(data: pubData).prefix(16)`` -> ``node-<32 hex>``."""
    digest_hex = hashlib.sha256(x963_bytes).hexdigest()[:32]
    return f"node-{digest_hex}"


def _dedupe(items: Sequence[str]) -> tuple[str, ...]:
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        if item not in seen:
            seen.add(item)
            out.append(item)
    return tuple(out)


def verify_mac_runner_attestation(
    report: MacComputeAttestationReportWire,
    *,
    expected_challenge: str,
    settings: MacComputeSettingsValues,
    now: datetime | None = None,
    max_report_age_seconds: int = DEFAULT_MAX_REPORT_AGE_SECONDS,
    allowed_future_skew_seconds: int = DEFAULT_ALLOWED_FUTURE_SKEW_SECONDS,
) -> AttestationVerificationResult:
    """Independently verify a ``mac-runner`` ``v1.26.0`` ``AttestationReport``.

    Never trusts self-reported booleans (``tier2Eligible``, ``highestEligibleTier``);
    independently validates the P-256 ECDSA signature, challenge binding, timestamp
    freshness, Secure Enclave backing, and every host security posture gate.
    """
    ts = now or datetime.now(UTC)
    payload = report.payload if isinstance(report.payload, dict) else {}

    crypto_failures: list[str] = []
    tier2_blocks: list[str] = []
    mdm_blocks: list[str] = []

    node_id_raw = str(payload.get("nodeId") or "").strip()
    hw_fingerprint = str(payload.get("hardwareFingerprint") or "").strip()
    key_backing_raw = str(payload.get("keyBacking") or "software-fallback").strip()
    key_backing = (
        key_backing_raw
        if key_backing_raw in ("secure-enclave", "software-fallback")
        else "software-fallback"
    )
    dev_override = bool(payload.get("devOverride", False))

    # 1. Signature algorithm & public key parsing
    if report.signatureAlgorithm != EXPECTED_SIGNATURE_ALGORITHM:
        crypto_failures.append(
            f"unsupported-signature-algorithm:{report.signatureAlgorithm}"
        )

    pub_key, x963_bytes, canonical_pem, key_errors = _load_p256_public_key(
        public_key_base64=report.publicKeyBase64,
        public_key_pem=report.publicKeyPEM,
    )
    crypto_failures.extend(key_errors)

    # 2. Challenge nonce binding
    challenge_nonce = payload.get("challengeNonce")
    if challenge_nonce != expected_challenge:
        crypto_failures.append("challenge-nonce-mismatch")

    # 3. ECDSA-P256-SHA256 DER signature verification over canonical sorted-key JSON
    if pub_key is not None and x963_bytes is not None:
        expected_node_id = _derive_node_id(x963_bytes)
        if not node_id_raw or node_id_raw != expected_node_id:
            crypto_failures.append("node-id-public-key-mismatch")

        try:
            sig_der = base64.b64decode(report.signatureBase64, validate=True)
        except Exception:
            sig_der = b""
            crypto_failures.append("invalid-signature-base64")

        if sig_der:
            verified_sig = False
            for candidate_bytes in canonical_payload_candidates(payload):
                try:
                    pub_key.verify(sig_der, candidate_bytes, ec.ECDSA(hashes.SHA256()))
                    verified_sig = True
                    break
                except InvalidSignature:
                    continue
                except Exception:
                    continue
            if not verified_sig:
                crypto_failures.append("invalid-attestation-signature")

    # 4. Timestamp freshness (anti-replay)
    report_ts = _parse_iso8601(payload.get("timestamp"))
    if report_ts is None:
        crypto_failures.append("missing-or-invalid-timestamp")
    else:
        age = (ts - report_ts).total_seconds()
        if age > max_report_age_seconds:
            crypto_failures.append("attestation-expired")
        elif age < -allowed_future_skew_seconds:
            crypto_failures.append("attestation-timestamp-in-future")

    # 5. Unconditional devOverride rejection
    if dev_override:
        crypto_failures.append("dev-override-rejected")
        tier2_blocks.append("dev-override-rejected")

    # 6. Secure Enclave key backing
    if key_backing != "secure-enclave":
        tier2_blocks.append("key-not-secure-enclave-backed")

    # 7. Independent evaluation of host security posture
    # Support both v1.26.0 Swift key ("hostSecurityPosture") and "securityPosture".
    posture = payload.get("hostSecurityPosture")
    if not isinstance(posture, dict):
        posture = payload.get("securityPosture")

    top_binary_sha = payload.get("runnerBinarySHA256")
    top_binary_sha_norm = (
        top_binary_sha.strip().lower()
        if isinstance(top_binary_sha, str) and top_binary_sha.strip()
        else None
    )
    effective_binary_sha: str | None = top_binary_sha_norm
    team_identifier: str | None = None

    if not isinstance(posture, dict):
        tier2_blocks.append("missing-host-security-posture")
        mdm_blocks.append("missing-host-security-posture")
    else:
        # 7a. SIP: isEnabled && rawConfig == 0 && relaxedFlags == []
        sip = posture.get("sip")
        if not isinstance(sip, dict):
            tier2_blocks.append("sip-missing")
        else:
            sip_enabled = sip.get("isEnabled") is True
            sip_raw = sip.get("rawConfig")
            relaxed_raw = sip.get("relaxedFlags")
            relaxed_flags = (
                [str(f) for f in relaxed_raw] if isinstance(relaxed_raw, list) else []
            )
            if not sip_enabled or sip_raw != 0 or len(relaxed_flags) > 0:
                if relaxed_flags:
                    tier2_blocks.append(f"sip-relaxed-flags:{','.join(relaxed_flags)}")
                else:
                    tier2_blocks.append("sip-disabled-or-unverified")

        # 7b. SSV
        ssv = posture.get("ssv")
        if not isinstance(ssv, dict):
            tier2_blocks.append("ssv-missing")
        else:
            if ssv.get("authenticatedRootEnabled") is not True:
                tier2_blocks.append("ssv-authenticated-root-disabled")
            if ssv.get("rootMountedFromSealedSnapshot") is not True:
                tier2_blocks.append("ssv-root-not-sealed-snapshot")

        # 7c. Boot Security Policy must be verified "full-security"
        boot_sec = posture.get("bootSecurity")
        if boot_sec != "full-security":
            tier2_blocks.append(
                f"boot-security-not-verified-full:{boot_sec or 'missing'}"
            )

        # 7d. Code Signature + Hardened Runtime + !get-task-allow + Team ID + SHA-256
        code_sig = posture.get("codeSignature")
        if not isinstance(code_sig, dict):
            tier2_blocks.append("code-signature-missing")
        else:
            if code_sig.get("isValid") is not True:
                tier2_blocks.append("code-signature-invalid")
            if code_sig.get("isHardenedRuntime") is not True:
                tier2_blocks.append("hardened-runtime-not-enabled")
            if code_sig.get("hasGetTaskAllow") is not False:
                tier2_blocks.append("get-task-allow-entitlement-present")
            if code_sig.get("isAdHocSigned") is True:
                tier2_blocks.append("ad-hoc-code-signature-rejected")

            raw_team = code_sig.get("teamIdentifier")
            team_identifier = (
                raw_team.strip()
                if isinstance(raw_team, str) and raw_team.strip()
                else None
            )
            if (
                settings.expected_team_id
                and team_identifier != settings.expected_team_id
            ):
                tier2_blocks.append(
                    f"team-id-mismatch:expected={settings.expected_team_id},"
                    f"actual={team_identifier or 'none'}"
                )

            posture_sha = code_sig.get("binarySHA256")
            posture_sha_norm = (
                posture_sha.strip().lower()
                if isinstance(posture_sha, str) and posture_sha.strip()
                else None
            )
            if (
                top_binary_sha_norm is not None
                and posture_sha_norm is not None
                and top_binary_sha_norm != posture_sha_norm
            ):
                tier2_blocks.append("binary-sha256-inconsistent")

            effective_binary_sha = top_binary_sha_norm or posture_sha_norm
            if settings.allowed_binary_sha256s:
                if effective_binary_sha is None:
                    tier2_blocks.append("binary-sha256-missing")
                elif effective_binary_sha not in settings.allowed_binary_sha256s:
                    tier2_blocks.append("binary-sha256-not-allowlisted")

        # 7e. Anti-tamper, Secure Enclave posture flag, VM lockdown
        if posture.get("debuggerAttached") is not False:
            tier2_blocks.append("debugger-attached-p-traced")
        if posture.get("secureEnclaveKeyBacked") is not True:
            tier2_blocks.append("posture-secure-enclave-flag-false")
        if posture.get("vmLockdownCompliant") is not True:
            tier2_blocks.append("vm-tier2-lockdown-not-enforced")

        # 7f. Optional Strict MDM posture
        mdm = posture.get("mdm")
        if not isinstance(mdm, dict):
            mdm_blocks.append("mdm-posture-missing")
        else:
            if mdm.get("isEnrolled") is not True:
                mdm_blocks.append("mdm-not-enrolled")
            if mdm.get("isADESupervised") is not True:
                mdm_blocks.append("mdm-not-ade-supervised")
            if mdm.get("attestationCertificateChainValid") is not True:
                mdm_blocks.append("managed-device-attestation-cert-invalid")

    crypto_valid = len(crypto_failures) == 0
    tier2_eligible = crypto_valid and len(tier2_blocks) == 0
    tier2_strict_mdm_eligible = tier2_eligible and len(mdm_blocks) == 0

    if tier2_strict_mdm_eligible:
        achieved_tier: MacComputeTier = "tier2-mdm"
    elif tier2_eligible:
        achieved_tier = "tier2"
    else:
        achieved_tier = "tier1"

    required_tier: MacComputeTier = (
        "tier2-mdm" if settings.require_strict_mdm else settings.min_tier
    )
    active_failures: list[str] = list(crypto_failures)
    if _TIER_RANK[required_tier] >= _TIER_RANK["tier2"]:
        active_failures.extend(tier2_blocks)
    if _TIER_RANK[required_tier] >= _TIER_RANK["tier2-mdm"]:
        active_failures.extend(mdm_blocks)

    blocking = list(tier2_blocks)
    if settings.require_strict_mdm or settings.min_tier == "tier2-mdm":
        blocking.extend(mdm_blocks)

    derived_id = node_id_raw or (
        _derive_node_id(x963_bytes) if x963_bytes is not None else "unknown"
    )
    fingerprint = hw_fingerprint or derived_id
    pub_b64 = (
        base64.b64encode(x963_bytes).decode("ascii")
        if x963_bytes is not None
        else (report.publicKeyBase64 or "")
    )
    pub_pem = canonical_pem or (report.publicKeyPEM or "")

    return AttestationVerificationResult(
        is_valid=len(active_failures) == 0,
        crypto_valid=crypto_valid,
        node_id=derived_id,
        node_fingerprint=fingerprint,
        public_key_pem=pub_pem,
        public_key_base64=pub_b64,
        key_backing=key_backing,
        security_tier=achieved_tier,
        tier2_eligible=tier2_eligible,
        tier2_strict_mdm_eligible=tier2_strict_mdm_eligible,
        runner_binary_sha256=effective_binary_sha,
        team_identifier=team_identifier,
        blocking_reasons=_dedupe(blocking),
        failure_reasons=_dedupe(active_failures),
    )


# ---------------------------------------------------------------------------
# Shadow Weight Engine (strictly 0% live weight in off / shadow mode)
# ---------------------------------------------------------------------------


def node_meets_policy(
    node: MacComputeNode,
    settings: MacComputeSettingsValues,
) -> bool:
    """Whether a registered node satisfies the active tier & status gates."""
    if node.status != "active":
        return False
    if settings.require_strict_mdm or settings.min_tier == "tier2-mdm":
        return bool(node.tier2_strict_mdm_eligible)
    if settings.min_tier == "tier2":
        return bool(node.tier2_eligible)
    return True


def compute_node_shadow_score(
    node: MacComputeNode,
    *,
    settings: MacComputeSettingsValues,
    probe_total: int = 0,
    probe_passed: int = 0,
) -> float:
    """Deterministic Apple Silicon capacity × uptime × probe-reliability score."""
    if not node_meets_policy(node, settings):
        return 0.0

    # Normalized Apple Silicon capacity
    gflops_norm = max(0.1, float(node.metal_gflops) / 10_000.0)
    ram_gb = float(node.unified_memory_bytes) / float(1024**3)
    ram_norm = max(0.25, min(8.0, ram_gb / 32.0))
    slot_cap = max(1, int(node.max_vm_slots))
    slot_norm = min(4.0, float(slot_cap) / 2.0)
    slot_avail_ratio = max(0.0, min(1.0, float(node.available_vm_slots) / slot_cap))
    slot_avail_factor = 0.5 + 0.5 * slot_avail_ratio

    capacity_score = (
        0.50 * gflops_norm + 0.30 * ram_norm + 0.20 * slot_norm
    ) * slot_avail_factor

    # 24h verified uptime factor in [0.5, 1.0]
    uptime_ratio = max(0.0, min(1.0, float(node.uptime_seconds_24h) / 86_400.0))
    uptime_factor = 0.5 + 0.5 * uptime_ratio

    # Verified probe pass factor in [0.25, 1.0]
    if probe_total > 0:
        pass_rate = max(0.0, min(1.0, float(probe_passed) / float(probe_total)))
        probe_factor = 0.25 + 0.75 * pass_rate
    else:
        probe_bonus = min(0.25, 0.05 * max(0, int(node.verified_probe_passes)))
        probe_factor = 0.75 + probe_bonus

    score = capacity_score * uptime_factor * probe_factor
    if not math.isfinite(score) or score <= 0.0:
        return 0.0
    return round(score, 6)


def allocate_bps_largest_remainder(
    scores: Mapping[str, float],
    total_bps: int,
) -> dict[str, int]:
    """Deterministically allocate ``total_bps`` integers proportionally to scores."""
    out = dict.fromkeys(scores, 0)
    if total_bps <= 0:
        return out
    positive = [(k, float(v)) for k, v in scores.items() if v > 0.0]
    total_score = sum(v for _, v in positive)
    if total_score <= 0.0:
        return out

    exact = {k: (v / total_score) * total_bps for k, v in positive}
    floors = {k: math.floor(val) for k, val in exact.items()}
    remainder = total_bps - sum(floors.values())
    ranked = sorted(
        positive,
        key=lambda item: (-(exact[item[0]] - floors[item[0]]), item[0]),
    )
    for idx in range(remainder):
        floors[ranked[idx][0]] += 1
    for k, val in floors.items():
        out[k] = val
    return out


def live_emissions_active(mode: str) -> bool:
    """Strictly False while mode is 'off' or 'shadow' (0% live emissions)."""
    return mode in ("hybrid", "enforce")


async def recompute_fleet_shadow_weights(
    session: AsyncSession,
    *,
    settings: MacComputeSettingsValues,
) -> list[MacComputeNode]:
    """Recompute ``shadow_score`` and ``shadow_weight_bps`` across all nodes."""
    nodes = list(
        (
            await session.scalars(
                select(MacComputeNode).order_by(MacComputeNode.node_id.asc())
            )
        ).all()
    )
    if not nodes:
        return []

    probe_rows = (
        await session.execute(
            select(
                MacComputeProbeReceipt.node_id,
                func.count(MacComputeProbeReceipt.receipt_id),
                func.count(MacComputeProbeReceipt.receipt_id).filter(
                    MacComputeProbeReceipt.passed.is_(True)
                ),
            ).group_by(MacComputeProbeReceipt.node_id)
        )
    ).all()
    probe_stats: dict[str, tuple[int, int]] = {
        str(row[0]): (int(row[1]), int(row[2])) for row in probe_rows
    }

    scores: dict[str, float] = {}
    for node in nodes:
        total_p, passed_p = probe_stats.get(node.node_id, (0, 0))
        score = compute_node_shadow_score(
            node,
            settings=settings,
            probe_total=total_p,
            probe_passed=passed_p,
        )
        node.shadow_score = score
        scores[node.node_id] = score

    pool_bps = 0 if settings.mode == "off" else settings.shadow_emission_share_bps
    bps_by_node = allocate_bps_largest_remainder(scores, pool_bps)
    for node in nodes:
        node.shadow_weight_bps = bps_by_node.get(node.node_id, 0)

    await session.flush()
    return nodes


# ---------------------------------------------------------------------------
# Settings & Serialization Helpers
# ---------------------------------------------------------------------------


def _row_to_settings(row: MacComputeImSettings | None) -> MacComputeSettingsValues:
    if row is None:
        return DEFAULT_SETTINGS
    return MacComputeSettingsValues(
        mode=row.mode,  # type: ignore[arg-type]
        shadow_emission_share_bps=row.shadow_emission_share_bps,
        expected_team_id=row.expected_team_id,
        allowed_binary_sha256s=list(row.allowed_binary_sha256s or []),
        require_strict_mdm=bool(row.require_strict_mdm),
        min_tier=row.min_tier,  # type: ignore[arg-type]
    )


def settings_view(
    values: MacComputeSettingsValues, row: MacComputeImSettings | None
) -> MacComputeSettingsView:
    return MacComputeSettingsView(
        version=row.version if row is not None else 0,
        settings=values,
        live_emissions_active=live_emissions_active(values.mode),
        updated_by=row.updated_by if row is not None else None,
        updated_at=row.updated_at if row is not None else None,
        confirmation_hint=mac_compute_settings_confirmation(values.mode),
    )


async def load_settings(
    session: AsyncSession,
) -> tuple[MacComputeSettingsValues, MacComputeImSettings | None]:
    row = await session.get(MacComputeImSettings, SETTINGS_ID)
    return _row_to_settings(row), row


async def apply_settings(
    session: AsyncSession,
    payload: MacComputeSettingsUpdate,
    *,
    now: datetime | None = None,
) -> MacComputeSettingsView:
    """CAS-guarded update to ``mac_compute_im_settings`` with confirmation phrase."""
    expected_phrase = mac_compute_settings_confirmation(payload.settings.mode)
    if payload.confirmation != expected_phrase:
        raise HTTPException(
            status_code=400,
            detail=f"confirmation must match exact phrase: {expected_phrase!r}",
        )
    ts = now or datetime.now(UTC)
    row = await session.get(MacComputeImSettings, SETTINGS_ID, with_for_update=True)
    if row is None:
        row = MacComputeImSettings(id=SETTINGS_ID, version=0)
        session.add(row)
        await session.flush()

    if row.version != payload.expected_version:
        raise HTTPException(
            status_code=409,
            detail=(
                f"stale mac_compute_im_settings version: expected "
                f"{payload.expected_version}, current is {row.version}"
            ),
        )

    s = payload.settings
    row.mode = s.mode
    row.shadow_emission_share_bps = s.shadow_emission_share_bps
    row.expected_team_id = s.expected_team_id
    row.allowed_binary_sha256s = list(s.allowed_binary_sha256s)
    row.require_strict_mdm = s.require_strict_mdm
    row.min_tier = s.min_tier
    row.version = row.version + 1
    row.updated_by = payload.actor
    row.updated_at = ts

    await session.flush()
    await recompute_fleet_shadow_weights(session, settings=s)
    return settings_view(s, row)


def node_to_row(
    node: MacComputeNode, *, settings: MacComputeSettingsValues
) -> MacComputeNodeRow:
    live_active = live_emissions_active(settings.mode)
    return MacComputeNodeRow(
        node_id=node.node_id,
        node_fingerprint=node.node_fingerprint,
        owner_hotkey=node.owner_hotkey,
        source=node.source,  # type: ignore[arg-type]
        key_backing=node.key_backing,  # type: ignore[arg-type]
        chip_model=node.chip_model,
        hardware_model=node.hardware_model,
        unified_memory_bytes=int(node.unified_memory_bytes),
        total_physical_cores=int(node.total_physical_cores),
        metal_gflops=float(node.metal_gflops),
        max_vm_slots=int(node.max_vm_slots),
        available_vm_slots=int(node.available_vm_slots),
        security_tier=node.security_tier,  # type: ignore[arg-type]
        tier2_eligible=bool(node.tier2_eligible),
        tier2_strict_mdm_eligible=bool(node.tier2_strict_mdm_eligible),
        runner_binary_sha256=node.runner_binary_sha256,
        team_identifier=node.team_identifier,
        blocking_reasons=list(node.blocking_reasons or []),
        status=node.status,  # type: ignore[arg-type]
        last_attestation_at=node.last_attestation_at,
        last_heartbeat_at=node.last_heartbeat_at,
        uptime_seconds_24h=int(node.uptime_seconds_24h),
        verified_probe_passes=int(node.verified_probe_passes),
        shadow_score=float(node.shadow_score),
        shadow_weight_bps=int(node.shadow_weight_bps),
        # Strictly 0 while mode in ("off", "shadow")
        live_weight_bps=int(node.shadow_weight_bps) if live_active else 0,
    )


# ---------------------------------------------------------------------------
# Challenge, Registration, Heartbeat & Probe Operations
# ---------------------------------------------------------------------------


async def mint_challenge(
    session: AsyncSession,
    payload: MacComputeChallengeRequest,
    *,
    now: datetime | None = None,
    ttl_seconds: int = DEFAULT_CHALLENGE_TTL_SECONDS,
) -> MacComputeChallengeResponse:
    ts = now or datetime.now(UTC)
    expires_at = ts + timedelta(seconds=ttl_seconds)
    challenge_hex = secrets.token_hex(32)
    row = MacComputeChallenge(
        challenge=challenge_hex,
        miner_hotkey=payload.miner_hotkey.strip(),
        created_at=ts,
        expires_at=expires_at,
        consumed_at=None,
    )
    session.add(row)
    await session.flush()
    return MacComputeChallengeResponse(
        challenge=challenge_hex,
        miner_hotkey=row.miner_hotkey,
        expires_at=expires_at,
        ttl_seconds=ttl_seconds,
    )


async def _consume_challenge(
    session: AsyncSession,
    *,
    challenge: str,
    miner_hotkey: str,
    now: datetime,
) -> MacComputeChallenge:
    row = await session.get(MacComputeChallenge, challenge, with_for_update=True)
    if row is None:
        raise HTTPException(status_code=400, detail="unknown attestation challenge")
    if row.consumed_at is not None:
        raise HTTPException(
            status_code=409, detail="attestation challenge already consumed (replay)"
        )
    expires = (
        row.expires_at.astimezone(UTC)
        if row.expires_at.tzinfo
        else row.expires_at.replace(tzinfo=UTC)
    )
    if expires < now:
        raise HTTPException(status_code=400, detail="attestation challenge expired")
    if row.miner_hotkey != miner_hotkey:
        raise HTTPException(
            status_code=403,
            detail="attestation challenge does not belong to miner_hotkey",
        )
    row.consumed_at = now
    await session.flush()
    return row


async def register_node(
    session: AsyncSession,
    payload: MacComputeRegisterRequest,
    *,
    now: datetime | None = None,
) -> MacComputeNodeRow:
    """Consume single-use challenge, verify attestation report, and register node."""
    ts = now or datetime.now(UTC)
    settings, _ = await load_settings(session)

    await _consume_challenge(
        session,
        challenge=payload.challenge,
        miner_hotkey=payload.miner_hotkey,
        now=ts,
    )

    verdict = verify_mac_runner_attestation(
        payload.attestation_report,
        expected_challenge=payload.challenge,
        settings=settings,
        now=ts,
    )
    if not verdict.is_valid:
        raise HTTPException(
            status_code=403,
            detail=(
                f"attestation_verification_failed ({verdict.node_id}): "
                f"{', '.join(verdict.failure_reasons)}"
            ),
        )

    caps = payload.capabilities
    max_slots = max(0, int(caps.max_vm_slots))
    avail_slots = min(max_slots, max(0, int(caps.available_vm_slots)))

    existing = await session.get(MacComputeNode, verdict.node_id, with_for_update=True)
    if existing is None:
        # Also check uniqueness by hardware fingerprint
        by_fp = await session.scalar(
            select(MacComputeNode)
            .where(MacComputeNode.node_fingerprint == verdict.node_fingerprint)
            .with_for_update()
        )
        if by_fp is not None and by_fp.node_id != verdict.node_id:
            if by_fp.owner_hotkey != payload.miner_hotkey:
                raise HTTPException(
                    status_code=409,
                    detail="hardware fingerprint already registered to another hotkey",
                )
            existing = by_fp

    if existing is None:
        node = MacComputeNode(
            node_id=verdict.node_id,
            node_fingerprint=verdict.node_fingerprint,
            owner_hotkey=payload.miner_hotkey,
            source=payload.source,
            public_key_pem=verdict.public_key_pem,
            public_key_base64=verdict.public_key_base64,
            key_backing=verdict.key_backing,
            chip_model=caps.chip_model,
            hardware_model=caps.hardware_model,
            unified_memory_bytes=caps.unified_memory_bytes,
            total_physical_cores=caps.total_physical_cores,
            metal_gflops=caps.metal_gflops,
            max_vm_slots=max_slots,
            available_vm_slots=avail_slots,
            security_tier=verdict.security_tier,
            tier2_eligible=verdict.tier2_eligible,
            tier2_strict_mdm_eligible=verdict.tier2_strict_mdm_eligible,
            runner_binary_sha256=verdict.runner_binary_sha256,
            team_identifier=verdict.team_identifier,
            blocking_reasons=list(verdict.blocking_reasons),
            status="active",
            last_attestation_at=ts,
            last_heartbeat_at=ts,
            uptime_seconds_24h=0,
            verified_probe_passes=0,
            shadow_score=0.0,
            shadow_weight_bps=0,
            created_at=ts,
            updated_at=ts,
        )
        session.add(node)
    else:
        if existing.owner_hotkey != payload.miner_hotkey:
            raise HTTPException(
                status_code=403,
                detail="node_id is registered to a different owner_hotkey",
            )
        existing.source = payload.source
        existing.public_key_pem = verdict.public_key_pem
        existing.public_key_base64 = verdict.public_key_base64
        existing.key_backing = verdict.key_backing
        existing.chip_model = caps.chip_model
        existing.hardware_model = caps.hardware_model
        existing.unified_memory_bytes = caps.unified_memory_bytes
        existing.total_physical_cores = caps.total_physical_cores
        existing.metal_gflops = caps.metal_gflops
        existing.max_vm_slots = max_slots
        existing.available_vm_slots = avail_slots
        existing.security_tier = verdict.security_tier
        existing.tier2_eligible = verdict.tier2_eligible
        existing.tier2_strict_mdm_eligible = verdict.tier2_strict_mdm_eligible
        existing.runner_binary_sha256 = verdict.runner_binary_sha256
        existing.team_identifier = verdict.team_identifier
        existing.blocking_reasons = list(verdict.blocking_reasons)
        if existing.status != "revoked":
            existing.status = "active"
        existing.last_attestation_at = ts
        existing.last_heartbeat_at = ts
        existing.updated_at = ts
        node = existing

    await session.flush()
    await recompute_fleet_shadow_weights(session, settings=settings)
    return node_to_row(node, settings=settings)


async def heartbeat_node(
    session: AsyncSession,
    payload: MacComputeHeartbeatRequest,
    *,
    now: datetime | None = None,
) -> MacComputeNodeRow:
    """Update slot availability, pause state, uptime, and optional fresh attestation."""
    ts = now or datetime.now(UTC)
    settings, _ = await load_settings(session)
    node = await session.get(MacComputeNode, payload.node_id, with_for_update=True)
    if node is None:
        raise HTTPException(status_code=404, detail="Mac Compute node not found")
    if node.owner_hotkey != payload.miner_hotkey:
        raise HTTPException(
            status_code=403, detail="node does not belong to miner_hotkey"
        )
    if node.status == "revoked":
        raise HTTPException(status_code=403, detail="Mac Compute node is revoked")

    if payload.attestation_report is not None:
        if payload.challenge is None:
            raise HTTPException(
                status_code=400,
                detail="challenge is required when supplying attestation_report",
            )
        await _consume_challenge(
            session,
            challenge=payload.challenge,
            miner_hotkey=payload.miner_hotkey,
            now=ts,
        )
        verdict = verify_mac_runner_attestation(
            payload.attestation_report,
            expected_challenge=payload.challenge,
            settings=settings,
            now=ts,
        )
        if not verdict.crypto_valid or verdict.node_id != node.node_id:
            raise HTTPException(
                status_code=403,
                detail=(
                    f"heartbeat_attestation_failed ({verdict.node_id}): "
                    f"{', '.join(verdict.failure_reasons)}"
                ),
            )
        node.key_backing = verdict.key_backing
        node.security_tier = verdict.security_tier
        node.tier2_eligible = verdict.tier2_eligible
        node.tier2_strict_mdm_eligible = verdict.tier2_strict_mdm_eligible
        node.runner_binary_sha256 = verdict.runner_binary_sha256
        node.team_identifier = verdict.team_identifier
        node.blocking_reasons = list(verdict.blocking_reasons)
        node.last_attestation_at = ts

    if payload.max_vm_slots is not None:
        node.max_vm_slots = max(0, int(payload.max_vm_slots))
    node.available_vm_slots = min(
        node.max_vm_slots, max(0, int(payload.available_vm_slots))
    )
    if payload.metal_gflops is not None:
        node.metal_gflops = float(payload.metal_gflops)
    if payload.uptime_seconds_24h is not None:
        node.uptime_seconds_24h = int(payload.uptime_seconds_24h)
    elif node.last_heartbeat_at is not None:
        prev = (
            node.last_heartbeat_at.astimezone(UTC)
            if node.last_heartbeat_at.tzinfo
            else node.last_heartbeat_at.replace(tzinfo=UTC)
        )
        delta = max(0, int((ts - prev).total_seconds()))
        # Cap per-heartbeat accrual at 300s so stale nodes cannot jump to 24h in one hop
        node.uptime_seconds_24h = min(86_400, node.uptime_seconds_24h + min(delta, 300))

    node.status = "paused" if payload.paused else "active"
    node.last_heartbeat_at = ts
    node.updated_at = ts

    await session.flush()
    await recompute_fleet_shadow_weights(session, settings=settings)
    return node_to_row(node, settings=settings)


async def record_probe_receipt(
    session: AsyncSession,
    payload: MacComputeProbeReceiptRequest,
    *,
    now: datetime | None = None,
) -> MacComputeProbeReceiptRow:
    """Record a verified synthetic probe receipt and update shadow scoring."""
    ts = now or datetime.now(UTC)
    settings, _ = await load_settings(session)
    node = await session.get(MacComputeNode, payload.node_id, with_for_update=True)
    if node is None:
        raise HTTPException(status_code=404, detail="Mac Compute node not found")

    receipt = MacComputeProbeReceipt(
        receipt_id=uuid4(),
        node_id=node.node_id,
        probe_type=payload.probe_type,
        passed=payload.passed,
        challenge=payload.challenge,
        metal_gflops=payload.metal_gflops,
        latency_ms=payload.latency_ms,
        details_json=dict(payload.details),
        recorded_by=payload.actor,
        recorded_at=ts,
    )
    session.add(receipt)

    if payload.passed:
        node.verified_probe_passes = int(node.verified_probe_passes) + 1
        if payload.metal_gflops is not None and payload.metal_gflops > 0:
            node.metal_gflops = float(payload.metal_gflops)
    node.updated_at = ts

    await session.flush()
    await recompute_fleet_shadow_weights(session, settings=settings)
    return MacComputeProbeReceiptRow(
        receipt_id=receipt.receipt_id,
        node_id=receipt.node_id,
        probe_type=receipt.probe_type,  # type: ignore[arg-type]
        passed=receipt.passed,
        challenge=receipt.challenge,
        metal_gflops=receipt.metal_gflops,
        latency_ms=receipt.latency_ms,
        details=dict(receipt.details_json or {}),
        recorded_by=receipt.recorded_by,
        recorded_at=receipt.recorded_at,
    )


# ---------------------------------------------------------------------------
# Read Views: Public Leaderboard, Status & Admin Node Listing
# ---------------------------------------------------------------------------


def _aggregate_hotkeys(
    node_rows: Sequence[MacComputeNodeRow],
) -> list[MacComputeHotkeyWeightRow]:
    by_hk: dict[str, list[MacComputeNodeRow]] = {}
    for row in node_rows:
        by_hk.setdefault(row.owner_hotkey, []).append(row)

    out: list[MacComputeHotkeyWeightRow] = []
    for hk, items in by_hk.items():
        out.append(
            MacComputeHotkeyWeightRow(
                owner_hotkey=hk,
                node_count=len(items),
                tier2_node_count=sum(
                    1 for n in items if n.status == "active" and n.tier2_eligible
                ),
                total_vm_slots=sum(
                    n.max_vm_slots for n in items if n.status == "active"
                ),
                available_vm_slots=sum(
                    n.available_vm_slots for n in items if n.status == "active"
                ),
                total_metal_gflops=round(
                    sum(n.metal_gflops for n in items if n.status == "active"), 2
                ),
                shadow_score=round(sum(n.shadow_score for n in items), 6),
                shadow_weight_bps=min(
                    BASIS_POINT_SCALE, sum(n.shadow_weight_bps for n in items)
                ),
                live_weight_bps=min(
                    BASIS_POINT_SCALE, sum(n.live_weight_bps for n in items)
                ),
            )
        )
    out.sort(key=lambda r: (-r.shadow_weight_bps, -r.shadow_score, r.owner_hotkey))
    return out


async def build_leaderboard(
    session: AsyncSession,
    *,
    limit: int = 100,
    as_of: datetime | None = None,
) -> MacComputeLeaderboardResponse:
    ts = as_of or datetime.now(UTC)
    settings, _ = await load_settings(session)
    all_nodes = (
        await session.scalars(
            select(MacComputeNode).order_by(
                MacComputeNode.shadow_weight_bps.desc(),
                MacComputeNode.shadow_score.desc(),
                MacComputeNode.node_id.asc(),
            )
        )
    ).all()

    rows = [node_to_row(n, settings=settings) for n in all_nodes]
    hotkeys = _aggregate_hotkeys(rows)
    live_active = live_emissions_active(settings.mode)
    active_nodes = [n for n in rows if n.status == "active"]
    active_tier2 = [n for n in active_nodes if n.tier2_eligible]

    return MacComputeLeaderboardResponse(
        mode=settings.mode,
        live_emissions_active=live_active,
        shadow_emission_share_bps=(
            0 if settings.mode == "off" else settings.shadow_emission_share_bps
        ),
        live_emission_share_bps=(
            settings.shadow_emission_share_bps if live_active else 0
        ),
        require_strict_mdm=settings.require_strict_mdm,
        min_tier=settings.min_tier,
        as_of=ts,
        total_nodes=len(rows),
        active_tier2_nodes=len(active_tier2),
        total_vm_slots=sum(n.max_vm_slots for n in active_nodes),
        available_vm_slots=sum(n.available_vm_slots for n in active_nodes),
        total_metal_gflops=round(sum(n.metal_gflops for n in active_nodes), 2),
        nodes=rows[:limit],
        hotkeys=hotkeys[:limit],
    )


async def build_status(
    session: AsyncSession,
    *,
    as_of: datetime | None = None,
) -> MacComputeStatusResponse:
    ts = as_of or datetime.now(UTC)
    settings, settings_row = await load_settings(session)
    all_nodes = (await session.scalars(select(MacComputeNode))).all()
    rows = [node_to_row(n, settings=settings) for n in all_nodes]

    total_probes = int(
        await session.scalar(select(func.count()).select_from(MacComputeProbeReceipt))
        or 0
    )
    passed_probes = int(
        await session.scalar(
            select(func.count())
            .select_from(MacComputeProbeReceipt)
            .where(MacComputeProbeReceipt.passed.is_(True))
        )
        or 0
    )

    live_active = live_emissions_active(settings.mode)
    active_nodes = [n for n in rows if n.status == "active"]

    return MacComputeStatusResponse(
        mode=settings.mode,
        live_emissions_active=live_active,
        shadow_emission_share_bps=(
            0 if settings.mode == "off" else settings.shadow_emission_share_bps
        ),
        live_emission_share_bps=(
            settings.shadow_emission_share_bps if live_active else 0
        ),
        expected_team_id=settings.expected_team_id,
        allowed_binary_sha256s=list(settings.allowed_binary_sha256s),
        require_strict_mdm=settings.require_strict_mdm,
        min_tier=settings.min_tier,
        settings_version=settings_row.version if settings_row is not None else 0,
        as_of=ts,
        total_nodes=len(rows),
        active_nodes=len(active_nodes),
        active_tier2_nodes=sum(1 for n in active_nodes if n.tier2_eligible),
        active_strict_mdm_nodes=sum(
            1 for n in active_nodes if n.tier2_strict_mdm_eligible
        ),
        ditto_desktop_nodes=sum(1 for n in rows if n.source == "ditto_desktop_sidecar"),
        standalone_miner_nodes=sum(1 for n in rows if n.source == "standalone_miner"),
        total_vm_slots=sum(n.max_vm_slots for n in active_nodes),
        available_vm_slots=sum(n.available_vm_slots for n in active_nodes),
        total_metal_gflops=round(sum(n.metal_gflops for n in active_nodes), 2),
        total_probe_receipts=total_probes,
        passed_probe_receipts=passed_probes,
        total_shadow_weight_bps=sum(n.shadow_weight_bps for n in rows),
        total_live_weight_bps=sum(n.live_weight_bps for n in rows),
    )


async def list_nodes(
    session: AsyncSession,
    *,
    owner_hotkey: str | None = None,
    source: str | None = None,
    status: str | None = None,
    tier2_only: bool = False,
    limit: int = 50,
    offset: int = 0,
) -> MacComputeNodePage:
    settings, _ = await load_settings(session)
    stmt = select(MacComputeNode)
    count_stmt = select(func.count()).select_from(MacComputeNode)

    if owner_hotkey is not None:
        stmt = stmt.where(MacComputeNode.owner_hotkey == owner_hotkey)
        count_stmt = count_stmt.where(MacComputeNode.owner_hotkey == owner_hotkey)
    if source is not None:
        stmt = stmt.where(MacComputeNode.source == source)
        count_stmt = count_stmt.where(MacComputeNode.source == source)
    if status is not None:
        stmt = stmt.where(MacComputeNode.status == status)
        count_stmt = count_stmt.where(MacComputeNode.status == status)
    if tier2_only:
        stmt = stmt.where(MacComputeNode.tier2_eligible.is_(True))
        count_stmt = count_stmt.where(MacComputeNode.tier2_eligible.is_(True))

    rows = (
        await session.scalars(
            stmt.order_by(
                MacComputeNode.shadow_weight_bps.desc(),
                MacComputeNode.shadow_score.desc(),
                MacComputeNode.node_id.asc(),
            )
            .limit(limit)
            .offset(offset)
        )
    ).all()
    count = int(await session.scalar(count_stmt) or 0)
    return MacComputeNodePage(
        items=[node_to_row(n, settings=settings) for n in rows],
        count=count,
        limit=limit,
        offset=offset,
    )
