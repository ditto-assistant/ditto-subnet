"""Wire shape of the #3271 cost ceiling: 4110 and the exchange evidence."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

from ditto.api_models.inference import InferenceExchangeResponse


def _exchange(**extra: object) -> dict[str, object]:
    return InferenceExchangeResponse(
        grant_id=uuid4(),
        bearer="b" * 43,
        proxy_url="https://platform.example/api/v1/inference/chat/completions",
        expires_at=datetime.now(UTC),
        generation=1,
        request_budget=1,
        token_budget=1,
        **extra,  # type: ignore[arg-type]
    ).model_dump(mode="json")


def test_exchange_carries_a_stamped_ceiling() -> None:
    body = _exchange(cost_ceiling_microusd=5_000_000, cost_ceiling_mode="enforce")
    assert body["cost_ceiling_microusd"] == 5_000_000
    assert body["cost_ceiling_mode"] == "enforce"
