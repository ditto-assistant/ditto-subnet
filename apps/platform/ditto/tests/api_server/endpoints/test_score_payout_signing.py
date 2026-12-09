"""The score payout receipt (#2661): its signed bytes and its ledger proof fields."""

from __future__ import annotations

from datetime import datetime
from types import SimpleNamespace
from typing import cast
from uuid import UUID

import pytest

from ditto.api_server.endpoints.scoring import _score_proof
from ditto.api_server.endpoints.validator import _score_payout_signing_message
from ditto.db.models import Score

HOTKEY = "5GrwvaEF5zXb26Fz9rcQpDWS57CtERHpNehXCPcNoHGKutQY"
AGENT = UUID("550e8400-e29b-41d4-a716-446655440000")

# The payout receipt test vector. ditto/tests/validator/test_signing.py pins the
# same bytes for the validator's ``score_payout_signing_message``; the two
# builders are separate copies, so this pair is what keeps them identical.
PAYOUT_VECTOR_MESSAGE = (
    "ditto-score-payout:v1:118:5GrwvaEF5zXb26Fz9rcQpDWS57CtERHpNehXCPcNoHGKutQY:"
    "550e8400-e29b-41d4-a716-446655440000:2026-08-08T12:34:56.123456+00:00:"
    "run-payout-golden:5DhaT8U7LVwnnJNUU8VL1XEipicatoaDVVq7cHo227gogVZm:114"
)


def test_payout_receipt_message_matches_the_pinned_vector() -> None:
    deadline = datetime.fromisoformat("2026-08-08T21:34:56.123456+09:00")
    assert (
        _score_payout_signing_message(
            netuid=118,
            validator_hotkey=HOTKEY,
            agent_id=AGENT,
            ticket_deadline=deadline,
            run_id="run-payout-golden",
            miner_hotkey="5DhaT8U7LVwnnJNUU8VL1XEipicatoaDVVq7cHo227gogVZm",
            n=114,
        ).decode()
        == PAYOUT_VECTOR_MESSAGE
    )


def test_payout_receipt_refuses_an_unbindable_field() -> None:
    kwargs = {
        "netuid": 118,
        "validator_hotkey": HOTKEY,
        "agent_id": AGENT,
        "ticket_deadline": datetime.fromisoformat("2026-08-08T12:34:56+00:00"),
        "run_id": "run-1",
        "miner_hotkey": HOTKEY,
        "n": 30,
    }
    for override in ({"n": -1}, {"miner_hotkey": ""}, {"miner_hotkey": "a:b"}):
        with pytest.raises(ValueError):
            _score_payout_signing_message(**{**kwargs, **override})  # type: ignore[arg-type]


def test_payout_receipt_and_n_round_trip_onto_the_ledger_proof() -> None:
    proof = _score_proof(
        cast(
            Score,
            SimpleNamespace(
                validator_hotkey=HOTKEY,
                run_id="run-1",
                composite=0.5,
                seed=7,
                bench_version=8,
                signature="ab" * 64,
                n=114,
                payout_signature="cd" * 64,
                details={"ticket_deadline": "2026-08-08T12:34:56.123456+00:00"},
            ),
        )
    )
    dumped = proof.model_dump(mode="json")
    assert dumped["n"] == 114
    assert dumped["payout_signature"] == "cd" * 64
    assert list(dumped)[-2:] == ["n", "payout_signature"]


def test_a_score_without_a_receipt_serves_neither_field() -> None:
    proof = _score_proof(
        cast(
            Score,
            SimpleNamespace(
                validator_hotkey=HOTKEY,
                run_id="run-1",
                composite=0.5,
                seed=7,
                bench_version=8,
                signature="ab" * 64,
                n=30,
                payout_signature=None,
                details={"ticket_deadline": "2026-08-08T12:34:56.123456+00:00"},
            ),
        )
    )
    # Pre-receipt ledger JSON stays byte-identical (#2661).
    dumped = proof.model_dump(mode="json")
    assert "n" not in dumped
    assert "payout_signature" not in dumped
