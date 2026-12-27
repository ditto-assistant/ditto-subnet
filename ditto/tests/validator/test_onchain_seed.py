"""Unit tests for :mod:`ditto.validator.onchain_seed` (prod hardening P2).

The validator's re-derivation must stay byte-compatible with the platform's
``ditto/api_server/onchain_seed.py``; the pinned vector below is asserted in
BOTH repos, so a drift on either side fails a test somewhere.
"""

from __future__ import annotations

from uuid import UUID

from ditto.validator.onchain_seed import (
    seed_matches,
)

_AGENT = UUID("550e8400-e29b-41d4-a716-446655440000")
_AGENT_B = UUID("550e8400-e29b-41d4-a716-446655440001")
_HASH = "0x1234abcd" + "ef" * 28

# Cross-repo pinned vector: derive_seed(_HASH, _AGENT) in the platform repo
# must equal this exact value (see the platform's test_onchain_seed.py).
_PINNED = 4688446344444921196
_VALIDATOR_PINNED = 225366234910597484


class TestSeedMatches:
    def test_accepts_derived_seed(self) -> None:
        assert seed_matches(_HASH, _AGENT, _PINNED)
