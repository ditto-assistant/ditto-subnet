"""model_training (Data + Methodology + Verified Weights) ledger relayed to validators.

Platform is the model_training competition's system of record: a trusted GPU
trainer/scorer replays each submitted declarative recipe + dataset on top of
the season's King model, enforces KL/recitation/paired-z gates, and serves the
open season's scored submissions through
``GET /scoring/model-training-ledger`` (contract
``docs/research/cpm/model-training-competition-v1.md`` sections 4 and 7).
Validators fold it as the ``model_training`` track, which ships in ``SHADOW``:
it is folded and logged, and it pays nothing.

Field discipline mirrors :mod:`ditto.api_models.model_context_ledger`: unknown
fields are ignored, ``mode`` is a plain string, and ``rank_shares`` is
unvalidated here so an unknown future mode or curve never makes the ledger
unreadable on rolling upgrades.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class ModelTrainingLedgerModel(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)


class ModelTrainingLedgerEntry(ModelTrainingLedgerModel):
    hotkey: str
    submission_id: UUID
    score: Annotated[float, Field(ge=0.0, le=1.0, allow_inf_nan=False)]
    eligible: bool = False
    """True when the run cleared the paired King crown gate (score margin,
    paired_z, KL drift bounds, and recitation cap)."""
    commitment_block: Annotated[int, Field(ge=0)]
    """The block of the miner's ``dmt1:`` on-chain commitment (tie-break:
    earlier wins)."""
    season: Annotated[int, Field(ge=0)]


class ModelTrainingLedgerResponse(ModelTrainingLedgerModel):
    entries: list[ModelTrainingLedgerEntry] = Field(default_factory=list)
    count: int = 0
    season: int | None = None
    training_score_version: int = 1
    mode: str = "off"
    rank_shares: list[float] | None = None
    """Operator payout curve. ``None`` (or an unusable curve) falls back to the
    compiled default."""
    generated_at: datetime | None = None
