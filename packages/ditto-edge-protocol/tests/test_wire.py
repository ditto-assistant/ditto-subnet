from __future__ import annotations

import pytest
from pydantic import ValidationError

from ditto_edge_protocol.limits import (
    MAX_POSSESSION_RANGE,
    MAX_RETRIEVAL_RANGE,
)
from ditto_edge_protocol.wire import (
    Assignment,
    Challenge,
)

DIGEST = "ab" * 32


def test_assignment_accepts_known_media_types_only() -> None:
    Assignment(digest=DIGEST, size_bytes=10, media_type="text/html", lease_expires_at=1)
    with pytest.raises(ValidationError):
        Assignment(
            digest=DIGEST,
            size_bytes=10,
            media_type="application/x-sh",
            lease_expires_at=1,
        )


def _challenge(**overrides: object) -> dict[str, object]:
    base: dict[str, object] = {
        "challenge_id": "0f" * 16,
        "kind": "possession",
        "digest": DIGEST,
        "nonce_hex": "aa" * 32,
        "offset": 0,
        "length": 1,
        "deadline_at": 1,
    }
    base.update(overrides)
    return base


def test_possession_challenges_need_a_nonce_and_a_provable_range() -> None:
    with pytest.raises(ValidationError, match="nonce"):
        Challenge.model_validate(_challenge(nonce_hex=None))
    with pytest.raises(ValidationError, match="possession range"):
        Challenge.model_validate(_challenge(length=MAX_POSSESSION_RANGE + 1))
    Challenge.model_validate(_challenge(length=MAX_POSSESSION_RANGE))
    Challenge.model_validate(
        _challenge(kind="retrieval", nonce_hex=None, length=MAX_RETRIEVAL_RANGE)
    )
