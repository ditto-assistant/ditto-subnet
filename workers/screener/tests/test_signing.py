"""Tests for screener verdict signing (message format + delegation)."""

from __future__ import annotations

from uuid import UUID

import pytest

from ditto_screener.heartbeat import (
    DockerHealth,
    HostSpecs,
    ReviewSettingsStatus,
    ScreenerProgress,
    SystemMetrics,
)
from ditto_screener.signing import (
    heartbeat_signing_message,
)

_HOTKEY = "5GrwvaEF5zXb26Fz9rcQpDWS57CtERHpNehXCPcNoHGKutQY"
_AGENT = UUID("550e8400-e29b-41d4-a716-446655440000")
_ATTEMPT = UUID("776a3bb8-5847-40db-b2af-42f93f20233c")


class _FakeKeypair:
    """Records what it was asked to sign; returns deterministic bytes."""

    def __init__(self) -> None:
        self.signed: bytes | None = None

    def sign(self, message: bytes) -> bytes:
        self.signed = message
        return b"\xab" * 64


def test_heartbeat_signature_binds_allowlisted_coarse_metrics() -> None:
    metrics = SystemMetrics(
        collected_at=123,
        cpu_percent=15,
        memory_percent=40,
        disk_percent=55,
        docker=DockerHealth(
            status="healthy", running_containers=3, unhealthy_containers=0
        ),
    )
    assert (
        heartbeat_signing_message(
            screener_hotkey=_HOTKEY,
            software_version="0.1.0",
            protocol_version=1,
            policy_version=6,
            state="screening",
            active_agent_id=_AGENT,
            system_metrics=metrics,
            timestamp=456,
        )
        == (
            "ditto-screener-heartbeat:v1:"
            f"{_HOTKEY}:0.1.0:1:6:screening:{_AGENT}:"
            "123,15,40,55,healthy,3,0:456"
        ).encode()
    )


@pytest.mark.parametrize(
    "stage",
    [
        "preparing",
        "downloading",
        "validating",
        "building",
        "starting",
        "health_check",
        "submitting",
    ],
)
def test_v2_heartbeat_signature_binds_each_stage_and_job_start(stage: str) -> None:
    progress = ScreenerProgress(stage=stage, started_at=400)
    assert (
        heartbeat_signing_message(
            screener_hotkey=_HOTKEY,
            software_version="0.2.0",
            protocol_version=2,
            policy_version=6,
            state="screening",
            active_agent_id=_AGENT,
            progress=progress,
            system_metrics=None,
            timestamp=456,
        )
        == (
            "ditto-screener-heartbeat:v2:"
            f"{_HOTKEY}:0.2.0:2:6:screening:{_AGENT}:{stage},400:-:456"
        ).encode()
    )


def test_v4_heartbeat_binds_applied_review_settings() -> None:
    review = ReviewSettingsStatus(
        revision=42,
        scope="ditto-screener-prod",
        mode="shadow",
        checksum="ab" * 32,
        source="platform",
    )
    assert (
        heartbeat_signing_message(
            screener_hotkey=_HOTKEY,
            software_version="0.14.1",
            protocol_version=4,
            policy_version=9,
            state="polling",
            active_agent_id=None,
            instance_id="ditto-screener-prod",
            progress=None,
            system_metrics=None,
            review_settings=review,
            timestamp=456,
        )
        == (
            "ditto-screener-heartbeat:v4:"
            f"{_HOTKEY}:0.14.1:4:9:polling::ditto-screener-prod:-:-:"
            f"42,ditto-screener-prod,shadow,{'ab' * 32},platform:456"
        ).encode()
    )


def _v5_review_settings() -> ReviewSettingsStatus:
    return ReviewSettingsStatus(
        revision=43,
        scope="*",
        mode="enforce",
        checksum="ab" * 32,
        source="platform",
        policy_manifest_profile="l1_l2",
        policy_manifest_rotation_id="incident-2026-08-27",
        policy_manifest_digest="cd" * 32,
    )


def test_v6_refuses_to_sign_without_the_specs_it_promises() -> None:
    with pytest.raises(ValueError, match="requires host specs"):
        heartbeat_signing_message(
            screener_hotkey=_HOTKEY,
            software_version="0.16.0",
            protocol_version=6,
            policy_version=11,
            state="polling",
            active_agent_id=None,
            instance_id="ditto-screener-prod",
            progress=None,
            system_metrics=None,
            review_settings=_v5_review_settings(),
            host_specs=None,
            timestamp=456,
        )


def test_v7_refuses_to_sign_without_the_release_it_promises() -> None:
    with pytest.raises(ValueError, match="requires the fleet release"):
        heartbeat_signing_message(
            screener_hotkey=_HOTKEY,
            software_version="0.21.2",
            protocol_version=7,
            policy_version=12,
            state="polling",
            active_agent_id=None,
            instance_id="ditto-screener-dev",
            progress=None,
            system_metrics=None,
            review_settings=_v5_review_settings(),
            host_specs=HostSpecs(
                cpu_count=4,
                memory_total_mib=8000,
                disk_total_gib=80,
                architecture="aarch64",
            ),
            release=None,
            timestamp=456,
        )
