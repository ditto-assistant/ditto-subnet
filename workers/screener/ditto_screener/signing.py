"""Screener hotkey loading + verdict signing.

The screener signs each verdict so the platform can verify it came from the
claimed hotkey and that the ``passed`` boolean was not flipped in transit. The
The current signature also binds the platform-issued screening attempt id, so a
verdict cannot be replayed against another lease. Never log the key.
"""

from __future__ import annotations

import os
import stat
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ditto_screener.enrollment import load_node_credential
from ditto_screener.errors import ScreenerConfigError
from ditto_screener.heartbeat import (
    FleetRelease,
    HostSpecs,
    ReviewSettingsStatus,
    ScreenerProgress,
    SystemMetrics,
    fleet_release_signing_token,
    host_specs_signing_token,
    review_settings_signing_token,
    screener_progress_signing_token,
    system_metrics_signing_token,
)
from ditto_screening_protocol import (
    SCREENING_POLICY_VERSION,
    ScreenResultOutcome,
    completion_receipt_signing_message,
    router_source_screen_signing_message,
    verdict_signing_message,
)

if TYPE_CHECKING:
    from uuid import UUID

    from ditto_screener.config import ScreenerConfig
    from ditto_screening_protocol import (
        AdjudicationCompletionReceipt,
        RouterSourceScreenEvidence,
    )


def sign_completion_receipt(
    keypair: Any,
    *,
    screener_hotkey: str,
    agent_id: UUID,
    attempt_id: UUID,
    artifact_sha256: str,
    adjudication_digest: str,
    receipt: AdjudicationCompletionReceipt,
) -> str:
    """Sign successful L4 telemetry independently of the stable verdict wire."""
    return keypair.sign(
        completion_receipt_signing_message(
            screener_hotkey=screener_hotkey,
            agent_id=agent_id,
            attempt_id=attempt_id,
            artifact_sha256=artifact_sha256,
            adjudication_digest=adjudication_digest,
            receipt=receipt,
        )
    ).hex()


def _read_private_mnemonic_file(path: str | Path) -> str:
    """Read a signing mnemonic from a private regular file without logging it."""
    target = Path(path)
    try:
        st = os.lstat(target)
    except OSError as error:
        raise ScreenerConfigError("screener mnemonic file could not be read") from error
    if not stat.S_ISREG(st.st_mode):
        raise ScreenerConfigError("screener mnemonic file must be a regular file")
    if os.name == "posix" and (stat.S_IMODE(st.st_mode) & 0o077) != 0:
        raise ScreenerConfigError(
            "screener mnemonic file must not be accessible by group or others "
            "(expected mode 0600 or stricter)"
        )
    try:
        mnemonic = target.read_text(encoding="utf-8").strip()
    except OSError as error:
        raise ScreenerConfigError("screener mnemonic file could not be read") from error
    if not mnemonic:
        raise ScreenerConfigError("screener mnemonic file is empty")
    return mnemonic


def load_screener_keypair(config: ScreenerConfig) -> Any:
    """Load the signing keypair and assert it matches ``config.screener_hotkey``.

    Resolution order (never copies secrets into ``os.environ`` or logs):
    1. ``config.screener_mnemonic_file`` (mode-0600 file on POSIX)
    2. ``config.node_credential_file`` (mode-0600 enrolled node credential JSON)
    3. ``config.wallet_name`` + ``config.wallet_hotkey`` (bittensor host wallet)
    4. ``config.screener_mnemonic`` (deprecated legacy env var)

    Raises if no source is usable or the loaded ss58 does not match the
    configured hotkey (guards against signing verdicts with the wrong key).
    """
    import bittensor

    keypair: Any
    if config.screener_mnemonic_file:
        mnemonic = _read_private_mnemonic_file(config.screener_mnemonic_file)
        keypair = bittensor.Keypair.create_from_mnemonic(mnemonic)
    elif config.node_credential_file:
        credential = load_node_credential(config.node_credential_file)
        keypair = bittensor.Keypair.create_from_mnemonic(credential.mnemonic)
    elif config.wallet_name and config.wallet_hotkey:
        wallet = bittensor.Wallet(name=config.wallet_name, hotkey=config.wallet_hotkey)
        keypair = wallet.hotkey
    elif config.screener_mnemonic:
        keypair = bittensor.Keypair.create_from_mnemonic(config.screener_mnemonic)
    else:  # pragma: no cover - guarded earlier by config parsing
        raise ScreenerConfigError("no signing key source configured")

    if keypair.ss58_address != config.screener_hotkey:
        raise ScreenerConfigError(
            "loaded signing key ss58 does not match SCREENER_HOTKEY "
            f"({keypair.ss58_address} != {config.screener_hotkey})"
        )
    return keypair


def sign_verdict(
    keypair: Any,
    *,
    screener_hotkey: str,
    agent_id: UUID,
    passed: bool,
    policy_version: int = SCREENING_POLICY_VERSION,
    attempt_id: UUID | None = None,
    outcome: ScreenResultOutcome | None = None,
    manifest_digest: str | None = None,
    finding_digest: str | None = None,
    review_audit_digest: str | None = None,
    adjudication_digest: str | None = None,
    review_notes_digest: str | None = None,
    deferred_source_review: bool = False,
    policy_only: bool = False,
    review_settings_revision: int | None = None,
    review_settings_instance_id: str | None = None,
    review_settings_scope: str | None = None,
    review_settings_checksum: str | None = None,
    reason_code: str | None = None,
    private_failure_detail: str | None = None,
    private_failure_log_tail: str | None = None,
    image_sha256: str | None = None,
    image_size_bytes: int | None = None,
    image_id: str | None = None,
    image_ref: str | None = None,
    image_upload_id: UUID | None = None,
) -> str:
    """Return the hex sr25519 signature over the canonical verdict payload."""
    message = verdict_signing_message(
        screener_hotkey=screener_hotkey,
        agent_id=agent_id,
        passed=passed,
        policy_version=policy_version,
        attempt_id=attempt_id,
        outcome=outcome,
        manifest_digest=manifest_digest,
        finding_digest=finding_digest,
        review_audit_digest=review_audit_digest,
        adjudication_digest=adjudication_digest,
        review_notes_digest=review_notes_digest,
        deferred_source_review=deferred_source_review,
        policy_only=policy_only,
        review_settings_revision=review_settings_revision,
        review_settings_instance_id=review_settings_instance_id,
        review_settings_scope=review_settings_scope,
        review_settings_checksum=review_settings_checksum,
        reason_code=reason_code,
        private_failure_detail=private_failure_detail,
        private_failure_log_tail=private_failure_log_tail,
        image_sha256=image_sha256,
        image_size_bytes=image_size_bytes,
        image_id=image_id,
        image_ref=image_ref,
        image_upload_id=image_upload_id,
    )
    signature: bytes = keypair.sign(message)
    return signature.hex()


def sign_router_source_screen(
    keypair: Any,
    *,
    screener_hotkey: str,
    evidence: RouterSourceScreenEvidence,
) -> str:
    """Return the hex sr25519 signature over one router source-screen result.

    Binds the screener's hotkey to the canonical, content-addressed evidence so
    the shadow router-track ledger can attribute the screen without trusting the
    transport. The evidence carries only digests (never task text or held-out
    identities), and the message never contains the key.
    """
    message = router_source_screen_signing_message(
        screener_hotkey=screener_hotkey, evidence=evidence
    )
    signature: bytes = keypair.sign(message)
    return signature.hex()


def heartbeat_signing_message(
    *,
    screener_hotkey: str,
    software_version: str,
    protocol_version: int,
    policy_version: int,
    state: str,
    active_agent_id: UUID | None,
    instance_id: str | None = None,
    progress: ScreenerProgress | None = None,
    system_metrics: SystemMetrics | None,
    review_settings: ReviewSettingsStatus | None = None,
    host_specs: HostSpecs | None = None,
    release: FleetRelease | None = None,
    timestamp: int,
    nonce: UUID | None = None,
) -> bytes:
    """Build the versioned heartbeat payload mirrored by the platform."""
    base = _heartbeat_signing_message_base(
        screener_hotkey=screener_hotkey,
        software_version=software_version,
        protocol_version=protocol_version,
        policy_version=policy_version,
        state=state,
        active_agent_id=active_agent_id,
        instance_id=instance_id,
        progress=progress,
        system_metrics=system_metrics,
        review_settings=review_settings,
        host_specs=host_specs,
        release=release,
        timestamp=timestamp,
    )
    if nonce is not None:
        return base + f":nonce={nonce}".encode()
    return base


def _heartbeat_signing_message_base(
    *,
    screener_hotkey: str,
    software_version: str,
    protocol_version: int,
    policy_version: int,
    state: str,
    active_agent_id: UUID | None,
    instance_id: str | None = None,
    progress: ScreenerProgress | None = None,
    system_metrics: SystemMetrics | None,
    review_settings: ReviewSettingsStatus | None = None,
    host_specs: HostSpecs | None = None,
    release: FleetRelease | None = None,
    timestamp: int,
) -> bytes:
    if protocol_version == 1:
        if progress is not None:
            raise ValueError("heartbeat protocol v1 cannot sign progress")
        return (
            "ditto-screener-heartbeat:v1:"
            f"{screener_hotkey}:{software_version}:{protocol_version}:{policy_version}:"
            f"{state}:{active_agent_id or ''}:"
            f"{system_metrics_signing_token(system_metrics)}:{timestamp}"
        ).encode()
    if protocol_version >= 4:
        if not instance_id or review_settings is None:
            raise ValueError(
                "heartbeat protocol v4 requires instance_id and review settings"
            )
        if protocol_version >= 6 and host_specs is None:
            raise ValueError("heartbeat protocol v6 requires host specs")
        if protocol_version >= 7 and release is None:
            raise ValueError("heartbeat protocol v7 requires the fleet release")
        review_settings_token = review_settings_signing_token(
            review_settings, protocol_version=protocol_version
        )
        # v5 and v6 extend the v4 field list rather than opening a new prefix:
        # protocol_version is itself signed, so appending a field can never make
        # an older message re-read as a newer one.
        fields = [
            screener_hotkey,
            software_version,
            str(protocol_version),
            str(policy_version),
            state,
            str(active_agent_id or ""),
            instance_id,
            screener_progress_signing_token(progress),
            system_metrics_signing_token(system_metrics),
            review_settings_token,
        ]
        if protocol_version >= 6:
            fields.append(host_specs_signing_token(host_specs))
        if protocol_version >= 7:
            fields.append(
                fleet_release_signing_token(release, protocol_version=protocol_version)
            )
        fields.append(str(timestamp))
        return ("ditto-screener-heartbeat:v4:" + ":".join(fields)).encode()
    if protocol_version >= 3:
        # v3 adds the per-instance identity so the fleet's shared hotkey no
        # longer collapses every worker into one heartbeat row. instance_id is
        # signed to keep it non-spoofable; it never contains ':' (the field
        # delimiter) — see ScreenerHeartbeatRequest's pattern.
        if not instance_id:
            raise ValueError("heartbeat protocol v3 requires an instance_id")
        return (
            "ditto-screener-heartbeat:v3:"
            f"{screener_hotkey}:{software_version}:{protocol_version}:{policy_version}:"
            f"{state}:{active_agent_id or ''}:{instance_id}:"
            f"{screener_progress_signing_token(progress)}:"
            f"{system_metrics_signing_token(system_metrics)}:{timestamp}"
        ).encode()
    return (
        "ditto-screener-heartbeat:v2:"
        f"{screener_hotkey}:{software_version}:{protocol_version}:{policy_version}:"
        f"{state}:{active_agent_id or ''}:"
        f"{screener_progress_signing_token(progress)}:"
        f"{system_metrics_signing_token(system_metrics)}:{timestamp}"
    ).encode()


def sign_heartbeat(
    keypair: Any,
    *,
    screener_hotkey: str,
    software_version: str,
    protocol_version: int,
    policy_version: int,
    state: str,
    active_agent_id: UUID | None,
    instance_id: str | None = None,
    progress: ScreenerProgress | None = None,
    system_metrics: SystemMetrics | None,
    review_settings: ReviewSettingsStatus | None = None,
    host_specs: HostSpecs | None = None,
    release: FleetRelease | None = None,
    timestamp: int,
    nonce: UUID | None = None,
) -> str:
    message = heartbeat_signing_message(
        screener_hotkey=screener_hotkey,
        software_version=software_version,
        protocol_version=protocol_version,
        policy_version=policy_version,
        state=state,
        active_agent_id=active_agent_id,
        instance_id=instance_id,
        progress=progress,
        system_metrics=system_metrics,
        review_settings=review_settings,
        host_specs=host_specs,
        release=release,
        timestamp=timestamp,
        nonce=nonce,
    )
    signature: bytes = keypair.sign(message)
    return signature.hex()
