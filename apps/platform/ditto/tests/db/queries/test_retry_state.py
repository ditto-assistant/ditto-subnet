"""Fail-closed agent-attributable exhaustion classification."""

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from ditto.api_models.agent_status import AgentStatus
from ditto.api_models.retry_state import RetryDisposition, RetryState
from ditto.api_models.screener import SCREENING_POLICY_VERSION
from ditto.api_models.ticket_status import TicketStatus
from ditto.db.models import Agent, Score, ValidatorTicket
from ditto.db.queries.retry_state import (
    agreed_failure_detail,
    dominant_agent_failure_detail,
    is_agent_attributable_exhaustion,
    recommended_retry_action,
    recovery_gate,
    retry_disposition,
)
from ditto.db.queries.tickets import MAX_ATTEMPTS_PER_VERSION

_NOW = datetime(2026, 8, 21, 15, tzinfo=UTC)
_ISSUED = _NOW - timedelta(hours=2)
_FAILED = _NOW - timedelta(hours=1)
_AGENT_ID = UUID("90cb5697-cbc1-40f4-a27e-439a7986a054")


def _ticket(**overrides: object) -> ValidatorTicket:
    values: dict[str, object] = {
        "agent_id": _AGENT_ID,
        "status": TicketStatus.EXPIRED,
        "validator_hotkey": "validator-0",
        "attempt_count": MAX_ATTEMPTS_PER_VERSION,
        "manual_retry_grants": 0,
        "infra_retry_grants": 0,
        "issued_at": _ISSUED,
        "deadline": _FAILED,
        "failed_at": _FAILED,
        "failure_detail": "inference_request_rejected",
        "failure_reason": "scoring_error",
        "retry_after": _NOW - timedelta(minutes=1),
        "bench_version": 11,
    }
    values.update(overrides)
    return ValidatorTicket(**values)


def _agent() -> Agent:
    return Agent(
        status=AgentStatus.EVALUATING,
        screening_policy_version=SCREENING_POLICY_VERSION,
    )


def test_stale_failure_detail_does_not_classify_the_current_lease() -> None:
    tickets = [
        _ticket(
            validator_hotkey=f"validator-{index}",
            failed_at=_ISSUED - timedelta(minutes=1),
        )
        for index in range(3)
    ]
    assert is_agent_attributable_exhaustion(scores=[], tickets=tickets) is False


def _disposition(
    tickets: list[ValidatorTicket], *, state: RetryState = "exhausted"
) -> RetryDisposition | None:
    """The disposition a bulk classification would publish for these tickets."""
    _, allowed, _, _ = recovery_gate(
        agent=_agent(),
        scores=[],
        tickets=tickets,
        now=_NOW,
        bench_version=11,
    )
    return retry_disposition(
        state=state,
        scores=[],
        tickets=tickets,
        recovery_allowed=allowed,
    )


def test_two_different_named_codes_do_not_publish_a_terminal_failure() -> None:
    """A withdraw verdict the public surface cannot name stays a hold.

    ``is_agent_attributable_exhaustion`` is satisfied by any mix of named agent
    codes, but a terminal row has to show the code it is telling the miner to
    fix. When the remaining slots name different ones there is nothing to show,
    so the public reading falls back rather than asserting a failure it cannot
    attribute. The operator verdict is unchanged.
    """
    tickets = [
        _ticket(
            validator_hotkey="validator-0", failure_detail="inference_request_rejected"
        ),
        _ticket(
            validator_hotkey="validator-1",
            failure_detail="inference_allowance_exhausted",
        ),
        _ticket(
            validator_hotkey="validator-2", failure_detail="model_inference_required"
        ),
    ]
    assert is_agent_attributable_exhaustion(scores=[], tickets=tickets) is True
    assert (
        recommended_retry_action(scores=[], tickets=tickets, recovery_allowed=False)
        == "withdraw"
    )
    assert dominant_agent_failure_detail(scores=[], tickets=tickets) is None
    assert _disposition(tickets) == "operator_hold"


def test_an_agreed_cause_is_reported_for_a_hold() -> None:
    """A hold every slot agrees on can be attributed; a mixed one cannot."""
    agreed = [
        _ticket(
            validator_hotkey=f"validator-{index}",
            failure_detail="provider_outage_parked",
            failure_reason="infrastructure",
        )
        for index in range(3)
    ]
    assert agreed_failure_detail(scores=[], tickets=agreed) == "provider_outage_parked"

    mixed = [
        _ticket(
            validator_hotkey="validator-0",
            failure_detail="provider_outage_parked",
            failure_reason="infrastructure",
        ),
        _ticket(
            validator_hotkey="validator-1",
            failure_detail=(
                "DittobenchError: run deadbeef did not finish within 6600.0s"
            ),
            failure_reason="infrastructure",
        ),
        _ticket(
            validator_hotkey="validator-2",
            failure_detail=None,
            failed_at=None,
        ),
    ]
    assert agreed_failure_detail(scores=[], tickets=mixed) is None
    assert _disposition(mixed) == "operator_hold"


def test_targeted_retry_does_not_bypass_quorum_availability_or_ticket_budget() -> None:
    scores = [Score(validator_hotkey=f"scored-{i}") for i in range(2)]
    ticket = _ticket(
        validator_hotkey="memory-host",
        failure_reason="sandbox_oom",
        failure_detail="sandbox_oom",
    )
    common: dict[str, Any] = {
        "agent": _agent(),
        "scores": scores,
        "tickets": [ticket],
        "now": _NOW,
        "bench_version": 11,
    }
    assert recovery_gate(**common, target_validator_hotkey="missing")[1:3] == (
        False,
        "selected validator has no exhausted ticket",
    )
    assert recovery_gate(
        **common, target_validator_hotkey="memory-host", work_available_hotkeys=set()
    )[1:3] == (False, "selected validator is not currently available")
    assert recovery_gate(
        **{
            **common,
            "scores": [scores[0]],
            "tickets": [
                ticket,
                _ticket(validator_hotkey="other", failure_reason="infrastructure"),
            ],
        },
        target_validator_hotkey="memory-host",
    )[1:3] == (False, "validator selection requires exactly one missing score")
    ticket.manual_retry_grants = 1
    _, allowed, reason, selected = recovery_gate(
        **common, target_validator_hotkey="memory-host"
    )
    assert (
        not allowed
        and selected == []
        and reason == "operator-authorized validator retry is queued"
    )
