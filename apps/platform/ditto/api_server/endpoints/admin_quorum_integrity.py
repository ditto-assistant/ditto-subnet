"""Read-only operator diagnostics for within-quorum spread and collusion signals.

Supports GitHub Issue #446 by surfacing three signals that existing
``/api/v1/admin/score-outliers`` alone does not expose:

* All wide-spread quorums (including three-way ``broad_spread`` splits like
  ``[0.20, 0.55, 0.90]`` that single-outlier detection skips).
* Repeated tight validator pairs paired with a distant third validator (the
  core k=3 2-of-3 collusion signature, split into inflation vs suppression).
* Per-validator bias and transcript-digest declaration coverage.

Strictly observational and read-only: changes no scores, statuses, or weights.
"""

from __future__ import annotations

import itertools
import re
import statistics
from collections import defaultdict
from dataclasses import dataclass
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ditto.api_models.agent_status import AgentStatus
from ditto.api_models.quorum_integrity import (
    AdminQuorumIntegrityResponse,
    QuorumIntegrityScore,
    QuorumIntegritySuspiciousPair,
    QuorumIntegrityTranscriptCoverage,
    QuorumIntegrityValidatorSummary,
    QuorumIntegrityWideSpread,
    QuorumOutlierDirection,
    QuorumSpreadKind,
)
from ditto.api_server.dependencies import get_session
from ditto.api_server.endpoints.admin_quarantine import require_admin
from ditto.api_server.endpoints.admin_validation_retry import (
    OUTLIER_GAP_RATIO,
    OUTLIER_MIN_DEVIATION,
)
from ditto.db.models import Agent, Score
from ditto.db.queries.benchmark_rollout import active_bench_version
from ditto.db.queries.scores import SCORING_QUORUM

router = APIRouter(tags=["admin"])
SessionDep = Annotated[AsyncSession, Depends(get_session)]
AdminDep = Annotated[None, Depends(require_admin)]

_FINALIZED_STATUSES = (AgentStatus.SCORED, AgentStatus.LIVE)
_SHA256_HEX = re.compile(r"^[0-9a-f]{64}$")
_FLOAT_EPS = 1e-9


@dataclass(frozen=True)
class QuorumScoreRow:
    """Minimal scalar projection of one finalized score row (no JSONB blob)."""

    agent_id: UUID
    agent_name: str
    miner_hotkey: str
    agent_status: str
    validator_hotkey: str
    run_id: str
    composite: float
    transcript_sha256: str | None


@dataclass
class _ValidatorAccumulator:
    quorum_count: int = 0
    outlier_high_count: int = 0
    outlier_low_count: int = 0
    signed_deviation_sum: float = 0.0
    transcript_declared_count: int = 0


@dataclass
class _PairAccumulator:
    shared_quorums: int = 0
    tight_pair_distant_third_count: int = 0
    pair_higher_count: int = 0
    pair_lower_count: int = 0
    gap_sum: float = 0.0


def _has_valid_transcript_sha(value: str | None) -> bool:
    return isinstance(value, str) and bool(_SHA256_HEX.fullmatch(value))


def _classify_single_outlier(
    ordered: list[QuorumScoreRow],
    *,
    min_deviation: float,
) -> tuple[QuorumScoreRow, QuorumOutlierDirection] | None:
    """Identify one unambiguous extreme in a sorted quorum, or ``None``."""
    if len(ordered) < SCORING_QUORUM:
        return None
    low_gap = ordered[1].composite - ordered[0].composite
    high_gap = ordered[-1].composite - ordered[-2].composite
    rest_high = ordered[-1].composite - ordered[1].composite
    rest_low = ordered[-2].composite - ordered[0].composite
    if abs(low_gap - high_gap) <= _FLOAT_EPS:
        return None
    if low_gap > high_gap:
        deviation, peer_spread = low_gap, rest_high
        candidate = ordered[0]
        direction: QuorumOutlierDirection = "low"
    else:
        deviation, peer_spread = high_gap, rest_low
        candidate = ordered[-1]
        direction = "high"
    if deviation + _FLOAT_EPS < min_deviation:
        return None
    if deviation + _FLOAT_EPS < OUTLIER_GAP_RATIO * peer_spread:
        return None
    return candidate, direction


def analyze_quorum_integrity(
    rows: list[QuorumScoreRow],
    *,
    bench_version: int,
    min_spread: float = 0.15,
    tight_pair_gap: float = 0.03,
    min_shared_quorums: int = 3,
    limit: int = 50,
) -> AdminQuorumIntegrityResponse:
    """Compute within-quorum spread, pair-agreement, and transcript diagnostics."""
    by_agent: dict[UUID, list[QuorumScoreRow]] = defaultdict(list)
    for row in rows:
        by_agent[row.agent_id].append(row)

    quorums_analyzed = 0
    single_outlier_count = 0
    broad_spread_count = 0
    wide_spread_quorums: list[QuorumIntegrityWideSpread] = []
    validators: dict[str, _ValidatorAccumulator] = defaultdict(_ValidatorAccumulator)
    pairs: dict[tuple[str, str], _PairAccumulator] = defaultdict(_PairAccumulator)
    total_scores = 0
    declared_scores = 0
    outlier_deviation_floor = min(OUTLIER_MIN_DEVIATION, min_spread)

    for agent_id, agent_rows in by_agent.items():
        if len(agent_rows) < SCORING_QUORUM:
            continue
        quorums_analyzed += 1
        ordered = sorted(
            agent_rows, key=lambda item: (item.composite, item.validator_hotkey)
        )
        min_comp = ordered[0].composite
        max_comp = ordered[-1].composite
        spread = max_comp - min_comp
        median_comp = float(statistics.median(item.composite for item in ordered))

        outlier = _classify_single_outlier(
            ordered, min_deviation=outlier_deviation_floor
        )
        for item in ordered:
            total_scores += 1
            declared = _has_valid_transcript_sha(item.transcript_sha256)
            if declared:
                declared_scores += 1
            acc = validators[item.validator_hotkey]
            acc.quorum_count += 1
            acc.signed_deviation_sum += item.composite - median_comp
            if declared:
                acc.transcript_declared_count += 1

        if spread + _FLOAT_EPS >= min_spread:
            if outlier is not None:
                outlier_row, outlier_direction = outlier
                kind: QuorumSpreadKind = "single_outlier"
                single_outlier_count += 1
                outlier_hotkey: str | None = outlier_row.validator_hotkey
                direction_out: QuorumOutlierDirection | None = outlier_direction
                if outlier_direction == "high":
                    validators[outlier_row.validator_hotkey].outlier_high_count += 1
                else:
                    validators[outlier_row.validator_hotkey].outlier_low_count += 1
            else:
                kind = "broad_spread"
                broad_spread_count += 1
                outlier_hotkey = None
                direction_out = None

            head = ordered[0]
            wide_spread_quorums.append(
                QuorumIntegrityWideSpread(
                    agent_id=agent_id,
                    agent_name=head.agent_name,
                    miner_hotkey=head.miner_hotkey,
                    agent_status=head.agent_status,
                    kind=kind,
                    spread=spread,
                    median_composite=median_comp,
                    min_composite=min_comp,
                    max_composite=max_comp,
                    outlier_validator_hotkey=outlier_hotkey,
                    outlier_direction=direction_out,
                    scores=[
                        QuorumIntegrityScore(
                            validator_hotkey=item.validator_hotkey,
                            run_id=item.run_id,
                            composite=item.composite,
                            transcript_declared=_has_valid_transcript_sha(
                                item.transcript_sha256
                            ),
                        )
                        for item in ordered
                    ],
                )
            )
        elif outlier is not None:
            outlier_row, outlier_direction = outlier
            if outlier_direction == "high":
                validators[outlier_row.validator_hotkey].outlier_high_count += 1
            else:
                validators[outlier_row.validator_hotkey].outlier_low_count += 1

        # Pairwise agreement & distant-third collusion signal.
        for first, second in itertools.combinations(ordered, 2):
            if first.validator_hotkey <= second.validator_hotkey:
                a_row, b_row = first, second
            else:
                a_row, b_row = second, first
            pair_key = (a_row.validator_hotkey, b_row.validator_hotkey)
            pair_acc = pairs[pair_key]
            pair_acc.shared_quorums += 1
            gap = abs(a_row.composite - b_row.composite)
            pair_acc.gap_sum += gap
            if gap <= tight_pair_gap + _FLOAT_EPS:
                others = [
                    other for other in ordered if other.validator_hotkey not in pair_key
                ]
                if others:
                    best_third = max(
                        others,
                        key=lambda third: abs(
                            third.composite
                            - float(
                                statistics.median(
                                    (a_row.composite, b_row.composite, third.composite)
                                )
                            )
                        ),
                    )
                    triple_median = float(
                        statistics.median(
                            (a_row.composite, b_row.composite, best_third.composite)
                        )
                    )
                    if (
                        abs(best_third.composite - triple_median) + _FLOAT_EPS
                        >= min_spread
                    ):
                        pair_acc.tight_pair_distant_third_count += 1
                        if triple_median > best_third.composite:
                            pair_acc.pair_higher_count += 1
                        else:
                            pair_acc.pair_lower_count += 1

    wide_spread_quorums.sort(key=lambda item: (-item.spread, str(item.agent_id)))

    validator_summaries = [
        QuorumIntegrityValidatorSummary(
            validator_hotkey=hotkey,
            quorum_count=acc.quorum_count,
            outlier_high_count=acc.outlier_high_count,
            outlier_low_count=acc.outlier_low_count,
            mean_signed_deviation=(
                acc.signed_deviation_sum / acc.quorum_count
                if acc.quorum_count > 0
                else 0.0
            ),
            transcript_declared_count=acc.transcript_declared_count,
        )
        for hotkey, acc in validators.items()
    ]
    validator_summaries.sort(
        key=lambda item: (
            -(item.outlier_high_count + item.outlier_low_count),
            -abs(item.mean_signed_deviation),
            item.validator_hotkey,
        )
    )

    suspicious_pairs = [
        QuorumIntegritySuspiciousPair(
            validator_a=pair_key[0],
            validator_b=pair_key[1],
            shared_quorums=acc.shared_quorums,
            tight_pair_distant_third_count=acc.tight_pair_distant_third_count,
            pair_higher_count=acc.pair_higher_count,
            pair_lower_count=acc.pair_lower_count,
            mean_pair_gap=acc.gap_sum / acc.shared_quorums,
        )
        for pair_key, acc in pairs.items()
        if acc.shared_quorums >= min_shared_quorums
    ]
    suspicious_pairs.sort(
        key=lambda item: (
            -item.tight_pair_distant_third_count,
            -item.shared_quorums,
            item.mean_pair_gap,
            item.validator_a,
            item.validator_b,
        )
    )

    missing_scores = total_scores - declared_scores
    coverage_ratio = declared_scores / total_scores if total_scores > 0 else 0.0

    return AdminQuorumIntegrityResponse(
        bench_version=bench_version,
        quorum_size=SCORING_QUORUM,
        min_spread=min_spread,
        tight_pair_gap=tight_pair_gap,
        min_shared_quorums=min_shared_quorums,
        quorums_analyzed=quorums_analyzed,
        wide_spread_quorum_count=len(wide_spread_quorums),
        single_outlier_count=single_outlier_count,
        broad_spread_count=broad_spread_count,
        wide_spread_quorums=wide_spread_quorums[:limit],
        validator_summaries=validator_summaries,
        suspicious_pairs=suspicious_pairs[:limit],
        transcript_coverage=QuorumIntegrityTranscriptCoverage(
            total_scores=total_scores,
            declared_count=declared_scores,
            missing_count=missing_scores,
            coverage_ratio=coverage_ratio,
        ),
    )


@router.get("/admin/quorum-integrity", response_model=AdminQuorumIntegrityResponse)
async def get_quorum_integrity(
    _admin: AdminDep,
    session: SessionDep,
    bench_version: Annotated[int | None, Query(ge=1)] = None,
    min_spread: Annotated[float, Query(ge=0.0, le=1.0)] = 0.15,
    tight_pair_gap: Annotated[float, Query(ge=0.0, le=1.0)] = 0.03,
    min_shared_quorums: Annotated[int, Query(ge=1, le=1000)] = 3,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> AdminQuorumIntegrityResponse:
    """Inspect within-quorum spread, tight-pair agreement, and transcript coverage."""
    resolved_version = (
        bench_version
        if bench_version is not None
        else await active_bench_version(session)
    )
    result = await session.execute(
        select(
            Agent.agent_id,
            Agent.name,
            Agent.miner_hotkey,
            Agent.status,
            Score.validator_hotkey,
            Score.run_id,
            Score.composite,
            Score.details["transcript_sha256"].as_string().label("transcript_sha256"),
        )
        .join(Score, Score.agent_id == Agent.agent_id)
        .where(
            Agent.status.in_(_FINALIZED_STATUSES),
            Score.bench_version == resolved_version,
        )
        .order_by(Agent.agent_id.asc(), Score.validator_hotkey.asc())
    )
    rows = [
        QuorumScoreRow(
            agent_id=row.agent_id,
            agent_name=row.name,
            miner_hotkey=row.miner_hotkey,
            agent_status=(
                row.status.value
                if isinstance(row.status, AgentStatus)
                else str(row.status)
            ),
            validator_hotkey=row.validator_hotkey,
            run_id=row.run_id,
            composite=float(row.composite),
            transcript_sha256=row.transcript_sha256,
        )
        for row in result.all()
    ]
    return analyze_quorum_integrity(
        rows,
        bench_version=resolved_version,
        min_spread=min_spread,
        tight_pair_gap=tight_pair_gap,
        min_shared_quorums=min_shared_quorums,
        limit=limit,
    )
