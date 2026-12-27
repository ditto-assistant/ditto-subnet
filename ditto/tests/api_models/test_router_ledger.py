"""Router score ledger wire model: parse discipline + forward compatibility."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID

import pytest
from pydantic import ValidationError

from ditto.api_models.router_ledger import (
    RouterHarness,
    RouterLedgerEntry,
)

_AGENT = UUID("44444444-4444-4444-8444-444444444444")
_T0 = datetime(2026, 1, 1, tzinfo=UTC)


def _harness_payload(harness: str = "claude_code") -> dict[str, object]:
    return {
        "harness": harness,
        "operational": True,
        "floor_pass": True,
        "efficiency": 0.75,
        "upstream_token_cost_micros": 1234,
    }


def _entry_payload(**overrides: object) -> dict[str, object]:
    payload: dict[str, object] = {
        "miner_hotkey": "5" * 48,
        "agent_id": str(_AGENT),
        "router_contract_version": 1,
        "weight_eligible": False,
        "combined_score": 0.5,
        "harnesses": [_harness_payload(h.value) for h in RouterHarness],
        "first_seen": _T0.isoformat(),
    }
    payload.update(overrides)
    return payload


def test_naive_first_seen_is_rejected() -> None:
    with pytest.raises(ValidationError, match="timezone-aware"):
        RouterLedgerEntry.model_validate(
            _entry_payload(first_seen="2026-01-01T00:00:00")
        )


def test_nil_agent_id_is_rejected() -> None:
    with pytest.raises(ValidationError, match="nil"):
        RouterLedgerEntry.model_validate(
            _entry_payload(agent_id="00000000-0000-0000-0000-000000000000")
        )


def test_repeated_harness_is_rejected() -> None:
    with pytest.raises(ValidationError, match="repeats a harness"):
        RouterLedgerEntry.model_validate(
            _entry_payload(
                harnesses=[_harness_payload("grok"), _harness_payload("grok")]
            )
        )
