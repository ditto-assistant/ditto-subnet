"""Common Random Numbers (CRN) seed derivation + plumbing.

``crn_seed`` must be pure and deterministic: every validator scoring the same set
of agents at the same bench_version derives the identical seed, so the champion
and its challengers face the same fresh dataset and their composites become
directly comparable. These tests pin the invariants
that keep it consensus-safe — determinism, order-independence, version rotation,
JSON-clean int63 range — and that the re-score sweep forwards ONE common seed.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock
from uuid import UUID

import pytest

from ditto.validator.crn import (
    crn_seed,
)
from ditto.validator.worker import ValidatorWorker

_INT63_MAX = (1 << 63) - 1


def _cfg() -> Any:
    cfg = MagicMock()
    cfg.validator_hotkey = "5" + "V" * 47
    cfg.netuid = 3
    cfg.koth_margin = 0.01
    cfg.koth_tail_size = 4
    cfg.koth_rank_shares = (0.65, 0.14, 0.10, 0.07, 0.04)
    cfg.koth_dethrone_z = 1.64
    cfg.koth_confirmation_seeds = 3
    cfg.miner_emission_share = 1.0
    cfg.burn_hotkey = "5Burn" + "x" * 43
    return cfg


def _worker() -> Any:
    return ValidatorWorker(
        config=_cfg(),
        platform=MagicMock(),
        dittobench=MagicMock(),
        chain=MagicMock(),
        keypair=MagicMock(),
    )


def _entry(aid: UUID, composite: float, *, version: int, minutes: int) -> Any:
    from datetime import UTC, datetime, timedelta

    return SimpleNamespace(
        miner_hotkey=f"hk-{aid}",
        agent_id=aid,
        sha256="ab" * 32,
        composite=composite,
        bench_version=version,
        first_seen=datetime(2026, 1, 1, tzinfo=UTC) + timedelta(minutes=minutes),
    )


# Known vectors. The legacy (unbound) values were captured from the derivation
# BEFORE block binding landed and must never move: they are the seed families
# every v<=12 reign was confirmed on. The bound values pin the v13+ encoding so
# the platform mirror (apps/platform/ditto/tests/api_server/test_crn.py carries
# the identical table) cannot drift from this file.
_CHAMPION = "550e8400-e29b-41d4-a716-446655440000"
_BLOCK_HASH = "0x" + "ab" * 32
_LEGACY_VECTORS = {
    (("a", "b"), 3, 0): 8501849424598278624,
    (("a", "b"), 3, 2): 5718795657813926813,
    (("",), 0, 0): 2921998849593980123,
    ((_CHAMPION,), 12, 0): 7629001111604106833,
    ((_CHAMPION,), 12, 1): 5791690032916641678,
    ((_CHAMPION,), 12, 2): 2218791399408279363,
    ((_CHAMPION,), 13, 0): 3147062871295850865,
}
_BOUND_VECTORS = {
    ((_CHAMPION,), 13, 0): 89674146298908029,
    ((_CHAMPION,), 13, 1): 13997399428938499,
    ((_CHAMPION,), 13, 2): 822610508492091013,
    (("a", "b"), 3, 0): 1945832075495936339,
}


class TestBlockBinding:
    def test_empty_block_hash_is_refused(self) -> None:
        with pytest.raises(ValueError):
            crn_seed([_CHAMPION], version=13, block_hash="0x")
