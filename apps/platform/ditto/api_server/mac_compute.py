"""Core domain logic for SN118 Shadow-Mode Mac Compute Sub-IM (v2).

Implements:
1. Pure-Python ``cryptography`` ECDSA-P256-SHA256 verification of ``mac-runner``
   ``AttestationReport`` payloads (supporting both
   Apple ``JSONEncoder``'s escaped ``\\/`` canonicalization and unescaped ``/``).
2. Fail-closed independent host security posture verification (SIP, SSV,
   Full Boot Security, Hardened Runtime, no ``get-task-allow``, no debugger,
   Secure Enclave key backing, VM lockdown compliance, Team ID & binary SHA-256
   pinning, and optional strict MDM).
3. Single-use replay-protected 32-byte hex challenges, and heartbeats signed by
   the registered node key with a strictly increasing sequence.
4. Deterministic Shadow Weight Engine (IM v2) combining:
   - Apple Silicon hardware & capacity scoring with anti-gaming caps
   - Multi-window uptime (24h + 7d), consecutive streak ramp, and unscheduled
     restart penalties
   - Verified active-probe network quality (EWMA/p95 RTT, jitter, upload and
     download throughput)
   - Lease execution reliability (completion bonus, steep time-decaying
     ``lease_node_lost`` slash, no slash for graceful ``drain``)
   - Synthetic probe pass rate and per-hotkey anti-Sybil normalization
   with **zero live on-chain impact** while ``mode in ("off", "shadow")``.
"""

from __future__ import annotations

import base64
import hashlib
import json
import math
import re
import secrets
from collections import defaultdict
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
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from ditto.api_models.mac_compute import (
    BASIS_POINT_SCALE,
    MacComputeAttestationReportWire,
    MacComputeChallengeRequest,
    MacComputeChallengeResponse,
    MacComputeHeartbeatRequest,
    MacComputeHotkeyWeightRow,
    MacComputeJobIsolation,
    MacComputeLeaderboardResponse,
    MacComputeLeaseOutcomePage,
    MacComputeLeaseOutcomeReport,
    MacComputeLeaseOutcomeRequest,
    MacComputeLeaseOutcomeRow,
    MacComputeNodePage,
    MacComputeNodeRow,
    MacComputeProbeReceiptRequest,
    MacComputeProbeReceiptRow,
    MacComputeRegisterRequest,
    MacComputeScoreBreakdown,
    MacComputeScoringParams,
    MacComputeSettingsRevisionRow,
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
    MacComputeImSettingsRevision,
    MacComputeLeaseOutcome,
    MacComputeNode,
    MacComputeProbeReceipt,
)

SETTINGS_ID: Final = 1
DEFAULT_SETTINGS: Final = MacComputeSettingsValues()
DEFAULT_CHALLENGE_TTL_SECONDS: Final = 300
DEFAULT_MAX_REPORT_AGE_SECONDS: Final = 300
DEFAULT_ALLOWED_FUTURE_SKEW_SECONDS: Final = 60
EXPECTED_SIGNATURE_ALGORITHM: Final = "ECDSA-P256-SHA256"
NETWORK_P95_SAMPLE_WINDOW: Final = 20
LEASE_OUTCOME_LOOKBACK_DAYS: Final = 30
# Heartbeats arrive every 30s. A node silent for this long is offline: it earns
# no shadow weight and its slots are not counted as capacity.
NODE_OFFLINE_AFTER_SECONDS: Final = 900
HEARTBEAT_SIGNATURE_DOMAIN: Final = "mac-runner:sn118-heartbeat:v1"
HEARTBEAT_MAX_AGE_MS: Final = 120_000
HEARTBEAT_MAX_FUTURE_MS: Final = 60_000
# Heartbeats arrive every 30s and back off to 60s. A longer gap counts as this much.
HEARTBEAT_MAX_CREDIT_SECONDS: Final = 120
_HEX64: Final = re.compile(r"[0-9a-f]{64}")
UPTIME_WINDOW_HOURS: Final = 168
_FLEET_LOCK_KEY: Final = "mac-compute-fleet"
_ISOLATION_BLOCK_PREFIX: Final = "job-isolation-"

_TIER_RANK: Final[dict[str, int]] = {
    "tier1": 1,
    "tier2": 2,
    "tier2-mdm": 3,
}


# ---------------------------------------------------------------------------
# Numeric & Time Sanitizers (anti-NaN / anti-Inf / strict monotonic bounds)
# ---------------------------------------------------------------------------


def _as_utc(dt: datetime) -> datetime:
    return dt.astimezone(UTC) if dt.tzinfo else dt.replace(tzinfo=UTC)


def _safe_nonneg_int(value: Any) -> int:
    if isinstance(value, bool) or value is None:
        return 0
    try:
        ival = int(value)
    except (TypeError, ValueError):
        return 0
    return max(0, ival)


def _safe_optional_nonneg_float(value: Any) -> float | None:
    """Return finite non-negative float, or None for None/NaN/Inf/negative."""
    if isinstance(value, bool) or value is None:
        return None
    try:
        fval = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(fval) or fval < 0.0:
        return None
    return fval


def _compute_ewma(prev: float | None, sample: float, alpha: float) -> float:
    safe_prev = _safe_optional_nonneg_float(prev)
    if safe_prev is None:
        return round(sample, 4)
    return round(alpha * sample + (1.0 - alpha) * safe_prev, 4)


def _compute_p95(samples: Sequence[float]) -> float | None:
    clean = sorted(
        s for s in (_safe_optional_nonneg_float(v) for v in samples) if s is not None
    )
    if not clean:
        return None
    idx = min(len(clean) - 1, max(0, math.ceil(0.95 * len(clean)) - 1))
    return round(clean[idx], 4)


def _estimate_jitter_from_latencies(samples: Sequence[float]) -> float | None:
    """Estimate mean absolute successive difference (RFC 3550 style jitter)."""
    clean = [
        s for s in (_safe_optional_nonneg_float(v) for v in samples) if s is not None
    ]
    if len(clean) < 2:
        return None
    diffs = [abs(clean[i] - clean[i - 1]) for i in range(1, len(clean))]
    return round(sum(diffs) / float(len(diffs)), 4)


# ---------------------------------------------------------------------------
# Cryptographic Attestation Verifier (mac-runner v1.26.x)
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
    job_isolation: MacComputeJobIsolation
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
    return _as_utc(dt)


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
    """Independently verify a ``mac-runner`` ``v1.26.x`` ``AttestationReport``.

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
    if len(hw_fingerprint) > 256:
        crypto_failures.append("hardware-fingerprint-too-long")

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
    job_isolation: MacComputeJobIsolation = "unattested"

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
            if effective_binary_sha is None:
                tier2_blocks.append("binary-sha256-missing")
            elif effective_binary_sha not in settings.allowed_binary_sha256s:
                tier2_blocks.append("binary-sha256-not-allowlisted")

        # 7e. Anti-tamper, Secure Enclave posture flag, VM lockdown
        if posture.get("debuggerAttached") is not False:
            tier2_blocks.append("debugger-attached-p-traced")
        if posture.get("secureEnclaveKeyBacked") is not True:
            tier2_blocks.append("posture-secure-enclave-flag-false")

        # 7e-2. Runners before v1.30 set vmLockdownCompliant even with no VM, so
        # Tier 2 also needs the explicit statement of where jobs run.
        raw_isolation = posture.get("jobIsolation")
        if raw_isolation == "virtual-machine":
            job_isolation = "virtual-machine"
            if posture.get("vmLockdownCompliant") is not True:
                tier2_blocks.append(f"{_ISOLATION_BLOCK_PREFIX}vm-not-locked-down")
        elif raw_isolation == "os-sandbox":
            job_isolation = "os-sandbox"
            tier2_blocks.append(f"{_ISOLATION_BLOCK_PREFIX}os-sandbox-only")
        elif raw_isolation == "none":
            job_isolation = "none"
            tier2_blocks.append(f"{_ISOLATION_BLOCK_PREFIX}no-job-runtime")
        else:
            tier2_blocks.append(f"{_ISOLATION_BLOCK_PREFIX}not-attested")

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
        # A sound host whose jobs are not VM-isolated may register so its work is
        # recorded. It is listed as Tier 1, which node_meets_policy scores at zero.
        active_failures.extend(
            b for b in tier2_blocks if not b.startswith(_ISOLATION_BLOCK_PREFIX)
        )
    if _TIER_RANK[required_tier] >= _TIER_RANK["tier2-mdm"]:
        active_failures.extend(mdm_blocks)

    blocking = list(tier2_blocks)
    if settings.require_strict_mdm or settings.min_tier == "tier2-mdm":
        blocking.extend(mdm_blocks)

    derived_id = node_id_raw or (
        _derive_node_id(x963_bytes) if x963_bytes is not None else "unknown"
    )
    fingerprint = hw_fingerprint or derived_id
    if effective_binary_sha and not _HEX64.fullmatch(effective_binary_sha):
        effective_binary_sha = None
    team_identifier = team_identifier[:64] if team_identifier else None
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
        job_isolation=job_isolation,
        blocking_reasons=_dedupe(blocking),
        failure_reasons=_dedupe(active_failures),
    )


# ---------------------------------------------------------------------------
# Shadow Weight Engine v2 (strictly 0% live weight in off / shadow mode)
# ---------------------------------------------------------------------------


def effective_node_status(node: MacComputeNode, *, now: datetime) -> str:
    """Stored status, or ``offline`` for an active node that stopped reporting.

    Derived on read: a silent node sends nothing that could update its own row.
    """
    if node.status != "active":
        return str(node.status)
    if node.last_heartbeat_at is None:
        return "offline"
    silence = (_as_utc(now) - _as_utc(node.last_heartbeat_at)).total_seconds()
    return "offline" if silence > NODE_OFFLINE_AFTER_SECONDS else "active"


def node_meets_policy(
    node: MacComputeNode,
    settings: MacComputeSettingsValues,
    *,
    now: datetime,
) -> bool:
    """Whether a registered node satisfies the active tier & liveness gates."""
    if effective_node_status(node, now=now) != "active":
        return False
    if node.job_isolation not in ("virtual-machine", "os-sandbox"):
        return False
    if settings.require_strict_mdm or settings.min_tier == "tier2-mdm":
        return bool(node.tier2_strict_mdm_eligible)
    if settings.min_tier == "tier2":
        return bool(node.tier2_eligible)
    return True


def _compute_network_factor(
    node: MacComputeNode,
    p: MacComputeScoringParams,
) -> tuple[float, bool]:
    """Compute monotonic verified network quality factor in [network_floor, 1.0]."""
    ewma_ms = _safe_optional_nonneg_float(node.network_latency_ewma_ms)
    p95_ms = _safe_optional_nonneg_float(node.network_latency_p95_ms)
    jitter_ms = _safe_optional_nonneg_float(node.network_jitter_ms)
    up_mbps = _safe_optional_nonneg_float(node.network_upload_mbps)
    down_mbps = _safe_optional_nonneg_float(node.network_download_mbps)

    has_any = any(
        v is not None for v in (ewma_ms, p95_ms, jitter_ms, up_mbps, down_mbps)
    )
    if not has_any:
        return round(p.network_unprobed_factor, 6), False

    # Neutral raw score corresponding to network_unprobed_factor for unmeasured dims
    span = max(1e-9, 1.0 - p.network_floor)
    unprobed_raw = max(
        0.0, min(1.0, (p.network_unprobed_factor - p.network_floor) / span)
    )

    # Latency sub-score: blend EWMA (60%) + p95 (40%) when both are available
    eff_lat: float | None
    if ewma_ms is not None and p95_ms is not None:
        eff_lat = 0.60 * ewma_ms + 0.40 * p95_ms
    elif ewma_ms is not None:
        eff_lat = ewma_ms
    else:
        eff_lat = p95_ms

    if eff_lat is not None:
        lat_span = max(1e-9, p.network_latency_bad_ms - p.network_latency_good_ms)
        lat_score = max(0.0, min(1.0, (p.network_latency_bad_ms - eff_lat) / lat_span))
    else:
        lat_score = unprobed_raw

    # Jitter sub-score
    if jitter_ms is not None:
        jit_span = max(1e-9, p.network_jitter_bad_ms - p.network_jitter_good_ms)
        jitter_score = max(
            0.0, min(1.0, (p.network_jitter_bad_ms - jitter_ms) / jit_span)
        )
    else:
        jitter_score = unprobed_raw

    # Bandwidth sub-scores: concave monotonic curve rewarding high upload/download
    if up_mbps is not None:
        up_score = min(1.0, up_mbps / p.network_upload_target_mbps) ** 0.7
    else:
        up_score = unprobed_raw

    if down_mbps is not None:
        down_score = min(1.0, down_mbps / p.network_download_target_mbps) ** 0.7
    else:
        down_score = unprobed_raw

    w_sum = (
        p.network_latency_weight
        + p.network_jitter_weight
        + p.network_upload_weight
        + p.network_download_weight
    )
    raw = (
        p.network_latency_weight * lat_score
        + p.network_jitter_weight * jitter_score
        + p.network_upload_weight * up_score
        + p.network_download_weight * down_score
    ) / max(1e-9, w_sum)

    factor = max(
        p.network_floor, min(1.0, p.network_floor + (1.0 - p.network_floor) * raw)
    )
    return round(factor, 6), True


def _compute_reliability_factor(
    node: MacComputeNode,
    p: MacComputeScoringParams,
    *,
    now: datetime,
    lease_outcomes: Sequence[MacComputeLeaseOutcome] | None,
) -> tuple[float, float, float]:
    """Compute lease execution reliability with time-decaying mid-lease drop slash.

    ``lease_graceful_drain`` events are never penalized. ``lease_node_lost``
    events apply a steep multiplicative slash that decays exponentially over
    ``reliability_node_lost_halflife_hours`` as the operator proves sustained
    fault-free execution.
    """
    decayed_lost = 0.0
    decayed_failed_start = 0.0

    if lease_outcomes is not None:
        for evt in lease_outcomes:
            occurred = _as_utc(evt.occurred_at)
            age_hours = max(0.0, (now - occurred).total_seconds() / 3600.0)
            if evt.outcome == "lease_node_lost":
                decayed_lost += 0.5 ** (
                    age_hours / p.reliability_node_lost_halflife_hours
                )
            elif evt.outcome == "lease_failed_start":
                decayed_failed_start += 0.5 ** (
                    age_hours / p.reliability_failed_start_halflife_hours
                )
    else:
        lost_count = _safe_nonneg_int(node.lease_node_lost_count)
        if lost_count > 0:
            if node.last_node_lost_at is not None:
                age_hours = max(
                    0.0,
                    (now - _as_utc(node.last_node_lost_at)).total_seconds() / 3600.0,
                )
                decayed_lost = float(lost_count) * (
                    0.5 ** (age_hours / p.reliability_node_lost_halflife_hours)
                )
            else:
                decayed_lost = float(lost_count)
        decayed_failed_start = float(_safe_nonneg_int(node.lease_failed_start_count))

    node_lost_mult = (1.0 - p.reliability_node_lost_slash) ** decayed_lost
    failed_start_mult = (
        1.0 - p.reliability_failed_start_penalty
    ) ** decayed_failed_start
    completed_count = _safe_nonneg_int(node.lease_completed_count)
    completion_bonus = min(
        p.reliability_completion_bonus_cap,
        float(completed_count) * p.reliability_completion_bonus_step,
    )

    raw = (1.0 + completion_bonus) * node_lost_mult * failed_start_mult
    cap = 1.0 + p.reliability_completion_bonus_cap
    factor = max(p.reliability_floor, min(cap, raw))
    return (
        round(factor, 6),
        round(decayed_lost, 6),
        round(decayed_failed_start, 6),
    )


def compute_node_score_breakdown(
    node: MacComputeNode,
    *,
    settings: MacComputeSettingsValues,
    probe_total: int = 0,
    probe_passed: int = 0,
    now: datetime | None = None,
    lease_outcomes: Sequence[MacComputeLeaseOutcome] | None = None,
    hotkey_active_node_count: int = 1,
) -> MacComputeScoreBreakdown:
    """Deterministic IM v2 multi-factor score & full observability breakdown."""
    ts = _as_utc(now or datetime.now(UTC))
    if not node_meets_policy(node, settings, now=ts):
        return MacComputeScoreBreakdown(
            formula_version="v2",
            policy_eligible=False,
            capacity_factor=0.0,
            uptime_factor=0.0,
            network_factor=0.0,
            reliability_factor=0.0,
            probe_factor=0.0,
            sybil_factor=1.0,
            composite_score=0.0,
        )

    p = settings.scoring_params

    # 1. Hardware & capacity factor (monotonic + capped against self-report gaming)
    gflops = _safe_optional_nonneg_float(node.metal_gflops) or 0.0
    gflops_norm = min(p.capacity_max_gflops_norm, max(0.1, gflops / 10_000.0))
    ram_gb = float(_safe_nonneg_int(node.unified_memory_bytes)) / float(1024**3)
    ram_norm = min(p.capacity_max_ram_norm, max(0.25, ram_gb / 32.0))
    slot_cap = max(1, _safe_nonneg_int(node.max_vm_slots))
    slot_norm = min(p.capacity_max_slot_norm, float(slot_cap) / 2.0)
    avail_slots = min(slot_cap, _safe_nonneg_int(node.available_vm_slots))
    slot_avail_ratio = float(avail_slots) / float(slot_cap)
    slot_avail_factor = (
        p.capacity_slot_avail_floor
        + (1.0 - p.capacity_slot_avail_floor) * slot_avail_ratio
    )
    cap_wsum = p.capacity_gflops_weight + p.capacity_ram_weight + p.capacity_slot_weight
    hw_core = (
        p.capacity_gflops_weight * gflops_norm
        + p.capacity_ram_weight * ram_norm
        + p.capacity_slot_weight * slot_norm
    ) / max(1e-9, cap_wsum)
    mdm_bonus = p.tier2_mdm_bonus if node.tier2_strict_mdm_eligible else 1.0
    capacity_factor = round(hw_core * slot_avail_factor * mdm_bonus, 6)

    # 2. Multi-window uptime & continuity factor
    u24_sec, u7d_sec = uptime_windows(node.uptime_hours or {}, now=ts)
    u24_ratio = min(1.0, float(u24_sec) / 86_400.0)
    u7d_ratio = min(1.0, float(u7d_sec) / 604_800.0)
    u_wsum = p.uptime_24h_weight + p.uptime_7d_weight
    window_ratio = (
        p.uptime_24h_weight * u24_ratio + p.uptime_7d_weight * u7d_ratio
    ) / max(1e-9, u_wsum)
    streak_hours = float(_safe_nonneg_int(node.consecutive_uptime_seconds)) / 3600.0
    streak_progress = min(1.0, streak_hours / p.uptime_streak_ramp_hours)
    streak_mult = (
        p.uptime_streak_floor + (1.0 - p.uptime_streak_floor) * streak_progress
    )
    restarts = restarts_7d(node.restart_hours or {}, now=ts)
    restart_mult = max(
        p.uptime_restart_floor,
        math.exp(-p.uptime_restart_penalty_rate * float(restarts)),
    )
    base_uptime = p.uptime_floor + (1.0 - p.uptime_floor) * window_ratio
    min_uptime = max(p.uptime_floor, 0.05)
    uptime_factor = round(
        max(min_uptime, min(1.0, base_uptime * streak_mult * restart_mult)), 6
    )

    # 3. Verified network quality factor
    network_factor, network_probed = _compute_network_factor(node, p)

    # 4. Lease execution reliability factor
    reliability_factor, decayed_lost, decayed_failed_start = (
        _compute_reliability_factor(
            node,
            p,
            now=ts,
            lease_outcomes=lease_outcomes,
        )
    )

    # 5. Synthetic probe pass factor
    total_p = _safe_nonneg_int(probe_total)
    passed_p = min(total_p, _safe_nonneg_int(probe_passed))
    if total_p > 0:
        pass_rate = float(passed_p) / float(total_p)
        probe_factor = round(p.probe_floor + (1.0 - p.probe_floor) * pass_rate, 6)
    else:
        bonus_room = max(0.0, 1.0 - p.probe_unprobed_base)
        probe_bonus = min(
            bonus_room, 0.05 * _safe_nonneg_int(node.verified_probe_passes)
        )
        probe_factor = round(min(1.0, p.probe_unprobed_base + probe_bonus), 6)

    # 6. Anti-Sybil per-hotkey concentration normalization
    hk_count = max(1, _safe_nonneg_int(hotkey_active_node_count))
    start = p.hotkey_diminishing_returns_start
    if hk_count <= start:
        sybil_factor = 1.0
    else:
        effective = float(start) + (
            float(hk_count - start) ** p.hotkey_diminishing_returns_exponent
        )
        sybil_factor = round(max(0.05, min(1.0, effective / float(hk_count))), 6)

    raw_composite = (
        capacity_factor
        * uptime_factor
        * network_factor
        * reliability_factor
        * probe_factor
        * sybil_factor
    )
    composite = (
        round(raw_composite, 6)
        if math.isfinite(raw_composite) and raw_composite > 0.0
        else 0.0
    )

    return MacComputeScoreBreakdown(
        formula_version="v2",
        policy_eligible=True,
        capacity_factor=capacity_factor,
        uptime_factor=uptime_factor,
        network_factor=network_factor,
        reliability_factor=reliability_factor,
        probe_factor=probe_factor,
        sybil_factor=sybil_factor,
        composite_score=composite,
        uptime_24h_ratio=round(u24_ratio, 6),
        uptime_7d_ratio=round(u7d_ratio, 6),
        uptime_streak_multiplier=round(streak_mult, 6),
        uptime_restart_multiplier=round(restart_mult, 6),
        network_probed=network_probed,
        decayed_node_lost_faults=decayed_lost,
        decayed_failed_start_faults=decayed_failed_start,
    )


def compute_node_shadow_score(
    node: MacComputeNode,
    *,
    settings: MacComputeSettingsValues,
    probe_total: int = 0,
    probe_passed: int = 0,
    now: datetime | None = None,
    lease_outcomes: Sequence[MacComputeLeaseOutcome] | None = None,
    hotkey_active_node_count: int = 1,
) -> float:
    """Deterministic IM v2 composite shadow score for a Mac Compute node."""
    breakdown = compute_node_score_breakdown(
        node,
        settings=settings,
        probe_total=probe_total,
        probe_passed=probe_passed,
        now=now,
        lease_outcomes=lease_outcomes,
        hotkey_active_node_count=hotkey_active_node_count,
    )
    return breakdown.composite_score


def allocate_bps_largest_remainder(
    scores: Mapping[str, float],
    total_bps: int,
) -> dict[str, int]:
    """Deterministically allocate ``total_bps`` integers proportionally to scores."""
    out = dict.fromkeys(scores, 0)
    if total_bps <= 0:
        return out
    positive = [
        (k, float(v)) for k, v in scores.items() if math.isfinite(v) and v > 0.0
    ]
    total_score = sum(v for _, v in positive)
    if total_score <= 0.0 or not math.isfinite(total_score):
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


@dataclass(frozen=True)
class FleetScores:
    """Every node with its breakdown and shadow weight at one moment."""

    nodes: list[MacComputeNode]
    breakdowns: dict[str, MacComputeScoreBreakdown]
    weight_bps: dict[str, int]


async def lock_fleet(session: AsyncSession) -> None:
    """Serialize fleet writers. Each rewrites every node's weight, so two that
    first locked different nodes would deadlock."""
    await session.execute(
        select(func.pg_advisory_xact_lock(func.hashtextextended(_FLEET_LOCK_KEY, 0)))
    )


async def score_fleet(
    session: AsyncSession,
    *,
    settings: MacComputeSettingsValues,
    now: datetime,
) -> FleetScores:
    """Score the whole fleet as of ``now`` without writing anything."""
    ts = _as_utc(now)
    nodes = list(
        (
            await session.scalars(
                select(MacComputeNode).order_by(MacComputeNode.node_id.asc())
            )
        ).all()
    )
    if not nodes:
        return FleetScores(nodes=[], breakdowns={}, weight_bps={})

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

    lookback_cutoff = ts - timedelta(days=LEASE_OUTCOME_LOOKBACK_DAYS)
    outcome_rows = (
        await session.scalars(
            select(MacComputeLeaseOutcome).where(
                MacComputeLeaseOutcome.occurred_at >= lookback_cutoff,
                MacComputeLeaseOutcome.outcome.in_(
                    ("lease_node_lost", "lease_failed_start")
                ),
                # Containment never fails on an odd value, unlike a boolean cast.
                ~MacComputeLeaseOutcome.details_json.contains({"self_requested": True}),
            )
        )
    ).all()
    outcomes_by_node: dict[str, list[MacComputeLeaseOutcome]] = defaultdict(list)
    for evt in outcome_rows:
        outcomes_by_node[evt.node_id].append(evt)

    # Anti-Sybil count of active policy-eligible nodes per owner hotkey
    hotkey_active_counts: dict[str, int] = defaultdict(int)
    for node in nodes:
        if node_meets_policy(node, settings, now=ts):
            hotkey_active_counts[node.owner_hotkey] += 1

    breakdowns: dict[str, MacComputeScoreBreakdown] = {}
    for node in nodes:
        total_p, passed_p = probe_stats.get(node.node_id, (0, 0))
        node_outcomes = outcomes_by_node.get(node.node_id, [])
        breakdowns[node.node_id] = compute_node_score_breakdown(
            node,
            settings=settings,
            probe_total=total_p,
            probe_passed=passed_p,
            now=ts,
            lease_outcomes=node_outcomes,
            hotkey_active_node_count=max(
                1, hotkey_active_counts.get(node.owner_hotkey, 1)
            ),
        )

    pool_bps = 0 if settings.mode == "off" else settings.shadow_emission_share_bps
    weight_bps = allocate_bps_largest_remainder(
        {node_id: b.composite_score for node_id, b in breakdowns.items()}, pool_bps
    )
    return FleetScores(nodes=nodes, breakdowns=breakdowns, weight_bps=weight_bps)


async def recompute_fleet_shadow_weights(
    session: AsyncSession,
    *,
    settings: MacComputeSettingsValues,
    now: datetime | None = None,
) -> FleetScores:
    """Recompute and store breakdown, ``shadow_score``, and ``shadow_weight_bps``."""
    fleet = await score_fleet(
        session, settings=settings, now=_as_utc(now or datetime.now(UTC))
    )
    for node in fleet.nodes:
        breakdown = fleet.breakdowns[node.node_id]
        node.score_breakdown_json = breakdown.model_dump(mode="json")
        node.shadow_score = breakdown.composite_score
        node.shadow_weight_bps = fleet.weight_bps.get(node.node_id, 0)

    await session.flush()
    return fleet


# ---------------------------------------------------------------------------
# Settings & Serialization Helpers
# ---------------------------------------------------------------------------


def _parse_scoring_params(raw: Any) -> MacComputeScoringParams:
    if isinstance(raw, MacComputeScoringParams):
        return raw
    if isinstance(raw, Mapping) and raw:
        return MacComputeScoringParams.model_validate(dict(raw))
    return MacComputeScoringParams()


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
        scoring_params=_parse_scoring_params(row.scoring_params),
    )


def _revision_to_row(
    rev: MacComputeImSettingsRevision,
) -> MacComputeSettingsRevisionRow:
    return MacComputeSettingsRevisionRow(
        version=int(rev.version),
        settings=MacComputeSettingsValues.model_validate(rev.settings_json or {}),
        reason=rev.reason,
        actor=rev.actor,
        created_at=rev.created_at,
    )


def settings_view(
    values: MacComputeSettingsValues,
    row: MacComputeImSettings | None,
    *,
    history: Sequence[MacComputeImSettingsRevision] = (),
) -> MacComputeSettingsView:
    return MacComputeSettingsView(
        version=row.version if row is not None else 0,
        settings=values,
        live_emissions_active=live_emissions_active(values.mode),
        updated_by=row.updated_by if row is not None else None,
        updated_at=row.updated_at if row is not None else None,
        confirmation_hint=mac_compute_settings_confirmation(values.mode),
        history=[_revision_to_row(rev) for rev in history],
    )


async def load_settings(
    session: AsyncSession,
) -> tuple[MacComputeSettingsValues, MacComputeImSettings | None]:
    row = await session.get(MacComputeImSettings, SETTINGS_ID)
    return _row_to_settings(row), row


async def load_settings_history(
    session: AsyncSession,
    *,
    limit: int = 20,
) -> list[MacComputeImSettingsRevision]:
    if limit <= 0:
        return []
    return list(
        (
            await session.scalars(
                select(MacComputeImSettingsRevision)
                .order_by(MacComputeImSettingsRevision.version.desc())
                .limit(limit)
            )
        ).all()
    )


async def apply_settings(
    session: AsyncSession,
    payload: MacComputeSettingsUpdate,
    *,
    now: datetime | None = None,
) -> MacComputeSettingsView:
    """CAS-guarded update to ``mac_compute_im_settings`` with audit revision log."""
    expected_phrase = mac_compute_settings_confirmation(payload.settings.mode)
    if payload.confirmation != expected_phrase:
        raise HTTPException(
            status_code=400,
            detail=f"confirmation must match exact phrase: {expected_phrase!r}",
        )
    ts = _as_utc(now or datetime.now(UTC))
    await lock_fleet(session)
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
    row.scoring_params = s.scoring_params.model_dump(mode="json")
    row.version = row.version + 1
    row.updated_by = payload.actor
    row.updated_at = ts

    revision = MacComputeImSettingsRevision(
        version=row.version,
        settings_json=s.model_dump(mode="json"),
        reason=payload.reason,
        actor=payload.actor,
        created_at=ts,
    )
    session.add(revision)

    await session.flush()
    await recompute_fleet_shadow_weights(session, settings=s, now=ts)
    history = await load_settings_history(session, limit=20)
    return settings_view(s, row, history=history)


def node_to_row(
    node: MacComputeNode,
    *,
    settings: MacComputeSettingsValues,
    fleet: FleetScores,
    now: datetime,
) -> MacComputeNodeRow:
    live_active = live_emissions_active(settings.mode)
    breakdown = fleet.breakdowns[node.node_id]
    uptime_24h, uptime_7d = uptime_windows(node.uptime_hours or {}, now=now)
    weight_bps = fleet.weight_bps.get(node.node_id, 0)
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
        job_isolation=node.job_isolation,  # type: ignore[arg-type]
        status=effective_node_status(node, now=now),  # type: ignore[arg-type]
        last_attestation_at=node.last_attestation_at,
        last_heartbeat_at=node.last_heartbeat_at,
        uptime_seconds_24h=uptime_24h,
        uptime_seconds_7d=uptime_7d,
        consecutive_uptime_seconds=int(node.consecutive_uptime_seconds),
        unscheduled_restarts_7d=restarts_7d(node.restart_hours or {}, now=now),
        network_latency_ewma_ms=node.network_latency_ewma_ms,
        network_latency_p95_ms=node.network_latency_p95_ms,
        network_jitter_ms=node.network_jitter_ms,
        network_upload_mbps=node.network_upload_mbps,
        network_download_mbps=node.network_download_mbps,
        last_network_probe_at=node.last_network_probe_at,
        lease_completed_count=int(node.lease_completed_count),
        lease_failed_start_count=int(node.lease_failed_start_count),
        lease_node_lost_count=int(node.lease_node_lost_count),
        lease_graceful_drain_count=int(node.lease_graceful_drain_count),
        last_node_lost_at=node.last_node_lost_at,
        verified_probe_passes=int(node.verified_probe_passes),
        score_breakdown=breakdown,
        shadow_score=breakdown.composite_score,
        shadow_weight_bps=weight_bps,
        # Strictly 0 while mode in ("off", "shadow")
        live_weight_bps=weight_bps if live_active else 0,
    )


# ---------------------------------------------------------------------------
# Challenge, Registration, Heartbeat, Probe & Lease Outcome Operations
# ---------------------------------------------------------------------------


async def mint_challenge(
    session: AsyncSession,
    payload: MacComputeChallengeRequest,
    *,
    now: datetime | None = None,
    ttl_seconds: int = DEFAULT_CHALLENGE_TTL_SECONDS,
) -> MacComputeChallengeResponse:
    ts = _as_utc(now or datetime.now(UTC))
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
    expires = _as_utc(row.expires_at)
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
    ts = _as_utc(now or datetime.now(UTC))
    await lock_fleet(session)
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
        by_fp = await session.scalar(
            select(MacComputeNode)
            .where(MacComputeNode.node_fingerprint == verdict.node_fingerprint)
            .with_for_update()
        )
        if by_fp is not None:
            # The fingerprint and hotkey are both public, so neither proves the
            # caller holds the registered key. Never re-key a node on them.
            raise HTTPException(
                status_code=409,
                detail="hardware fingerprint already registered with another node key",
            )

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
            job_isolation=verdict.job_isolation,
            status="active",
            last_attestation_at=ts,
            last_heartbeat_at=ts,
            uptime_seconds_24h=0,
            uptime_seconds_7d=0,
            consecutive_uptime_seconds=0,
            unscheduled_restarts_7d=0,
            lease_completed_count=0,
            lease_failed_start_count=0,
            lease_node_lost_count=0,
            lease_graceful_drain_count=0,
            verified_probe_passes=0,
            score_breakdown_json={},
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
        if existing.status == "revoked":
            raise HTTPException(status_code=403, detail="Mac Compute node is revoked")
        existing.source = payload.source
        existing.public_key_pem = verdict.public_key_pem
        existing.public_key_base64 = verdict.public_key_base64
        existing.key_backing = verdict.key_backing
        existing.chip_model = caps.chip_model
        existing.hardware_model = caps.hardware_model
        existing.unified_memory_bytes = caps.unified_memory_bytes
        existing.total_physical_cores = caps.total_physical_cores
        if not existing.verified_probe_passes:
            existing.metal_gflops = caps.metal_gflops
        existing.max_vm_slots = max_slots
        existing.available_vm_slots = avail_slots
        existing.security_tier = verdict.security_tier
        existing.tier2_eligible = verdict.tier2_eligible
        existing.tier2_strict_mdm_eligible = verdict.tier2_strict_mdm_eligible
        existing.runner_binary_sha256 = verdict.runner_binary_sha256
        existing.team_identifier = verdict.team_identifier
        existing.blocking_reasons = list(verdict.blocking_reasons)
        existing.job_isolation = verdict.job_isolation
        # Only a heartbeat changes liveness or status, so re-registering cannot
        # hide downtime or a drain.
        existing.last_attestation_at = ts
        existing.updated_at = ts
        node = existing

    await session.flush()
    fleet = await recompute_fleet_shadow_weights(session, settings=settings, now=ts)
    return node_to_row(node, settings=settings, fleet=fleet, now=ts)


def heartbeat_signing_bytes(payload: MacComputeHeartbeatRequest) -> bytes:
    """Bytes the node key signs. Field order and spelling are the wire contract."""
    slots = payload.max_vm_slots
    report = payload.attestation_report
    attestation = (
        hashlib.sha256(report.signatureBase64.encode("utf-8")).hexdigest()
        if report is not None
        else ""
    )
    return "\n".join(
        (
            HEARTBEAT_SIGNATURE_DOMAIN,
            f"node_id={payload.node_id}",
            f"miner_hotkey={payload.miner_hotkey}",
            f"sequence={payload.sequence}",
            f"available_vm_slots={payload.available_vm_slots}",
            f"max_vm_slots={'' if slots is None else slots}",
            f"paused={int(payload.paused)}",
            f"draining={int(payload.draining)}",
            f"unscheduled_restart={int(payload.unscheduled_restart)}",
            f"challenge={payload.challenge or ''}",
            f"attestation_sha256={attestation}",
        )
    ).encode("ascii")


def _verify_heartbeat(
    node: MacComputeNode, payload: MacComputeHeartbeatRequest, *, now: datetime
) -> None:
    """Require a fresh, never-seen heartbeat signed by the node's registered key."""
    pub_key, _, _, _ = _load_p256_public_key(
        public_key_base64=node.public_key_base64, public_key_pem=node.public_key_pem
    )
    try:
        if pub_key is None:
            raise ValueError("node has no usable public key")
        pub_key.verify(
            base64.b64decode(payload.signature_base64, validate=True),
            heartbeat_signing_bytes(payload),
            ec.ECDSA(hashes.SHA256()),
        )
    except (InvalidSignature, ValueError):
        raise HTTPException(
            status_code=403, detail="heartbeat signature is invalid"
        ) from None

    age_ms = int(now.timestamp() * 1000) - payload.sequence
    if age_ms > HEARTBEAT_MAX_AGE_MS or age_ms < -HEARTBEAT_MAX_FUTURE_MS:
        raise HTTPException(
            status_code=403,
            detail="heartbeat sequence is not current; check the Mac's clock",
        )
    if payload.sequence <= int(node.last_heartbeat_sequence):
        raise HTTPException(
            status_code=409, detail="heartbeat sequence already used (replay)"
        )


def record_uptime(
    hours: Mapping[str, int], *, end: datetime, seconds: int
) -> dict[str, int]:
    """Credit ``seconds`` ending at ``end`` to hourly buckets and drop old ones."""
    last = int(_as_utc(end).timestamp())
    kept = {
        hour: int(value)
        for hour, value in hours.items()
        if int(hour) > last // 3600 - UPTIME_WINDOW_HOURS
    }
    start = last - seconds
    while start < last:
        hour = start // 3600
        stop = min(last, (hour + 1) * 3600)
        kept[str(hour)] = min(3600, kept.get(str(hour), 0) + stop - start)
        start = stop
    return kept


def uptime_windows(hours: Mapping[str, int], *, now: datetime) -> tuple[int, int]:
    """Observed seconds in the last 24 hours and 7 days, to the clock hour."""
    current = int(_as_utc(now).timestamp()) // 3600
    day = sum(int(v) for h, v in hours.items() if int(h) > current - 24)
    week = sum(int(v) for h, v in hours.items() if int(h) > current - 168)
    return min(day, 86_400), min(week, 604_800)


def restarts_7d(hours: Mapping[str, int], *, now: datetime) -> int:
    current = int(_as_utc(now).timestamp()) // 3600
    return sum(
        int(v) for h, v in hours.items() if int(h) > current - UPTIME_WINDOW_HOURS
    )


def _check_heartbeat_sender(
    node: MacComputeNode, payload: MacComputeHeartbeatRequest
) -> None:
    if node.owner_hotkey != payload.miner_hotkey:
        raise HTTPException(
            status_code=403, detail="node does not belong to miner_hotkey"
        )
    if node.status == "revoked":
        raise HTTPException(status_code=403, detail="Mac Compute node is revoked")


async def heartbeat_node(
    session: AsyncSession,
    payload: MacComputeHeartbeatRequest,
    *,
    now: datetime | None = None,
) -> MacComputeNodeRow:
    """Verify a signed heartbeat, then update slots, uptime and drain/pause state."""
    ts = _as_utc(now or datetime.now(UTC))
    # Anyone can call this, so check the signature before taking the fleet lock.
    known = await session.get(MacComputeNode, payload.node_id)
    if known is None:
        raise HTTPException(status_code=404, detail="Mac Compute node not found")
    _check_heartbeat_sender(known, payload)
    _verify_heartbeat(known, payload, now=ts)
    await lock_fleet(session)
    settings, _ = await load_settings(session)
    node = await session.get(
        MacComputeNode, payload.node_id, with_for_update=True, populate_existing=True
    )
    if node is None:
        raise HTTPException(status_code=404, detail="Mac Compute node not found")
    _check_heartbeat_sender(node, payload)
    _verify_heartbeat(node, payload, now=ts)

    if payload.attestation_report is not None and payload.challenge is not None:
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
        node.job_isolation = verdict.job_isolation
        node.last_attestation_at = ts
    node.last_heartbeat_sequence = payload.sequence

    if payload.max_vm_slots is not None:
        node.max_vm_slots = max(0, int(payload.max_vm_slots))
    node.available_vm_slots = min(
        node.max_vm_slots, max(0, int(payload.available_vm_slots))
    )

    # Time counts only if the node was already active when it began, so toggling
    # to active just before a heartbeat earns nothing.
    gap = 0.0
    if node.last_heartbeat_at is not None:
        gap = max(0.0, (ts - _as_utc(node.last_heartbeat_at)).total_seconds())
    counted = (
        node.status == "active"
        and not payload.unscheduled_restart
        and gap <= NODE_OFFLINE_AFTER_SECONDS
    )
    step = min(int(gap), HEARTBEAT_MAX_CREDIT_SECONDS) if counted else 0
    node.uptime_hours = record_uptime(node.uptime_hours or {}, end=ts, seconds=step)
    node.uptime_seconds_24h, node.uptime_seconds_7d = uptime_windows(
        node.uptime_hours, now=ts
    )
    hour = int(ts.timestamp()) // 3600
    restarts = {
        h: int(v)
        for h, v in (node.restart_hours or {}).items()
        if int(h) > hour - UPTIME_WINDOW_HOURS
    }
    if payload.unscheduled_restart:
        restarts[str(hour)] = restarts.get(str(hour), 0) + 1
    node.restart_hours = restarts
    node.unscheduled_restarts_7d = sum(restarts.values())
    node.consecutive_uptime_seconds = (
        int(node.consecutive_uptime_seconds) + step if counted else 0
    )

    if payload.draining:
        node.status = "drained"
    elif payload.paused:
        node.status = "paused"
    else:
        node.status = "active"
    # A server clock that steps back must not let the same time count twice.
    previous = node.last_heartbeat_at
    node.last_heartbeat_at = max(ts, _as_utc(previous)) if previous else ts
    node.updated_at = ts

    await session.flush()
    fleet = await recompute_fleet_shadow_weights(session, settings=settings, now=ts)
    return node_to_row(node, settings=settings, fleet=fleet, now=ts)


async def record_probe_receipt(
    session: AsyncSession,
    payload: MacComputeProbeReceiptRequest,
    *,
    now: datetime | None = None,
) -> MacComputeProbeReceiptRow:
    """Record a verified synthetic/network probe receipt and update IM v2 scoring."""
    ts = _as_utc(now or datetime.now(UTC))
    await lock_fleet(session)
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
        jitter_ms=payload.jitter_ms,
        upload_mbps=payload.upload_mbps,
        download_mbps=payload.download_mbps,
        details_json=dict(payload.details),
        recorded_by=payload.actor,
        recorded_at=ts,
    )
    session.add(receipt)
    await session.flush()

    if payload.passed:
        node.verified_probe_passes = int(node.verified_probe_passes) + 1
        if payload.metal_gflops is not None and payload.metal_gflops > 0:
            node.metal_gflops = float(payload.metal_gflops)

    # Update verified network quality telemetry (EWMA/p95 RTT, jitter, throughput)
    alpha = settings.scoring_params.network_ewma_alpha
    network_updated = False

    if payload.latency_ms is not None:
        node.network_latency_ewma_ms = _compute_ewma(
            node.network_latency_ewma_ms, float(payload.latency_ms), alpha
        )
        recent_latencies = list(
            (
                await session.scalars(
                    select(MacComputeProbeReceipt.latency_ms)
                    .where(
                        MacComputeProbeReceipt.node_id == node.node_id,
                        MacComputeProbeReceipt.latency_ms.is_not(None),
                    )
                    .order_by(MacComputeProbeReceipt.recorded_at.desc())
                    .limit(NETWORK_P95_SAMPLE_WINDOW)
                )
            ).all()
        )
        numeric_lats = [float(v) for v in recent_latencies if v is not None]
        node.network_latency_p95_ms = _compute_p95(numeric_lats)
        if payload.jitter_ms is None:
            est_jitter = _estimate_jitter_from_latencies(list(reversed(numeric_lats)))
            if est_jitter is not None:
                node.network_jitter_ms = est_jitter
        network_updated = True

    if payload.jitter_ms is not None:
        node.network_jitter_ms = _compute_ewma(
            node.network_jitter_ms, float(payload.jitter_ms), alpha
        )
        network_updated = True

    if payload.upload_mbps is not None:
        node.network_upload_mbps = _compute_ewma(
            node.network_upload_mbps, float(payload.upload_mbps), alpha
        )
        network_updated = True

    if payload.download_mbps is not None:
        node.network_download_mbps = _compute_ewma(
            node.network_download_mbps, float(payload.download_mbps), alpha
        )
        network_updated = True

    if network_updated:
        node.last_network_probe_at = ts

    node.updated_at = ts

    await session.flush()
    await recompute_fleet_shadow_weights(session, settings=settings, now=ts)
    return MacComputeProbeReceiptRow(
        receipt_id=receipt.receipt_id,
        node_id=receipt.node_id,
        probe_type=receipt.probe_type,  # type: ignore[arg-type]
        passed=receipt.passed,
        challenge=receipt.challenge,
        metal_gflops=receipt.metal_gflops,
        latency_ms=receipt.latency_ms,
        jitter_ms=receipt.jitter_ms,
        upload_mbps=receipt.upload_mbps,
        download_mbps=receipt.download_mbps,
        details=dict(receipt.details_json or {}),
        recorded_by=receipt.recorded_by,
        recorded_at=receipt.recorded_at,
    )


def _lease_outcome_to_row(
    evt: MacComputeLeaseOutcome,
    *,
    idempotent_replay: bool = False,
    fleet: FleetScores | None = None,
) -> MacComputeLeaseOutcomeRow:
    breakdown = fleet.breakdowns.get(evt.node_id) if fleet is not None else None
    return MacComputeLeaseOutcomeRow(
        event_id=evt.event_id,
        node_id=evt.node_id,
        lease_id=evt.lease_id,
        outcome=evt.outcome,  # type: ignore[arg-type]
        duration_seconds=evt.duration_seconds,
        details=dict(evt.details_json or {}),
        recorded_by=evt.recorded_by,
        occurred_at=evt.occurred_at,
        recorded_at=evt.recorded_at,
        idempotent_replay=idempotent_replay,
        node_shadow_score=breakdown.composite_score if breakdown else None,
        node_shadow_weight_bps=(
            fleet.weight_bps.get(evt.node_id, 0) if fleet is not None else None
        ),
        node_score_breakdown=breakdown,
    )


def _validate_lease_outcome_replay(
    existing: MacComputeLeaseOutcome,
    payload: MacComputeLeaseOutcomeRequest,
) -> None:
    if (
        existing.node_id != payload.node_id
        or existing.lease_id != payload.lease_id
        or existing.outcome != payload.outcome
    ):
        raise HTTPException(
            status_code=409,
            detail=(
                f"event_id {payload.event_id!r} already exists with different "
                f"node_id/lease_id/outcome"
            ),
        )


async def report_lease_outcome(
    session: AsyncSession, report: MacComputeLeaseOutcomeReport
) -> MacComputeLeaseOutcomeRow:
    """Record a lease result from Ditto's Compute Router."""
    return await record_lease_outcome(
        session,
        MacComputeLeaseOutcomeRequest(
            event_id=str(report.event_id),
            node_id=report.node_id,
            lease_id=str(report.lease_id),
            outcome=report.outcome,
            duration_seconds=report.duration_seconds,
            occurred_at=report.occurred_at,
            details={
                "jobs_completed": report.jobs_completed,
                "jobs_failed": report.jobs_failed,
                "self_requested": report.self_requested,
            },
            actor="compute_router",
        ),
    )


async def record_lease_outcome(
    session: AsyncSession,
    payload: MacComputeLeaseOutcomeRequest,
    *,
    now: datetime | None = None,
) -> MacComputeLeaseOutcomeRow:
    """Idempotently record a Compute Router lease outcome and recompute weights."""
    ts = _as_utc(now or datetime.now(UTC))
    occurred_at = min(_as_utc(payload.occurred_at), ts) if payload.occurred_at else ts
    await lock_fleet(session)
    settings, _ = await load_settings(session)

    existing = await session.get(MacComputeLeaseOutcome, payload.event_id)
    if existing is not None:
        _validate_lease_outcome_replay(existing, payload)
        return _lease_outcome_to_row(
            existing,
            idempotent_replay=True,
            fleet=await score_fleet(session, settings=settings, now=ts),
        )

    node_exists = await session.scalar(
        select(MacComputeNode.node_id).where(MacComputeNode.node_id == payload.node_id)
    )
    if node_exists is None:
        raise HTTPException(status_code=404, detail="Mac Compute node not found")

    inserted_event_id = await session.scalar(
        pg_insert(MacComputeLeaseOutcome)
        .values(
            event_id=payload.event_id,
            node_id=payload.node_id,
            lease_id=payload.lease_id,
            outcome=payload.outcome,
            duration_seconds=payload.duration_seconds,
            details_json=dict(payload.details),
            recorded_by=payload.actor,
            occurred_at=occurred_at,
            recorded_at=ts,
        )
        .on_conflict_do_nothing(index_elements=[MacComputeLeaseOutcome.event_id])
        .returning(MacComputeLeaseOutcome.event_id)
    )
    if inserted_event_id is None:
        existing = await session.get(MacComputeLeaseOutcome, payload.event_id)
        if existing is None:
            raise HTTPException(
                status_code=409,
                detail=f"concurrent conflict recording event_id {payload.event_id!r}",
            )
        _validate_lease_outcome_replay(existing, payload)
        return _lease_outcome_to_row(
            existing,
            idempotent_replay=True,
            fleet=await score_fleet(session, settings=settings, now=ts),
        )

    evt = await session.get(MacComputeLeaseOutcome, inserted_event_id)
    node = await session.get(MacComputeNode, payload.node_id, with_for_update=True)
    if evt is None or node is None:
        raise HTTPException(status_code=404, detail="Mac Compute node not found")

    if payload.details.get("self_requested") is True:
        pass  # Recorded above. Work for yourself neither earns nor costs score.
    elif payload.outcome == "lease_completed":
        node.lease_completed_count = int(node.lease_completed_count) + 1
    elif payload.outcome == "lease_failed_start":
        node.lease_failed_start_count = int(node.lease_failed_start_count) + 1
    elif payload.outcome == "lease_node_lost":
        node.lease_node_lost_count = int(node.lease_node_lost_count) + 1
        if node.last_node_lost_at is None or occurred_at > _as_utc(
            node.last_node_lost_at
        ):
            node.last_node_lost_at = occurred_at
    elif payload.outcome == "lease_graceful_drain":
        node.lease_graceful_drain_count = int(node.lease_graceful_drain_count) + 1

    node.updated_at = ts
    await session.flush()
    fleet = await recompute_fleet_shadow_weights(session, settings=settings, now=ts)
    return _lease_outcome_to_row(evt, idempotent_replay=False, fleet=fleet)


async def list_lease_outcomes(
    session: AsyncSession,
    *,
    node_id: str | None = None,
    outcome: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> MacComputeLeaseOutcomePage:
    stmt = select(MacComputeLeaseOutcome)
    count_stmt = select(func.count()).select_from(MacComputeLeaseOutcome)
    if node_id is not None:
        stmt = stmt.where(MacComputeLeaseOutcome.node_id == node_id)
        count_stmt = count_stmt.where(MacComputeLeaseOutcome.node_id == node_id)
    if outcome is not None:
        stmt = stmt.where(MacComputeLeaseOutcome.outcome == outcome)
        count_stmt = count_stmt.where(MacComputeLeaseOutcome.outcome == outcome)

    rows = (
        await session.scalars(
            stmt.order_by(
                MacComputeLeaseOutcome.occurred_at.desc(),
                MacComputeLeaseOutcome.event_id.asc(),
            )
            .limit(limit)
            .offset(offset)
        )
    ).all()
    count = int(await session.scalar(count_stmt) or 0)
    return MacComputeLeaseOutcomePage(
        items=[_lease_outcome_to_row(r) for r in rows],
        count=count,
        limit=limit,
        offset=offset,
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
        vm_nodes = [n for n in items if n.status == "active" and n.tier2_eligible]
        out.append(
            MacComputeHotkeyWeightRow(
                owner_hotkey=hk,
                node_count=len(items),
                tier2_node_count=sum(
                    1 for n in items if n.status == "active" and n.tier2_eligible
                ),
                total_vm_slots=sum(n.max_vm_slots for n in vm_nodes),
                available_vm_slots=sum(n.available_vm_slots for n in vm_nodes),
                total_metal_gflops=round(sum(n.metal_gflops for n in vm_nodes), 2),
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
    ts = _as_utc(as_of or datetime.now(UTC))
    settings, _ = await load_settings(session)
    fleet = await score_fleet(session, settings=settings, now=ts)
    rows = [node_to_row(n, settings=settings, fleet=fleet, now=ts) for n in fleet.nodes]
    rows.sort(key=lambda r: (-r.shadow_weight_bps, -r.shadow_score, r.node_id))
    hotkeys = _aggregate_hotkeys(rows)
    live_active = live_emissions_active(settings.mode)
    active_nodes = [n for n in rows if n.status == "active"]
    vm_nodes = [n for n in active_nodes if n.tier2_eligible]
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
        scoring_params=settings.scoring_params,
        as_of=ts,
        total_nodes=len(rows),
        active_tier2_nodes=len(active_tier2),
        total_vm_slots=sum(n.max_vm_slots for n in vm_nodes),
        available_vm_slots=sum(n.available_vm_slots for n in vm_nodes),
        total_metal_gflops=round(sum(n.metal_gflops for n in vm_nodes), 2),
        nodes=rows[:limit],
        hotkeys=hotkeys[:limit],
    )


async def build_status(
    session: AsyncSession,
    *,
    as_of: datetime | None = None,
) -> MacComputeStatusResponse:
    ts = _as_utc(as_of or datetime.now(UTC))
    settings, settings_row = await load_settings(session)
    fleet = await score_fleet(session, settings=settings, now=ts)
    rows = [node_to_row(n, settings=settings, fleet=fleet, now=ts) for n in fleet.nodes]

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
    total_lease_outcomes = int(
        await session.scalar(select(func.count()).select_from(MacComputeLeaseOutcome))
        or 0
    )
    total_lease_node_lost = int(
        await session.scalar(
            select(func.count())
            .select_from(MacComputeLeaseOutcome)
            .where(MacComputeLeaseOutcome.outcome == "lease_node_lost")
        )
        or 0
    )

    live_active = live_emissions_active(settings.mode)
    active_nodes = [n for n in rows if n.status == "active"]
    vm_nodes = [n for n in active_nodes if n.tier2_eligible]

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
        scoring_params=settings.scoring_params,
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
        total_vm_slots=sum(n.max_vm_slots for n in vm_nodes),
        available_vm_slots=sum(n.available_vm_slots for n in vm_nodes),
        total_metal_gflops=round(sum(n.metal_gflops for n in vm_nodes), 2),
        total_probe_receipts=total_probes,
        passed_probe_receipts=passed_probes,
        total_lease_outcomes=total_lease_outcomes,
        total_lease_node_lost=total_lease_node_lost,
        total_shadow_weight_bps=sum(n.shadow_weight_bps for n in rows),
        total_live_weight_bps=sum(n.live_weight_bps for n in rows),
    )


async def get_node(
    session: AsyncSession,
    node_id: str,
) -> MacComputeNodeRow:
    settings, _ = await load_settings(session)
    node = await session.get(MacComputeNode, node_id)
    if node is None:
        raise HTTPException(status_code=404, detail="Mac Compute node not found")
    ts = datetime.now(UTC)
    fleet = await score_fleet(session, settings=settings, now=ts)
    return node_to_row(node, settings=settings, fleet=fleet, now=ts)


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
    ts = datetime.now(UTC)
    if status is not None:
        # "offline" is derived, so both it and "active" also test the heartbeat.
        reporting = func.coalesce(
            MacComputeNode.last_heartbeat_at
            >= ts - timedelta(seconds=NODE_OFFLINE_AFTER_SECONDS),
            False,
        )
        stored = "active" if status == "offline" else status
        conditions = [MacComputeNode.status == stored]
        if status == "active":
            conditions.append(reporting)
        elif status == "offline":
            conditions.append(~reporting)
        stmt = stmt.where(*conditions)
        count_stmt = count_stmt.where(*conditions)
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
    fleet = await score_fleet(session, settings=settings, now=ts)
    return MacComputeNodePage(
        items=[node_to_row(n, settings=settings, fleet=fleet, now=ts) for n in rows],
        count=count,
        limit=limit,
        offset=offset,
    )
