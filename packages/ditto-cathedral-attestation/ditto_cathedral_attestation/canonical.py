"""Canonical encodings that must match Cathedral's and our own hashes exactly."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence
from typing import Any


def canonical_json(obj: Any) -> bytes:
    """Sorted keys, compact separators, ASCII escapes.

    This is the encoding Cathedral signs guest receipts and hashes hotel
    bindings with (verified against committed production receipts), and the
    one we use for statements, leases and policies.
    """
    return json.dumps(
        obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True
    ).encode("ascii")


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def command_sha256(argv: Sequence[str]) -> str:
    """Cathedral's ``exec`` receipt ``command_sha256``: compact JSON of argv.

    Not key-sorted (argv is a list). Matches ``json.dumps(argv,
    separators=(",", ":"))`` as verified against a production exec receipt.
    """
    return sha256_hex(json.dumps(list(argv), separators=(",", ":")).encode("ascii"))


def is_lower_hex(value: object, length: int = 64) -> bool:
    return (
        isinstance(value, str)
        and len(value) == length
        and all(c in "0123456789abcdef" for c in value)
    )
