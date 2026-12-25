"""Privacy and bounds for optional fleet-health reporting."""

from __future__ import annotations

import os
from collections.abc import Callable
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from ditto_screener.heartbeat import (
    DockerHealth,
    FleetRelease,
    ScreenerHeartbeatRequest,
    SystemMetricsCollector,
    collect_fleet_release,
    collect_host_specs,
    probe_docker_health,
)

_HOTKEY = "5GrwvaEF5zXb26Fz9rcQpDWS57CtERHpNehXCPcNoHGKutQY"
_AGENT = "550e8400-e29b-41d4-a716-446655440000"


@pytest.mark.parametrize(
    "overrides",
    [
        {"progress": {"stage": "docker_layer", "started_at": 100}},
        {"progress": {"stage": "building", "started_at": 121}},
        {"protocol_version": 1, "progress": {"stage": "building", "started_at": 100}},
        {"state": "polling", "progress": {"stage": "building", "started_at": 100}},
        {"active_agent_id": None, "progress": {"stage": "building", "started_at": 100}},
        {"timestamp": 21602, "progress": {"stage": "building", "started_at": 1}},
    ],
)
def test_progress_rejects_invalid_or_unbounded_fields(overrides: dict) -> None:
    payload = {
        "screener_hotkey": _HOTKEY,
        "software_version": "0.2.0",
        "protocol_version": 2,
        "policy_version": 6,
        "state": "screening",
        "active_agent_id": _AGENT,
        "progress": {"stage": "building", "started_at": 100},
        "timestamp": 120,
        "signature": "ab" * 64,
    }
    payload.update(overrides)
    with pytest.raises(ValidationError):
        ScreenerHeartbeatRequest.model_validate(payload)


def test_collector_rounds_and_caches_without_identifying_metadata() -> None:
    times = iter((10.0, 20.0, 200.0))
    collector = SystemMetricsCollector(
        monotonic=lambda: next(times),
        wall_clock=lambda: 123.0,
        cpu_percent=lambda: 12.6,
        virtual_memory=lambda: SimpleNamespace(percent=41.9),
        disk_usage=lambda _path: SimpleNamespace(percent=57.4),
        docker_probe=lambda: DockerHealth(
            status="healthy", running_containers=4, unhealthy_containers=0
        ),
    )
    first = collector.collect()
    assert collector.collect() is first
    refreshed = collector.collect()
    assert (first.cpu_percent, first.memory_percent, first.disk_percent) == (
        15,
        40,
        55,
    )
    assert refreshed.model_dump() == first.model_dump()
    assert set(first.model_dump()) == {
        "collected_at",
        "cpu_percent",
        "memory_percent",
        "disk_percent",
        "docker",
    }


def test_docker_probe_preserves_only_rootless_socket_selector(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    observed: dict[str, object] = {}

    def fake_run(*_args: object, **kwargs: object) -> SimpleNamespace:
        observed.update(kwargs)
        return SimpleNamespace(returncode=0, stdout="Up 5 minutes\n", stderr="")

    monkeypatch.delenv("SCREENER_DOCKER_HOST", raising=False)
    monkeypatch.setenv("DOCKER_HOST", "unix:///run/ditto-screener-docker/docker.sock")
    monkeypatch.setenv("SCREENER_API_TOKEN", "must-not-reach-docker-cli")
    monkeypatch.setattr("ditto_screener.heartbeat.subprocess.run", fake_run)

    health = probe_docker_health()

    assert health.status == "healthy"
    assert health.running_containers == 1
    assert observed["env"] == {
        "PATH": os.environ.get("PATH", ""),
        "DOCKER_HOST": "unix:///run/ditto-screener-docker/docker.sock",
    }


@pytest.mark.parametrize(
    ("returncode", "stdout", "stderr"),
    [
        (
            1,
            "",
            'template: :1:7: executing "" at <.SecurityOptions>: '
            "reflect: indirection through nil pointer to embedded struct field Info",
        ),
        (0, '["name=seccomp,profile=builtin","name=cgroupns"]', ""),
        (0, "not-json", ""),
    ],
)
def test_rootless_docker_probe_fails_closed_until_rootless_info_succeeds(
    monkeypatch: pytest.MonkeyPatch,
    returncode: int,
    stdout: str,
    stderr: str,
) -> None:
    calls: list[tuple[list[str], dict[str, str]]] = []

    def fake_run(args: list[str], **kwargs: object) -> SimpleNamespace:
        calls.append((list(args), dict(kwargs["env"])))  # type: ignore[arg-type]
        return SimpleNamespace(returncode=returncode, stdout=stdout, stderr=stderr)

    monkeypatch.delenv("DOCKER_HOST", raising=False)
    monkeypatch.delenv("SCREENER_DOCKER_HOST", raising=False)
    monkeypatch.setattr("ditto_screener.heartbeat.subprocess.run", fake_run)

    health = probe_docker_health(
        docker_host="unix:///run/ditto-screener-docker/docker.sock",
        require_rootless=True,
    )

    assert health == DockerHealth(
        status="unavailable", running_containers=0, unhealthy_containers=0
    )
    assert len(calls) == 1
    assert calls[0][0] == ["docker", "info", "--format", "{{json .SecurityOptions}}"]
    assert calls[0][1] == {
        "PATH": os.environ.get("PATH", ""),
        "DOCKER_HOST": "unix:///run/ditto-screener-docker/docker.sock",
    }


def test_rootless_docker_probe_reports_healthy_once_rootless_daemon_is_up(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[list[str]] = []

    def fake_run(args: list[str], **_kwargs: object) -> SimpleNamespace:
        calls.append(list(args))
        if args[1] == "info":
            return SimpleNamespace(
                returncode=0,
                stdout='["name=seccomp,profile=builtin","name=rootless"]',
                stderr="",
            )
        return SimpleNamespace(returncode=0, stdout="Up 2 seconds\n", stderr="")

    monkeypatch.setattr("ditto_screener.heartbeat.subprocess.run", fake_run)

    health = probe_docker_health(
        docker_host="unix:///run/ditto-screener-docker/docker.sock",
        require_rootless=True,
    )

    assert health == DockerHealth(
        status="healthy", running_containers=1, unhealthy_containers=0
    )
    assert [call[:2] for call in calls] == [
        ["docker", "info"],
        ["docker", "container"],
    ]


def test_v4_requires_bounded_review_settings_status() -> None:
    payload = {
        "screener_hotkey": _HOTKEY,
        "software_version": "0.14.1",
        "protocol_version": 4,
        "policy_version": 9,
        "state": "polling",
        "instance_id": "ditto-screener-prod",
        "timestamp": 120,
        "signature": "ab" * 64,
        "review_settings": {
            "revision": 42,
            "scope": "ditto-screener-prod",
            "mode": "shadow",
            "checksum": "cd" * 32,
            "source": "platform",
        },
    }
    assert ScreenerHeartbeatRequest.model_validate(payload).review_settings is not None
    del payload["review_settings"]
    with pytest.raises(ValidationError, match="requires review settings"):
        ScreenerHeartbeatRequest.model_validate(payload)


_V6_REVIEW_SETTINGS = {
    "revision": 43,
    "scope": "*",
    "mode": "enforce",
    "checksum": "cd" * 32,
    "source": "platform",
    "policy_manifest_profile": "l1_l2",
    "policy_manifest_rotation_id": "policy-v11-l1-l2",
    "policy_manifest_digest": "ef" * 32,
}


def _cpu_counter(
    logical_cpus: int, physical_cores: int | None = None
) -> Callable[..., int | None]:
    """Stand in for ``psutil.cpu_count``, which selects on a ``logical`` kwarg."""

    def count(logical: bool = True) -> int | None:
        return logical_cpus if logical else physical_cores

    return count


def _v6_payload(**overrides: object) -> dict[str, object]:
    payload: dict[str, object] = {
        "screener_hotkey": _HOTKEY,
        "software_version": "0.16.0",
        "protocol_version": 6,
        "policy_version": 11,
        "state": "polling",
        "instance_id": "ditto-screener-prod",
        "timestamp": 120,
        "signature": "ab" * 64,
        "review_settings": dict(_V6_REVIEW_SETTINGS),
        "host_specs": {
            "cpu_count": 16,
            "cpu_physical_cores": 8,
            "memory_total_mib": 64000,
            "disk_total_gib": 500,
            "architecture": "x86_64",
        },
    }
    payload.update(overrides)
    return payload


def test_v6_requires_the_host_specs_it_announces() -> None:
    assert ScreenerHeartbeatRequest.model_validate(_v6_payload()).host_specs is not None
    payload = _v6_payload()
    del payload["host_specs"]
    with pytest.raises(ValidationError, match="requires host specs"):
        ScreenerHeartbeatRequest.model_validate(payload)


def test_host_specs_are_refused_below_v6() -> None:
    with pytest.raises(ValidationError, match="require heartbeat protocol v6"):
        ScreenerHeartbeatRequest.model_validate(_v6_payload(protocol_version=5))


@pytest.mark.parametrize(
    "override",
    [
        {"cpu_count": 0},
        {"cpu_count": 2048},
        {"memory_total_mib": 0},
        {"disk_total_gib": 0},
        {"architecture": "x86_64:with:delimiters"},
        {"architecture": "x86_64,with,commas"},
        {"architecture": ""},
        # Physical cores above logical CPUs cannot describe a real host, and
        # would let two different machines share one signing token.
        {"cpu_count": 4, "cpu_physical_cores": 8},
    ],
)
def test_host_specs_reject_unrepresentable_hardware(override: dict) -> None:
    specs = {
        "cpu_count": 16,
        "cpu_physical_cores": 8,
        "memory_total_mib": 64000,
        "disk_total_gib": 500,
        "architecture": "x86_64",
    }
    specs.update(override)
    with pytest.raises(ValidationError):
        ScreenerHeartbeatRequest.model_validate(_v6_payload(host_specs=specs))


def test_unreadable_hardware_never_costs_a_heartbeat() -> None:
    def explode() -> object:
        raise OSError("/proc is not readable in this sandbox")

    assert (
        collect_host_specs(
            cpu_count=_cpu_counter(4),
            virtual_memory=explode,
            disk_usage=lambda _path: SimpleNamespace(total=80 * 1024**3),
            machine=lambda: "x86_64",
        )
        is None
    )


def _v7_payload(**overrides: object) -> dict[str, object]:
    payload = _v6_payload(protocol_version=7)
    payload["release"] = {
        "builtin_policy_version": 12,
        "revision": "c393bc10488ee0b203d08e6d29df877d508f25d9",
        "version": "0.230.0",
        "activated_at": 1788717939,
    }
    payload.update(overrides)
    return payload


def test_v7_requires_the_fleet_release_it_announces() -> None:
    request = ScreenerHeartbeatRequest.model_validate(_v7_payload())
    assert request.release is not None
    assert request.release.builtin_policy_version == 12
    assert request.release.revision == "c393bc10488ee0b203d08e6d29df877d508f25d9"
    payload = _v7_payload()
    del payload["release"]
    with pytest.raises(ValidationError, match="requires the fleet release"):
        ScreenerHeartbeatRequest.model_validate(payload)


def test_fleet_release_is_refused_below_v7() -> None:
    with pytest.raises(ValidationError, match="requires heartbeat protocol v7"):
        ScreenerHeartbeatRequest.model_validate(_v7_payload(protocol_version=6))


def test_collect_fleet_release_reads_the_updater_env(tmp_path) -> None:
    env = tmp_path / "release.env"
    env.write_text(
        "SCREENER_FLEET_BUILDER_IMAGE=example@sha256:abc\n"
        "SCREENER_FLEET_REVISION=c393bc10488ee0b203d08e6d29df877d508f25d9\n"
        "SCREENER_FLEET_VERSION=0.230.0\n"
        "SCREENER_FLEET_ACTIVATED_AT=1788717939\n"
    )
    release = collect_fleet_release(
        builtin_policy_version=12, release_env_file=str(env)
    )
    assert release.builtin_policy_version == 12
    assert release.revision == "c393bc10488ee0b203d08e6d29df877d508f25d9"
    assert release.version == "0.230.0"
    assert release.activated_at == 1788717939


def test_collect_fleet_release_falls_back_to_the_release_path(tmp_path) -> None:
    module = (
        "/opt/ditto/screener-fleet/releases/"
        "c393bc10488ee0b203d08e6d29df877d508f25d9/src/workers/screener/"
        "ditto_screener/heartbeat.py"
    )
    release = collect_fleet_release(
        builtin_policy_version=12,
        release_env_file=str(tmp_path / "missing.env"),
        module_path=module,
    )
    assert release.revision == "c393bc10488ee0b203d08e6d29df877d508f25d9"
    assert release.version is None
    assert release.activated_at is None


def test_collect_fleet_release_never_fails_the_heartbeat(tmp_path) -> None:
    env = tmp_path / "release.env"
    env.write_text("SCREENER_FLEET_REVISION=not-a-sha\nSCREENER_FLEET_VERSION=???\n")
    release = collect_fleet_release(
        builtin_policy_version=12,
        release_env_file=str(env),
        module_path="/srv/ditto/ditto_screener/heartbeat.py",
    )
    assert release == FleetRelease(builtin_policy_version=12, source_fixture_v1=True)


def test_heartbeat_nonce_is_optional_and_accepts_uuid() -> None:
    from uuid import UUID, uuid4

    legacy = ScreenerHeartbeatRequest.model_validate(_v7_payload())
    assert legacy.nonce is None

    nonce = uuid4()
    with_nonce = ScreenerHeartbeatRequest.model_validate(_v7_payload(nonce=str(nonce)))
    assert with_nonce.nonce == nonce
    assert isinstance(with_nonce.nonce, UUID)
