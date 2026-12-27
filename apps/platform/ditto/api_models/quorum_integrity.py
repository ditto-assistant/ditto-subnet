"""Read-only wire models for within-quorum spread and collusion telemetry."""

from __future__ import annotations

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict

QuorumSpreadKind = Literal["single_outlier", "broad_spread"]
QuorumOutlierDirection = Literal["high", "low"]


class QuorumIntegrityScore(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    validator_hotkey: str
    run_id: str
    composite: float
    transcript_declared: bool


class QuorumIntegrityWideSpread(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    agent_id: UUID
    agent_name: str
    miner_hotkey: str
    agent_status: str
    kind: QuorumSpreadKind
    spread: float
    median_composite: float
    min_composite: float
    max_composite: float
    outlier_validator_hotkey: str | None = None
    outlier_direction: QuorumOutlierDirection | None = None
    scores: list[QuorumIntegrityScore]


class QuorumIntegrityValidatorSummary(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    validator_hotkey: str
    quorum_count: int
    outlier_high_count: int
    outlier_low_count: int
    mean_signed_deviation: float
    transcript_declared_count: int


class QuorumIntegritySuspiciousPair(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    validator_a: str
    validator_b: str
    shared_quorums: int
    tight_pair_distant_third_count: int
    pair_higher_count: int
    pair_lower_count: int
    mean_pair_gap: float


class QuorumIntegrityTranscriptCoverage(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    total_scores: int
    declared_count: int
    missing_count: int
    coverage_ratio: float


class AdminQuorumIntegrityResponse(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    bench_version: int
    quorum_size: int
    min_spread: float
    tight_pair_gap: float
    min_shared_quorums: int
    quorums_analyzed: int
    wide_spread_quorum_count: int
    single_outlier_count: int
    broad_spread_count: int
    wide_spread_quorums: list[QuorumIntegrityWideSpread]
    validator_summaries: list[QuorumIntegrityValidatorSummary]
    suspicious_pairs: list[QuorumIntegritySuspiciousPair]
    transcript_coverage: QuorumIntegrityTranscriptCoverage
