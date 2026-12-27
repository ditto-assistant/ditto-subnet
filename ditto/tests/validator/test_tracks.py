"""Track registry: lifecycle, eligible-share validation, and the shipped split."""

from __future__ import annotations

import pytest

from ditto.validator.config import BASIS_POINT_SCALE
from ditto.validator.tracks import (
    TRACK_MEMORY,
    TRACK_ROUTER,
    Track,
    TrackFoldInputs,
    TrackRegistry,
    TrackState,
    build_default_registry,
    memory_fold,
    reserved_fold,
    router_fold,
)


def _track(
    track_id: str,
    state: TrackState,
    bps: int,
    *,
    eligible: bool,
) -> Track:
    return Track(
        track_id=track_id,
        name=track_id.title(),
        state=state,
        emission_share_bps=bps,
        weight_eligible=eligible,
    )


def test_track_rejects_out_of_range_bps() -> None:
    with pytest.raises(ValueError, match="emission_share_bps out of range"):
        _track("x", TrackState.ACTIVE, BASIS_POINT_SCALE + 1, eligible=True)
    with pytest.raises(ValueError, match="emission_share_bps out of range"):
        _track("x", TrackState.ACTIVE, -1, eligible=True)


def test_registry_rejects_duplicate_ids() -> None:
    with pytest.raises(ValueError, match="duplicate track id"):
        TrackRegistry(
            (
                _track("dup", TrackState.ACTIVE, 5000, eligible=True),
                _track("dup", TrackState.SHADOW, 0, eligible=False),
            )
        )


def test_default_registry_degrades_on_over_cap_partial_map() -> None:
    # A well-formed PARTIAL governance map: router is promoted eligible but memory
    # is left at the default full pool, so the eligible sum (10000 + 2000) blows
    # past the cap. build_default_registry must NOT let that raise escape onto the
    # put_weights fold path; it degrades to the memory-only safe split so the fold
    # keeps producing today's memory vector rather than crashing.
    registry = build_default_registry(
        track_shares_bps={
            TRACK_ROUTER: 2000
        },  # memory omitted -> defaults to full pool
        router_state=TrackState.ACTIVE,
        router_weight_eligible=True,
    )
    # Safe split: memory owns the whole eligible pool; router is left eligible
    # (the promotion flags are honored) but earns 0 bps, so it pays nothing.
    assert registry.total_active_bps() == BASIS_POINT_SCALE
    memory = registry.get(TRACK_MEMORY)
    assert memory is not None and memory.effective_bps() == BASIS_POINT_SCALE
    router = registry.get(TRACK_ROUTER)
    assert router is not None and router.effective_bps() == 0
    assert memory.weight_eligible is True


def test_reserved_and_folds_are_pure_on_empty_inputs() -> None:
    empty = TrackFoldInputs()
    assert reserved_fold(empty) == {}
    assert memory_fold(empty) == {}  # no memory_params -> no vector
    assert router_fold(empty) == {}  # no router_entries + no rank_shares -> {}
