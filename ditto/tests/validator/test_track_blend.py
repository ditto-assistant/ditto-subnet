"""Track blending math + the memory byte-identical regression guard.

The chain accepts one weight vector per validator, so independent tracks are
folded separately and blended by basis-point share. The load-bearing invariant:
a **single fully-allocated memory track reproduces today's ``compute_weights``
vector byte-for-byte**, so registering memory as a track changes no emissions.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID, uuid4

import pytest

from ditto.api_models.router_ledger import (
    RouterHarness,
    RouterHarnessResult,
    RouterLedgerEntry,
)
from ditto.api_models.validator import LedgerResponse
from ditto.validator.config import BASIS_POINT_SCALE
from ditto.validator.tracks import (
    TRACK_MEMORY,
    TRACK_ROUTER,
    MemoryFoldParams,
    TrackFoldInputs,
    router_fold,
)
from ditto.validator.weights import (
    compute_router_weights,
    compute_weights,
    resolve_track_shares,
)

_T0 = datetime(2026, 1, 1, tzinfo=UTC)


def _mem(miner: str, composite: float, *, minutes: int = 0) -> Any:
    """A duck-typed memory ledger entry (mirrors test_dethrone_band._e)."""
    return SimpleNamespace(
        miner_hotkey=miner,
        agent_id=uuid4(),
        composite=composite,
        first_seen=_T0 + timedelta(minutes=minutes),
        sha256="ab" * 32,
    )


def _router(
    miner: str,
    combined: float,
    *,
    minutes: int = 0,
    agent_id: UUID | None = None,
    weight_eligible: bool = True,
) -> RouterLedgerEntry:
    harnesses = tuple(
        RouterHarnessResult(
            harness=harness,
            operational=combined > 0.0,
            floor_pass=combined > 0.0,
            efficiency=min(max(combined, 0.0), 1.0),
            upstream_token_cost_micros=1000,
        )
        for harness in RouterHarness
    )
    return RouterLedgerEntry(
        miner_hotkey=miner,
        agent_id=agent_id or uuid4(),
        router_contract_version=1,
        weight_eligible=weight_eligible,
        combined_score=combined,
        harnesses=harnesses,
        first_seen=_T0 + timedelta(minutes=minutes),
    )


# --- memory byte-identical regression guard ------------------------------------


_MEM_PARAMS = MemoryFoldParams(
    margin=0.01, tail_size=4, rank_shares=(0.6, 0.2, 0.1, 0.06, 0.04)
)


def _compute_memory_directly(entries: list[Any]) -> dict[str, float]:
    return compute_weights(
        entries,
        margin=_MEM_PARAMS.margin,
        tail_size=_MEM_PARAMS.tail_size,
        rank_shares=_MEM_PARAMS.rank_shares,
        dethrone_z=_MEM_PARAMS.dethrone_z,
        tie_pooling=_MEM_PARAMS.tie_pooling,
        ceiling_band_clamp=_MEM_PARAMS.ceiling_band_clamp,
    )


def _flap_entries() -> tuple[Any, Any]:
    """The 2026-09-09 flap: a senior lineage trailing the holder inside the band."""
    senior = _mem("5A" + "a" * 44, 0.7981, minutes=0)
    holder = _mem("5B" + "b" * 44, 0.8010, minutes=60)
    for entry in (senior, holder):
        entry.bench_version = 12
    return senior, holder


def _flap_params(
    *, incumbent: UUID | None = None, clamp: bool = False
) -> MemoryFoldParams:
    return MemoryFoldParams(
        margin=0.007,
        tail_size=4,
        rank_shares=(0.65, 0.14, 0.10, 0.07, 0.04),
        dethrone_z=1.64,
        ceiling_band_clamp=clamp,
        incumbent_agent_id=incumbent,
    )


# --- multi-track blend math ----------------------------------------------------


# --- router fold ranking -------------------------------------------------------


def test_compute_router_weights_drops_nonpositive_and_dedups_hotkey() -> None:
    entries = [
        _router("winner", 0.80, minutes=0),
        _router("winner", 0.90, minutes=5),  # later copy of same hotkey
        _router("zero", 0.0, minutes=1),
    ]
    weights = compute_router_weights(entries, rank_shares=(0.65, 0.14))
    # Earliest first_seen wins the hotkey; zero-scorer excluded entirely.
    assert weights == {"winner": 0.65}


def test_router_fold_matches_compute_router_weights() -> None:
    entries = [_router("a", 0.7, minutes=0), _router("b", 0.4, minutes=1)]
    shares = (0.65, 0.14, 0.10, 0.07, 0.04)
    folded = router_fold(
        TrackFoldInputs(router_entries=entries, router_rank_shares=shares)
    )
    assert folded == compute_router_weights(entries, rank_shares=shares)


def test_compute_router_weights_degrades_on_nonpositive_rank_shares() -> None:
    # On the consensus fold path a malformed share set must never raise (that
    # would kill the whole put_weights fold); it degrades to {} so the router
    # earns nothing and its bps burn. A genuine misconfig is caught at boot by
    # ValidatorConfig.__post_init__, not here.
    assert compute_router_weights([_router("a", 0.5)], rank_shares=(0.6, 0.0)) == {}
    assert (
        compute_router_weights([_router("a", 0.5)], rank_shares=(float("nan"),)) == {}
    )
    assert compute_router_weights([_router("a", 0.5)], rank_shares=()) == {}


# --- resolve_track_shares fallback ---------------------------------------------


_DEFAULT_SHARES = {TRACK_MEMORY: BASIS_POINT_SCALE, "coding": 0, TRACK_ROUTER: 0}


@pytest.mark.parametrize(
    "bad",
    [
        {TRACK_MEMORY: "8000"},  # non-int bps
        {TRACK_MEMORY: True},  # bool is not an accepted int
        {TRACK_MEMORY: -1},  # below range
        {TRACK_MEMORY: BASIS_POINT_SCALE + 1},  # above range
        {123: 5000},  # non-str id
        {TRACK_MEMORY: 7000, TRACK_ROUTER: 4000},  # sum over scale
    ],
)
def test_resolve_track_shares_falls_back_on_malformed(bad: dict[Any, Any]) -> None:
    # Built by hand rather than through the model, which would already have
    # rejected or coerced these; the resolver is the runtime defense-in-depth.
    ledger = cast("LedgerResponse", SimpleNamespace(track_shares_bps=bad))
    assert resolve_track_shares(ledger, default=_DEFAULT_SHARES) == _DEFAULT_SHARES
