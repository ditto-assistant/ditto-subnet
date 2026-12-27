"""Tests for validator shadow folding of the ``model_training`` track."""

from __future__ import annotations

from uuid import uuid4

from ditto.api_models.model_training_ledger import ModelTrainingLedgerEntry
from ditto.validator.tracks import (
    BASIS_POINT_SCALE,
    TRACK_MEMORY,
    TRACK_MODEL_TRAINING,
    TrackFoldInputs,
    TrackState,
    build_default_registry,
)
from ditto.validator.weights import compute_model_training_weights


def test_model_training_track_ships_shadow_at_zero_bps() -> None:
    registry = build_default_registry(
        track_shares_bps={TRACK_MEMORY: BASIS_POINT_SCALE, TRACK_MODEL_TRAINING: 1000}
    )
    track = registry.get(TRACK_MODEL_TRAINING)
    assert track is not None
    assert track.state == TrackState.SHADOW
    assert track.weight_eligible is False
    assert track.effective_bps() == 0
    assert track.unclaimed_share_to == TRACK_MEMORY


def test_compute_model_training_weights_ranks_eligible_with_commitment_tiebreak() -> (
    None
):
    entries = [
        ModelTrainingLedgerEntry(
            hotkey="hk_ineligible",
            submission_id=uuid4(),
            score=0.99,
            eligible=False,
            commitment_block=1,
            season=1,
        ),
        ModelTrainingLedgerEntry(
            hotkey="hk_tie_late",
            submission_id=uuid4(),
            score=0.75,
            eligible=True,
            commitment_block=200,
            season=1,
        ),
        ModelTrainingLedgerEntry(
            hotkey="hk_tie_early",
            submission_id=uuid4(),
            score=0.75,
            eligible=True,
            commitment_block=100,
            season=1,
        ),
        ModelTrainingLedgerEntry(
            hotkey="hk_second",
            submission_id=uuid4(),
            score=0.70,
            eligible=True,
            commitment_block=50,
            season=1,
        ),
    ]
    weights = compute_model_training_weights(entries, rank_shares=(0.50, 0.30, 0.20))
    assert list(weights.keys()) == ["hk_tie_early", "hk_tie_late", "hk_second"]
    assert weights["hk_tie_early"] == 0.50
    assert weights["hk_tie_late"] == 0.30
    assert weights["hk_second"] == 0.20
    assert "hk_ineligible" not in weights

    # Registry fold runs cleanly without touching emissions.
    registry = build_default_registry(
        track_shares_bps={TRACK_MEMORY: BASIS_POINT_SCALE}
    )
    track = registry.get(TRACK_MODEL_TRAINING)
    assert track is not None
    folded = track.fold(
        TrackFoldInputs(
            model_training_entries=entries,
            model_training_rank_shares=(0.50, 0.30, 0.20),
        )
    )
    assert folded == weights
