"""Verification errors with stable rejection codes.

The codes are a wire contract: Platform stores them, Backroom shows them, and
validators report them in heartbeats. Never rename one; add a new code.
"""

from __future__ import annotations

from typing import Final

REJECTION_CODES: Final[frozenset[str]] = frozenset(
    {
        # Step 1: AMD chain and report signature.
        "amd_chain_invalid",
        "amd_ark_mismatch",
        "report_malformed",
        "report_signature_invalid",
        # Step 2: guest posture.
        "snp_posture_rejected",
        # Step 3: measurement.
        "measurement_not_allowed",
        # Step 4: binding.
        "binding_mismatch",
        "tenancy_not_dedicated",
        # Step 5: guest receipt chain.
        "guest_receipts_incomplete",
        "guest_receipt_gap",
        "guest_receipt_signature_invalid",
        # Step 6: receipt shape and content.
        "receipt_shape_rejected",
        "room_image_not_allowed",
        "command_mismatch",
        "output_hash_mismatch",
        # Step 7: statement against the Platform lease.
        "statement_malformed",
        "lease_mismatch",
        "dataset_hash_mismatch",
        "scorer_not_allowed",
        "policy_mismatch",
        # Step 8: freshness and replay.
        "nonce_replayed",
        "stale_attestation",
        # Step 9: per-case results.
        "per_case_mismatch",
        "aggregation_mismatch",
        # Envelope.
        "bundle_malformed",
    }
)


class VerificationError(ValueError):
    """A bundle failed verification. ``code`` is one of ``REJECTION_CODES``."""

    def __init__(self, code: str, message: str) -> None:
        if code not in REJECTION_CODES:
            raise AssertionError(f"unregistered rejection code {code!r}")
        super().__init__(f"{code}: {message}")
        self.code = code
        self.detail = message
