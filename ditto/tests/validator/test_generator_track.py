"""Generator-competition track: shadow registration, fold, and ledger read."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest

from ditto.api_models.generator_ledger import (
    GeneratorLedgerEntry,
    GeneratorLedgerResponse,
)
from ditto.validator.weights import compute_generator_weights
from ditto.validator.worker import PlatformGeneratorLedgerSource

_T0 = datetime(2026, 10, 1, tzinfo=UTC)


def _entry(
    hotkey: str,
    score: float,
    *,
    eligible: bool = True,
    seen: int = 0,
    submission_id: UUID | None = None,
) -> GeneratorLedgerEntry:
    return GeneratorLedgerEntry(
        miner_hotkey=hotkey,
        submission_id=submission_id or uuid4(),
        round_index=7,
        weight_eligible=eligible,
        score=score,
        first_seen=_T0 + timedelta(hours=seen),
        scored_at=_T0 + timedelta(hours=seen + 1),
    )


def test_fold_keeps_one_slot_per_hotkey() -> None:
    entries = [_entry("hk-a", 0.5), _entry("hk-a", 0.4), _entry("hk-b", 0.3)]
    assert compute_generator_weights(entries, rank_shares=(2.0, 1.0)) == {
        "hk-a": 2.0,
        "hk-b": 1.0,
    }


@pytest.mark.parametrize("shares", [(), (1.0, 0.0), (float("nan"),), (-1.0,)])
def test_malformed_rank_shares_degrade_to_empty(shares: tuple[float, ...]) -> None:
    assert compute_generator_weights([_entry("hk", 0.5)], rank_shares=shares) == {}


async def test_ledger_source_fails_closed() -> None:
    async def _boom() -> GeneratorLedgerResponse:
        raise RuntimeError("platform down")

    assert await PlatformGeneratorLedgerSource(read=_boom).fetch() is None
