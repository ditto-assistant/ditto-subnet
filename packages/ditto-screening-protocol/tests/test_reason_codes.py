"""The screening reason-code registry's own invariants.

The worker and Platform each pin their side against this registry in their own
test suites (``workers/screener/tests/test_reason_code_registry.py`` and
``apps/platform/ditto/tests/test_screening_reason_code_registry.py``).
"""

from __future__ import annotations

import pytest

from ditto_screening_protocol import reason_codes as registry
from ditto_screening_protocol.reason_codes import (
    ADMISSION_LANE_BY_REASON_CODE,
    INFRA_AUTO_RETRY_REASON_CODES,
    ReasonCodeClass,
    ReasonCodeProducer,
    ScreeningReasonCode,
    reason_code_class,
    reason_codes,
)

# Retry/backoff codes with no current producer. Each is an open question for
# the maintainers, not an endorsement: Platform still holds an attempt with one
# of these codes on backoff, so dropping it changes how historical rows behave.
# Targon and Cloud Run screening were retired; nothing emits their codes now.
RETIRED_RETRY_OR_BACKOFF_CODES = frozenset(
    {
        "targon-build-unavailable",
        "targon-runtime-unavailable",
        "targon-source-review-unavailable",
        "cloudrun-build-unavailable",
        "cloudrun-runtime-unavailable",
    }
)


def test_fleet_infra_codes_all_come_from_the_worker() -> None:
    # Platform never stamps a code it would then retry on its own say-so, and a
    # retired code must not keep an automatic retry alive.
    assert (
        reason_codes(ReasonCodeClass.FLEET_INFRA, producer=ReasonCodeProducer.WORKER)
        == INFRA_AUTO_RETRY_REASON_CODES
    )


def test_cathedral_build_infrastructure_is_operator_retry_without_auto_retry_lane() -> (
    None
):
    assert (
        reason_code_class("cathedral-build-infrastructure")
        == ReasonCodeClass.OPERATOR_RETRY
    )
    assert "cathedral-build-infrastructure" not in ADMISSION_LANE_BY_REASON_CODE


def test_unregistered_codes_stay_unclassified() -> None:
    assert reason_code_class(None) is None
    assert reason_code_class("l2-model-inconclusive") is None
    assert reason_code_class("worker-lease-orphaned") == ReasonCodeClass.OPERATOR_RETRY


@pytest.mark.parametrize(
    "bad",
    ["Docker-Build", "docker_build", "docker build", "it's", "-x", "x-", ""],
)
def test_malformed_codes_are_refused(bad: str) -> None:
    entry = ScreeningReasonCode(
        bad, ReasonCodeClass.AGENT_FAULT, ReasonCodeProducer.WORKER
    )
    with pytest.raises(ValueError, match="malformed"):
        registry._index((entry,))


def test_duplicate_codes_are_refused() -> None:
    entry = ScreeningReasonCode(
        "docker-build", ReasonCodeClass.AGENT_FAULT, ReasonCodeProducer.WORKER
    )
    with pytest.raises(ValueError, match="duplicate"):
        registry._index((entry, entry))
