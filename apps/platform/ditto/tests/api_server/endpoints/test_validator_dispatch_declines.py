"""Decline telemetry on the validator job-dispatch path.

Dispatch answers most polls ``204``, and until now every one of those looked
identical from outside. When the fleet went idle an operator could not tell
whether dispatch had *refused to issue* -- admission closed, the slot unhealthy,
the operator cap or the disk breaker -- or whether it had been willing and the
candidate walk simply found no eligible row. Answering that took
hand-reconstructing ``queue_candidate_predicate`` and ``retry_budget_spent`` as
raw SQL against production.

These tests pin the two things that make the counter trustworthy:

* the reasons **partition** the declines -- every ``204`` the handler can return
  is paired with exactly one recorded reason, so the label set sums to the
  decline rate rather than sampling it; and
* the reason attributed to a slot-cap refusal names the lever an operator would
  actually have to move.

Observability only. Nothing here may change a dispatch decision, so the
classifier is tested strictly downstream of :func:`_slot_cap_declines`.
"""

from __future__ import annotations

import ast
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast, get_args
from uuid import UUID

from prometheus_client import REGISTRY

import ditto.api_server.endpoints.validator as validator_endpoint
from ditto.api_models.benchmark_capacity import ActiveBenchmarkSlot, BenchmarkCapacity
from ditto.api_models.benchmark_progress import (
    BenchmarkProgress,
    BenchmarkProgressStage,
)
from ditto.api_models.validator_slot_settings import ValidatorSlotSettings
from ditto.api_server.endpoints.validator import (
    _inference_stage_cap_declines,
    _slot_cap_decline_reason,
)
from ditto.metrics import DispatchDeclineReason

_METRIC = "ditto_validator_dispatch_declined_total"


def _declines(reason: str) -> float:
    """The counter's current value, treating a never-touched label as zero."""
    return REGISTRY.get_sample_value(_METRIC, {"reason": reason}) or 0.0


class TestReasonVocabulary:
    """The label domain is closed, and covers every gate the task named."""

    def test_the_classifier_only_returns_declared_reasons(self) -> None:
        """A typo in a returned literal would silently open a new series."""
        settings = ValidatorSlotSettings(max_concurrent_slots=4)
        produced = {
            _slot_cap_decline_reason(
                slot_id=slot_id,
                settings=settings,
                advertised_slots=4,
                disk_percent=disk_percent,
            )
            for slot_id in ("slot-0", "slot-9", "not-a-slot")
            for disk_percent in (None, 10, 99)
        }

        assert produced <= set(get_args(DispatchDeclineReason))


class TestInferenceStageSlotCap:
    """Hosted embedding capacity bounds new post-v7 leases."""

    @staticmethod
    def _config(*, per_ticket: int, per_validator: int) -> Any:
        return cast(
            Any,
            SimpleNamespace(
                embedding_per_ticket_concurrency=per_ticket,
                embedding_per_validator_concurrency=per_validator,
            ),
        )

    @staticmethod
    def _active(
        slot_id: str, *, stage: str | None, bench_version: int = 9
    ) -> ActiveBenchmarkSlot:
        return ActiveBenchmarkSlot(
            slot_id=slot_id,
            agent_id=UUID("00000000-0000-0000-0000-000000000001"),
            bench_version=bench_version,
            progress=(
                None
                if stage is None
                else BenchmarkProgress(
                    stage=cast(BenchmarkProgressStage, stage),
                    completed=1 if stage == "running_benchmark" else None,
                    total=10 if stage == "running_benchmark" else None,
                    ticket_deadline=datetime(2026, 8, 14, 7, tzinfo=UTC),
                )
            ),
        )

    def test_unreported_active_progress_is_conservatively_startup(self) -> None:
        capacity = BenchmarkCapacity(
            configured_slots=2,
            healthy_slots=["slot-0", "slot-1"],
            active=[self._active("slot-0", stage=None)],
        )

        assert _inference_stage_cap_declines(
            slot_id="slot-1",
            slot_running_benchmark=False,
            allowed_slots=1,
            capacity=capacity,
        )

    def test_pre_v7_work_does_not_consume_hosted_embedding_capacity(self) -> None:
        capacity = BenchmarkCapacity(
            configured_slots=2,
            healthy_slots=["slot-0", "slot-1"],
            active=[self._active("slot-0", stage=None, bench_version=6)],
        )

        assert not _inference_stage_cap_declines(
            slot_id="slot-1",
            slot_running_benchmark=False,
            allowed_slots=1,
            capacity=capacity,
        )


class TestEveryDeclineIsAccountedFor:
    """No silent 204s: the counter partitions the declines, it does not sample.

    Read structurally rather than by exercising each branch, because several of
    these gates need a whole production-shaped fixture (an open rollout, a stale
    cross-era lease) to reach. What would actually rot is somebody adding a
    sixth ``return Response(status_code=204)`` later and leaving it dark -- and
    that is exactly what this catches.
    """

    def _dispatch_source(self) -> ast.AsyncFunctionDef:
        source = Path(validator_endpoint.__file__).read_text()
        for node in ast.walk(ast.parse(source)):
            if isinstance(node, ast.AsyncFunctionDef) and node.name == "request_job":
                return node
        raise AssertionError("request_job not found")

    def _is_204(self, statement: ast.stmt) -> bool:
        return (
            isinstance(statement, ast.Return)
            and isinstance(statement.value, ast.Call)
            and any(
                keyword.arg == "status_code"
                and isinstance(keyword.value, ast.Constant)
                and keyword.value.value == 204
                for keyword in statement.value.keywords
            )
        )

    def _records(self, statement: ast.stmt) -> bool:
        return any(
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "_record_dispatch_decline"
            for node in ast.walk(statement)
        )

    def _unrecorded_declines(self, node: ast.AST) -> list[int]:
        """Lines where a 204 is returned with no reason recorded beside it.

        "Beside it" is a preceding sibling in the enclosing block, not a
        line-distance window -- a window would break the first time one of
        these call sites grew a line.
        """
        unrecorded: list[int] = []
        for parent in ast.walk(node):
            for field in ("body", "orelse", "finalbody"):
                block = getattr(parent, field, None)
                if not isinstance(block, list):
                    continue
                for index, statement in enumerate(block):
                    if self._is_204(statement) and not any(
                        self._records(earlier) for earlier in block[:index]
                    ):
                        unrecorded.append(statement.lineno)
        return unrecorded
