"""The validator's self-imposed host-resource ceilings.

These pin the arithmetic and the config envelope. The behavioural half -- that a
constrained worker declines to claim while still heartbeating -- lives in
``test_worker.py`` next to the sweep it changes.
"""

from __future__ import annotations

import pytest

from ditto.api_models.system_health import DockerHealth, SystemMetrics
from ditto.validator.errors import ValidatorConfigError
from ditto.validator.resource_gate import (
    DEFAULT_RESOURCE_CEILINGS,
    ResourceCeilings,
    check_resource_ceilings_config,
    parse_resource_ceilings_from_env,
)

_DOCKER = DockerHealth(status="healthy", running_containers=1, unhealthy_containers=0)


def _metrics(*, cpu: int = 0, memory: int = 0, disk: int = 0) -> SystemMetrics:
    return SystemMetrics(
        collected_at=1_700_000_000,
        cpu_percent=cpu,
        memory_percent=memory,
        disk_percent=disk,
        docker=_DOCKER,
    )


class TestExceeded:
    def test_describe_names_the_reading_and_the_ceiling(self) -> None:
        assert (
            DEFAULT_RESOURCE_CEILINGS.describe(_metrics(disk=95)) == "disk 95% >= 95%"
        )
        assert (
            DEFAULT_RESOURCE_CEILINGS.describe(_metrics(disk=45))
            == "within every configured ceiling"
        )
        assert DEFAULT_RESOURCE_CEILINGS.describe(None) == "no host metrics"


class TestConfigEnvelope:
    @pytest.mark.parametrize("value", [45, 101, 87, -5])
    def test_a_ceiling_that_cannot_mean_what_it_says_is_refused(
        self, value: int
    ) -> None:
        with pytest.raises(ValidatorConfigError):
            check_resource_ceilings_config(ResourceCeilings(disk_percent=value))


class TestParseFromEnv:
    def test_garbage_fails_at_boot_rather_than_silently_defaulting(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("VALIDATOR_DISK_PERCENT_CEILING", "ninety-five")

        with pytest.raises(ValidatorConfigError, match="whole percentage"):
            parse_resource_ceilings_from_env()

    def test_an_out_of_range_env_value_fails_at_boot(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("VALIDATOR_MEMORY_PERCENT_CEILING", "120")

        with pytest.raises(ValidatorConfigError):
            parse_resource_ceilings_from_env()
