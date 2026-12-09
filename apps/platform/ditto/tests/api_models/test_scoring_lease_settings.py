"""The scoring lease clock board's contract (#1156).

Pinned here:

* the shipped default is exactly the pre-#1156 180-minute constant, so the
  deploy that adds the board changes no lease;
* the ceiling never exceeds what a validator restart will wait for, read from
  the real Compose file, so a Backroom raise cannot SIGKILL live work; and
* a write is whole-object, strict, and ignores unknown JSON.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from ditto.api_models.scoring_lease_settings import (
    AdminScoringLeaseSettingsRequest,
    scoring_lease_confirmation,
)

_COMPOSE = Path(__file__).resolve().parents[5] / "docker-compose.yml"


def _request(**overrides: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "expected_revision": 0,
        "settings": {"scoring_ticket_ttl_minutes": 150},
        "reason": "shorten the canonical scoring lease",
        "confirmation": scoring_lease_confirmation(150),
    }
    body.update(overrides)
    return body


class TestWriteRequest:
    def test_rejects_a_partial_policy(self) -> None:
        with pytest.raises(ValidationError, match="WHOLE policy"):
            AdminScoringLeaseSettingsRequest.model_validate(_request(settings={}))
