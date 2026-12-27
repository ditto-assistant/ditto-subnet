"""V2 receipt authority cannot turn into a legacy transport fallback."""

import hashlib
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from ditto.tests.validator.test_treasury_weights import fixture
from ditto.tests.validator.test_weight_receipts import finalized
from ditto.validator.weight_receipts import WeightReceiptRelay
from ditto_screening_protocol.weight_receipt import (
    weight_vector_digest,
)


def context():
    pin, _ = fixture()
    ledger = SimpleNamespace(
        treasury_pin=pin,
        ledger_snapshot_id=uuid4(),
        epoch_index=pin.epoch_index,
        ledger_digest="a" * 64,
        active_bench_version=13,
    )
    weights = {pin.policy.collector_hotkey: 0.1, "burn": 0.9}
    return pin, ledger, weights


@pytest.mark.parametrize(
    "fault",
    [
        "absent_transport",
        "unsupported",
        "timeout",
        "missing_snapshot",
        "wrong_epoch",
        "malformed_pin",
        "malformed_ack",
    ],
)
async def test_enforcing_relay_never_permits_legacy_fallback(fault):
    pin, ledger, weights = context()
    setter = SimpleNamespace(put_weights_with_receipt=AsyncMock(return_value=None))
    if fault == "absent_transport":
        setter = SimpleNamespace()
    elif fault == "timeout":
        setter.put_weights_with_receipt.side_effect = TimeoutError()
    elif fault == "missing_snapshot":
        ledger.ledger_snapshot_id = None
    elif fault == "wrong_epoch":
        ledger.epoch_index += 1
    elif fault == "malformed_pin":
        ledger.treasury_pin = {"version": 2}
    elif fault == "malformed_ack":
        setter.put_weights_with_receipt.return_value = {"request_id": "wrong"}
    relay = WeightReceiptRelay(setter, None, pin.fleet[0].validator_hotkey, 118)
    assert await relay.submit(weights, ledger, None) is False


def v2_claim():
    pin, ledger, weights = context()
    raw = finalized().model_dump(mode="json")
    raw.update(
        schema_version=2,
        treasury_pin=pin.model_dump(mode="json"),
        weights=weights,
        validator_hotkey=pin.fleet[0].validator_hotkey,
    )
    raw["provenance"].update(
        epoch_index=pin.epoch_index,
        champion_agent_id=None,
        champion_artifact_sha256=None,
        vector_digest=weight_vector_digest(weights),
    )
    raw["attempt"]["commit_block"] = 102
    body = {
        name: raw[name]
        for name in (
            "schema_version",
            "mechanism_id",
            "weights",
            "provenance",
            "treasury_pin",
        )
    }
    raw["request_digest"] = hashlib.sha256(
        json.dumps(body, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    return raw
