import json

import pytest
from pydantic import ValidationError

from ditto_screening_protocol.receipt_diagnostics import (
    ReceiptDiagnosticObservation,
    ReceiptDiagnosticReport,
    diagnostic_signing_message,
)


def report(**updates):
    values = {
        "validator_hotkey": "validator",
        "netuid": 118,
        "timestamp": 123,
        "observation": ReceiptDiagnosticObservation(
            submission_status="not_attempted",
            recovery_status="validating_claim_failed",
            recovery_observed_at=122,
            page_deferred=1,
        ),
    }
    return ReceiptDiagnosticReport.model_validate(values | updates)


def test_original_v1_signing_bytes_remain_frozen():
    expected = (
        b'ditto-receipt-diagnostics:v1:{"netuid":118,"observation":{"conflicts_dropped":0,'
        b'"page_deferred":1,"page_finalized":0,"page_forwarded":0,"page_receipts":0,'
        b'"recovery_observed_at":122,"recovery_status":"validating_claim_failed",'
        b'"submission_observed_at":null,"submission_status":"not_attempted"},'
        b'"schema_version":1,"timestamp":123,"validator_hotkey":"validator"}'
    )
    assert diagnostic_signing_message(report()) == expected


def test_original_v2_signing_bytes_remain_frozen():
    expected = (
        b'ditto-receipt-diagnostics:v2:{"netuid":118,"observation":{"conflicts_dropped":0,'
        b'"last_validation":null,"page_deferred":1,"page_finalized":0,"page_forwarded":0,'
        b'"page_receipts":0,"recovery_observed_at":122,"recovery_status":"validating_claim_failed",'
        b'"submission_observed_at":null,"submission_status":"not_attempted"},'
        b'"schema_version":2,"timestamp":123,"validator_hotkey":"validator"}'
    )
    assert diagnostic_signing_message(report(schema_version=2)) == expected


@pytest.mark.parametrize("version", [1, 2, 3])
def test_only_v3_binds_safe_unverified_claim_context(version):
    raw = report(schema_version=version).model_dump(mode="json")
    raw["observation"]["failure_context"] = {
        "claimed_schema_version": 1,
        "task_id": 12,
        "claimed_epoch_index": 25017,
        "claimed_commit_block": 9029300,
        "attempt_id": "11111111-1111-4111-8111-111111111111",
    }
    if version < 3:
        with pytest.raises(ValidationError, match="requires schema version 3"):
            ReceiptDiagnosticReport.model_validate(raw)
        return
    message = diagnostic_signing_message(ReceiptDiagnosticReport.model_validate(raw))
    assert message.startswith(b"ditto-receipt-diagnostics:v3:")
    assert (
        json.loads(message.split(b":", 2)[2])["observation"]["failure_context"]
        == raw["observation"]["failure_context"]
    )
    raw["observation"]["failure_context"]["ciphertext"] = "private-payload"
    assert (
        diagnostic_signing_message(ReceiptDiagnosticReport.model_validate(raw))
        == message
    )
    raw["observation"]["failure_context"]["claimed_commit_block"] += 1
    assert (
        diagnostic_signing_message(ReceiptDiagnosticReport.model_validate(raw))
        != message
    )


@pytest.mark.parametrize("version", [True, "1", 1.0])
def test_diagnostic_version_is_a_strict_integer(version):
    with pytest.raises(ValidationError):
        report(schema_version=version)


def test_only_v2_authenticates_validation_codes_and_unknown_fields_are_ignored():
    raw = report().model_dump(mode="json")
    raw["observation"]["last_validation"] = {
        "error_count": 1,
        "fields": ["root:value_error:vector_digest"],
    }
    with pytest.raises(ValidationError):
        ReceiptDiagnosticReport.model_validate(raw)
    raw["schema_version"] = 2
    validated = ReceiptDiagnosticReport.model_validate(raw)
    message = diagnostic_signing_message(validated)
    assert message.startswith(b"ditto-receipt-diagnostics:v2:")
    assert (
        json.loads(message.split(b":", 2)[2])["observation"]["last_validation"]
        == raw["observation"]["last_validation"]
    )
    raw["future"] = "ignored"
    raw["observation"]["future"] = "ignored"
    raw["observation"]["last_validation"]["future"] = "ignored"
    assert (
        diagnostic_signing_message(ReceiptDiagnosticReport.model_validate(raw))
        == message
    )
