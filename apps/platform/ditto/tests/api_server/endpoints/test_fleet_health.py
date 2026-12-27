"""Classification and privacy tests for public fleet-health reporting."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest

from ditto.api_models.public import PublicSystemMetrics
from ditto.api_models.validator_slot_settings import ValidatorSlotSettings
from ditto.api_server.endpoints.public import (
    _BENCHMARK_STALL_AFTER,
    _benchmark_stalled,
    _fleet_classification,
    _validator_heartbeats_response,
)
from ditto.api_server.validator_slot_settings import (
    DEFAULT_SETTINGS as SLOT_SETTINGS_DEFAULT,
)
from ditto.db.queries.heartbeats import ActiveValidatorAssignment
from ditto.db.queries.orphaned_leases import OrphanedLease
from ditto.db.queries.validator_run_health import ValidatorRunHealthRow

# Real hotkeys from the 2026-07-27 eviction incident: the wire model pins
# validator hotkeys to the SS58 shape, so a placeholder will not serialize.
_HOTKEY = "5HmP9732JFjnut2RY9yg4Gz2qJ38vF8xFwZb5dQVPF7FsmZz"
_OTHER_HOTKEY = "5CFtzzb4vym9eysfeF9cxxp6D7gksuUVTKYNq1mchnrMs118"


@pytest.fixture
def healthy_metrics() -> PublicSystemMetrics:
    return PublicSystemMetrics(
        cpu_percent=20,
        memory_percent=40,
        disk_percent=55,
        docker_status="healthy",
        running_containers=3,
        unhealthy_containers=0,
    )


@pytest.mark.parametrize(
    ("state", "age", "metrics_kind", "expected"),
    [
        ("idle", timedelta(seconds=30), "healthy", (True, "available", "healthy")),
        ("idle", timedelta(seconds=30), "warning", (True, "available", "warning")),
        ("idle", timedelta(minutes=6), "healthy", (False, "stale", "healthy")),
        ("idle", timedelta(minutes=16), "healthy", (False, "offline", "healthy")),
        ("paused", timedelta(seconds=30), "healthy", (True, "paused", "healthy")),
        ("idle", timedelta(seconds=30), "missing", (True, "available", "unknown")),
        ("idle", timedelta(seconds=30), "partial", (True, "available", "unknown")),
    ],
)
def test_classifies_availability_without_turning_missing_metrics_into_outage(
    healthy_metrics: PublicSystemMetrics,
    state: str,
    age: timedelta,
    metrics_kind: str,
    expected: tuple[bool, str, str],
) -> None:
    now = datetime.now(UTC)
    metrics: PublicSystemMetrics | None = healthy_metrics
    if metrics_kind == "warning":
        metrics = healthy_metrics.model_copy(update={"disk_percent": 95})
    elif metrics_kind == "missing":
        metrics = None
    elif metrics_kind == "partial":
        metrics = healthy_metrics.model_copy(update={"docker_status": "unavailable"})
    assert (
        _fleet_classification(
            state=state,
            seen_at=now - age,
            now=now,
            metrics=metrics,
        )
        == expected
    )


def test_a_grant_quiet_for_the_grace_window_lets_the_stall_trip() -> None:
    now = datetime.now(UTC)
    started = now - timedelta(minutes=40)
    quiet = now - _BENCHMARK_STALL_AFTER
    assert (
        _benchmark_stalled("preparing", started, now, inference_activity_at=quiet)
        is True
    )
    assert (
        _benchmark_stalled(
            "running_benchmark", started, now, completed=3, inference_activity_at=quiet
        )
        is True
    )


class TestOrphanedSlotSerialization:
    """A slot the platform evicted while the validator kept running must never
    reconcile to a clean "idle".

    The serializer cannot derive this from its other two inputs, which is the
    whole reason it takes a third: the evicted lease is gone from
    ``assignments`` by construction, and the ingest filter drops its slot from
    the stored capacity that backs ``active_work``. Both halves therefore agree
    the slot is free while the host is still burning a benchmark's worth of CPU
    on it.
    """

    @staticmethod
    def _heartbeat_row(hotkey: str = _HOTKEY) -> SimpleNamespace:
        now = datetime.now(UTC)
        return SimpleNamespace(
            validator_hotkey=hotkey,
            software_version="0.35.2",
            protocol_version=16,
            code_digest="ab" * 32,
            state="running_benchmark",
            active_agent_id=None,
            first_seen_at=now - timedelta(days=1),
            reported_at=now - timedelta(seconds=5),
            seen_at=now - timedelta(seconds=5),
            system_metrics=None,
            capabilities=None,
            stack=None,
            stack_health=None,
            benchmark_capacity={
                "configured_slots": 2,
                "healthy_slots": ["slot-0", "slot-1"],
                "admission": "accepting",
                "active": [],
            },
            claimed_slots=[{"slot_id": "slot-0", "agent_id": str(uuid4())}],
        )

    @staticmethod
    def _orphan(state: str, *, slot_id: str = "slot-0") -> OrphanedLease:
        now = datetime.now(UTC)
        return OrphanedLease(
            audit_id=uuid4(),
            validator_hotkey=_HOTKEY,
            slot_id=slot_id,
            agent_id=uuid4(),
            agent_name="mnemox-v55",
            bench_version=7,
            state=state,  # type: ignore[arg-type]
            reason="validator_still_claims_slot",
            evicted_at=now - timedelta(minutes=23),
            orphaned_for_seconds=1380.0,
            original_deadline=now + timedelta(minutes=44),
            protocol_version=16,
        )

    def test_a_released_slot_keeps_rendering_as_idle(self) -> None:
        """``released`` is the one state with positive evidence the container is
        gone, so publishing it would put a warning on a genuinely free slot."""
        response = _validator_heartbeats_response(
            rows=[self._heartbeat_row()],
            assignments=[],
            active_work=[],
            confirmation_work=[],
            orphaned_leases=[self._orphan("released")],
            now=datetime.now(UTC),
            active_bench_version=7,
            slot_settings=SLOT_SETTINGS_DEFAULT,
        )

        [entry] = response.validators
        assert entry.orphaned_slots == []

    def test_orphans_land_on_the_validator_that_holds_them(self) -> None:
        response = _validator_heartbeats_response(
            rows=[self._heartbeat_row(), self._heartbeat_row(_OTHER_HOTKEY)],
            assignments=[],
            active_work=[],
            confirmation_work=[],
            orphaned_leases=[self._orphan("still_running")],
            now=datetime.now(UTC),
            active_bench_version=7,
            slot_settings=SLOT_SETTINGS_DEFAULT,
        )

        by_hotkey = {entry.validator_hotkey: entry for entry in response.validators}
        assert len(by_hotkey[_HOTKEY].orphaned_slots) == 1
        assert by_hotkey[_OTHER_HOTKEY].orphaned_slots == []


class TestMultiSlotStallAndRunHealthPromotion:
    @staticmethod
    def _serving_row(
        *,
        hotkey: str = _HOTKEY,
        now: datetime,
        active: list[dict[str, object]] | None = None,
        memory_total_mib: int | None = None,
    ) -> SimpleNamespace:
        return SimpleNamespace(
            validator_hotkey=hotkey,
            software_version="0.575.0",
            protocol_version=32,
            code_digest="ab" * 32,
            state="running_benchmark" if active else "idle",
            active_agent_id=None,
            first_seen_at=now - timedelta(days=1),
            reported_at=now - timedelta(seconds=5),
            seen_at=now - timedelta(seconds=5),
            system_metrics={
                "collected_at": int(now.timestamp()),
                "cpu_percent": 30,
                "memory_percent": 40,
                "disk_percent": 50,
                "docker": {
                    "status": "healthy",
                    "running_containers": 3,
                    "unhealthy_containers": 0,
                },
            },
            capabilities={
                "screened_images": True,
                "require_screened_image": True,
                "source_build_fallback": False,
                "full_stack_managed": True,
                "stack_updater": True,
                "sandbox_egress_restricted": True,
                "ticket_inference": True,
                "signed_score_quorum": True,
                "executor_isolation": "ephemeral_vm",
                "scorer_benchmarks": {
                    "status": "fresh_verified",
                    "supported_bench_versions": [8],
                    "observed_at": int(now.timestamp()),
                    "software_version": "1.0.0",
                    "source_revision": "a" * 40,
                    "source_free_screened_images": True,
                    "probe": {
                        "outcome": "served",
                        "observed_at": int(now.timestamp()),
                        "http_status": 200,
                        "last_served_at": int(now.timestamp()),
                        "consecutive_failures": 0,
                    },
                },
            },
            stack={
                "mode": "managed",
                "compose_schema": 2,
                "release_descriptor_digest": f"sha256:{'a' * 64}",
                "components": {
                    name: {
                        "image_digest": f"sha256:{'b' * 64}",
                        "provenance": "signed_descriptor",
                        **(
                            {"source_revision": "a" * 40}
                            if name == "dittobench_api"
                            else {}
                        ),
                    }
                    for name in (
                        "ditto_subnet",
                        "dittobench_api",
                        "sandbox_docker",
                        "pylon",
                    )
                },
            },
            stack_health=None,
            confirmation_progress=None,
            updater_status=None,
            weights_fold=None,
            host_specs=(
                {
                    "cpu_count": 8,
                    "memory_total_mib": memory_total_mib,
                    "disk_total_gib": 200,
                    "architecture": "x86_64",
                }
                if memory_total_mib is not None
                else None
            ),
            benchmark_capacity={
                "configured_slots": 4,
                "healthy_slots": ["slot-0", "slot-1", "slot-2", "slot-3"],
                "admission": "accepting",
                "active": active or [],
            },
            claimed_slots=[],
        )

    def test_stalled_non_zero_slot_promotes_health_to_warning(self) -> None:
        now = datetime.now(UTC)
        slot0_agent = uuid4()
        slot2_agent = uuid4()
        row = self._serving_row(
            now=now,
            active=[
                {
                    "slot_id": "slot-0",
                    "agent_id": str(slot0_agent),
                    "bench_version": 8,
                    "progress": {
                        "stage": "running_benchmark",
                        "completed": 10,
                        "total": 100,
                        "ticket_deadline": (now + timedelta(hours=2)).isoformat(),
                    },
                },
                {
                    "slot_id": "slot-2",
                    "agent_id": str(slot2_agent),
                    "bench_version": 8,
                    "progress": {
                        "stage": "starting_harness",
                        "ticket_deadline": (now + timedelta(hours=1)).isoformat(),
                    },
                },
            ],
        )
        assignments = [
            ActiveValidatorAssignment(
                ticket=SimpleNamespace(  # type: ignore[arg-type]
                    validator_hotkey=_HOTKEY,
                    slot_id="slot-0",
                    bench_version=8,
                    issued_at=now - timedelta(minutes=5),
                    deadline=now + timedelta(hours=2),
                    purpose="canonical_quorum",
                ),
                agent=SimpleNamespace(agent_id=slot0_agent, name="healthy-run"),  # type: ignore[arg-type]
            ),
            ActiveValidatorAssignment(
                ticket=SimpleNamespace(  # type: ignore[arg-type]
                    validator_hotkey=_HOTKEY,
                    slot_id="slot-2",
                    bench_version=8,
                    issued_at=now - timedelta(hours=2),
                    deadline=now + timedelta(hours=1),
                    purpose="canonical_quorum",
                ),
                agent=SimpleNamespace(agent_id=slot2_agent, name="wedged-run"),  # type: ignore[arg-type]
            ),
        ]

        response = _validator_heartbeats_response(
            rows=[row],
            assignments=assignments,
            active_work=[],
            confirmation_work=[],
            orphaned_leases=[],
            now=now,
            active_bench_version=8,
            slot_settings=SLOT_SETTINGS_DEFAULT,
        )

        [entry] = response.validators
        assert entry.active_benchmark is not None
        assert entry.active_benchmark.slot_id == "slot-0"
        assert entry.active_benchmark.stalled is False
        assert entry.health == "warning"
        assert entry.health_reasons == ["benchmark stalled (slot-2)"]

    def test_run_health_reasons_promote_health_and_preserve_critical_and_paused(
        self,
    ) -> None:
        now = datetime.now(UTC)
        flagged_row = ValidatorRunHealthRow(
            scored_runs=15,
            shared_agent_runs=10,
            median_run_seconds=1200.0,
            median_peer_run_ratio=2.04,
            dropped_leases=8,
            seed_deadline_expiries=2,
            reasons=[
                "slow_runs",
                "peer_scored_expiries",
                "seed_deadline_expiries",
            ],
        )
        clean_row = ValidatorRunHealthRow(
            scored_runs=12,
            shared_agent_runs=10,
            median_run_seconds=600.0,
            median_peer_run_ratio=1.0,
            dropped_leases=0,
            seed_deadline_expiries=0,
            reasons=[],
        )
        paused_settings = ValidatorSlotSettings(
            max_concurrent_slots=4,
            disk_percent_ceiling=90,
            paused_validator_hotkeys=[_HOTKEY],
        )
        response = _validator_heartbeats_response(
            rows=[
                self._serving_row(hotkey=_HOTKEY, now=now),
                self._serving_row(hotkey=_OTHER_HOTKEY, now=now),
            ],
            assignments=[],
            active_work=[],
            confirmation_work=[],
            orphaned_leases=[],
            now=now,
            active_bench_version=8,
            slot_settings=paused_settings,
            run_health={_HOTKEY: flagged_row, _OTHER_HOTKEY: clean_row},
        )

        assert response.run_health_window_hours == 48
        by_hotkey = {entry.validator_hotkey: entry for entry in response.validators}
        flagged = by_hotkey[_HOTKEY]
        assert flagged.issuance_paused is True
        assert flagged.health == "warning"
        assert flagged.run_health is not None
        assert flagged.run_health.drop_rate == round(8 / 23, 4)
        assert flagged.health_reasons == [
            "slow runs (2.04x peer median over 10 shared in 48h)",
            "34.8% lease drops (8/23 in 48h)",
            "2 /seed deadline stalls in 48h",
        ]
        clean = by_hotkey[_OTHER_HOTKEY]
        assert clean.health == "healthy"
        assert clean.health_reasons == []
        assert clean.run_health is not None
        assert clean.run_health.reasons == []

        # Critical health is never downgraded to warning by run_health reasons.
        critical_response = _validator_heartbeats_response(
            rows=[
                self._serving_row(hotkey=_HOTKEY, now=now, memory_total_mib=4096),
            ],
            assignments=[],
            active_work=[],
            confirmation_work=[],
            orphaned_leases=[],
            now=now,
            active_bench_version=8,
            slot_settings=SLOT_SETTINGS_DEFAULT,
            sandbox_memory_limit_mib=6144,
            run_health={_HOTKEY: flagged_row},
        )
        [critical_entry] = critical_response.validators
        assert critical_entry.health == "critical"
        assert any("lease drops" in reason for reason in critical_entry.health_reasons)
