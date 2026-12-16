"""SN118 Cathedral eval attestation: statements, room command and verifier.

See ``docs/design/cathedral-eval-offload.md``.
"""

from .canonical import canonical_json, command_sha256, sha256_hex
from .errors import REJECTION_CODES, VerificationError
from .policy import (
    LEASE_PATH,
    PER_CASE_PATH,
    POLICY_SCHEMA,
    ROOM_EGRESS_SCRIPT,
    STATEMENT_PATH,
    RunnerPolicy,
    egress_policy_sha256,
)
from .statement import (
    BUNDLE_SCHEMA,
    LEASE_SCHEMA,
    STATEMENT_SCHEMA,
    LeasePublic,
    bundle_sha256,
    encode_per_case,
    encode_statement,
    parse_statement,
    per_case_lines,
)
from .verify import Verdict, verify_bundle

__all__ = [
    "BUNDLE_SCHEMA",
    "LEASE_PATH",
    "LEASE_SCHEMA",
    "PER_CASE_PATH",
    "POLICY_SCHEMA",
    "REJECTION_CODES",
    "ROOM_EGRESS_SCRIPT",
    "STATEMENT_PATH",
    "STATEMENT_SCHEMA",
    "LeasePublic",
    "RunnerPolicy",
    "VerificationError",
    "Verdict",
    "bundle_sha256",
    "canonical_json",
    "command_sha256",
    "egress_policy_sha256",
    "encode_per_case",
    "encode_statement",
    "parse_statement",
    "per_case_lines",
    "sha256_hex",
    "verify_bundle",
]
