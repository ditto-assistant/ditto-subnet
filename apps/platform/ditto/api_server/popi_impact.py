"""Measured-impact rules for agent PoPI receipts.

A new agent receipt needs a measured on/off result for its feature:

- ``gain``: the primary metric improves by at least ``min_gain`` and its interval
  excludes zero. The receipt may be minted.
- ``neutral``: enough data to rule out a drop of more than ``max_neutral_drop``. The
  receipt may be minted if a blind side-by-side comparison clearly prefers the
  feature.
- ``harm``: the interval is entirely below zero. The receipt may not be minted.
- ``not_measured``: no record, or too little data to tell. The receipt may not be
  minted.

Records are append-only. Each ``(submission_id, feature_slug)`` has one chain, and
only its newest record counts, so a result can be corrected but not set aside.
"""

from __future__ import annotations

import math
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID, uuid4

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from ditto.api_models.popi import (
    PopiBlindResult,
    PopiImpactOutcome,
    PopiImpactRecordPage,
    PopiImpactRecordRequest,
    PopiImpactRecordRow,
    PopiImpactSummary,
    PopiImpactThresholds,
)
from ditto.db.models import PopiEvaluation, PopiImpactRecord, PopiReceipt

FeatureKey = tuple[str, str]
"""``(submission_id, feature_slug)``: identifies one feature's record chain."""

_Z_95 = 1.959963984540054
_ROUNDING = 9


@dataclass(frozen=True)
class ImpactAssessment:
    outcome: PopiImpactOutcome
    blind_result: PopiBlindResult
    detail: str

    @property
    def mintable(self) -> bool:
        return is_mintable(self.outcome, self.blind_result)


def is_mintable(outcome: str, blind_result: str) -> bool:
    return outcome == "gain" or (outcome == "neutral" and blind_result == "preferred")


def assess_blind(
    *,
    on_preferred: int | None,
    off_preferred: int | None,
    ties: int | None,
    thresholds: PopiImpactThresholds,
) -> PopiBlindResult:
    """Decide whether graders clearly preferred the feature.

    A tie counts as half a vote for each side, so many ties mean no clear
    preference.
    """
    if on_preferred is None or off_preferred is None or ties is None:
        return "not_run"
    total = on_preferred + off_preferred + ties
    if total < thresholds.min_blind_comparisons:
        return "no_clear_preference"
    share = (on_preferred + ties / 2) / total
    # Lower end of the 95% Wilson interval: a coin flip must be ruled out.
    z2 = _Z_95**2
    low = (
        share
        + z2 / (2 * total)
        - _Z_95 * math.sqrt((share * (1 - share) + z2 / (4 * total)) / total)
    ) / (1 + z2 / total)
    if share >= thresholds.min_blind_preference and low > 0.5:
        return "preferred"
    return "no_clear_preference"


def assess_impact(
    *,
    off_value: float,
    on_value: float,
    interval_low: float,
    interval_high: float,
    confidence_level: float,
    sample_size: int,
    blind_on_preferred: int | None,
    blind_off_preferred: int | None,
    blind_ties: int | None,
    thresholds: PopiImpactThresholds,
) -> ImpactAssessment:
    """Apply the receipt rule to one on/off measurement."""
    effect = round(on_value - off_value, _ROUNDING)
    blind = assess_blind(
        on_preferred=blind_on_preferred,
        off_preferred=blind_off_preferred,
        ties=blind_ties,
        thresholds=thresholds,
    )
    outcome: PopiImpactOutcome
    if sample_size < thresholds.min_sample_size:
        outcome = "not_measured"
        detail = (
            f"sample size {sample_size} is below the minimum "
            f"{thresholds.min_sample_size}"
        )
    elif confidence_level < thresholds.min_confidence_level:
        outcome = "not_measured"
        detail = (
            f"confidence level {confidence_level:g} is below the minimum "
            f"{thresholds.min_confidence_level:g}"
        )
    elif interval_high < 0:
        outcome = "harm"
        detail = "the interval is entirely below zero"
    elif interval_low > 0 and effect >= thresholds.min_gain:
        outcome = "gain"
        detail = "the interval is entirely above zero"
    elif interval_low >= -thresholds.max_neutral_drop:
        outcome = "neutral"
        detail = (
            f"a drop of more than {thresholds.max_neutral_drop:g} is ruled out; "
            f"blind comparison: {blind}"
        )
    else:
        outcome = "not_measured"
        detail = (
            f"the interval does not rule out a drop of more than "
            f"{thresholds.max_neutral_drop:g}"
        )
    return ImpactAssessment(outcome=outcome, blind_result=blind, detail=detail)


def _assess_record(
    record: PopiImpactRecord, thresholds: PopiImpactThresholds
) -> ImpactAssessment:
    return assess_impact(
        off_value=record.off_value,
        on_value=record.on_value,
        interval_low=record.interval_low,
        interval_high=record.interval_high,
        confidence_level=record.confidence_level,
        sample_size=record.sample_size,
        blind_on_preferred=record.blind_on_preferred,
        blind_off_preferred=record.blind_off_preferred,
        blind_ties=record.blind_ties,
        thresholds=thresholds,
    )


def qualifies(record: PopiImpactRecord, thresholds: PopiImpactThresholds) -> bool:
    """Whether a record allows a mint now, under its own and today's thresholds."""
    return (
        is_mintable(record.outcome, record.blind_result)
        and _assess_record(record, thresholds).mintable
    )


def impact_label(outcome: str, blind_result: str) -> str:
    if outcome == "gain":
        return "Measured gain"
    if outcome == "neutral":
        if blind_result == "preferred":
            return "No measurable drop, preferred in blind comparison"
        return "No measurable drop"
    if outcome == "harm":
        return "Measured drop"
    return "Impact not measured"


def impact_summary(
    record: PopiImpactRecord | None, *, show_slug: bool = True
) -> PopiImpactSummary:
    """Public label for a feature. No record means the impact was not measured.

    ``show_slug=False`` hides the name of a feature that may not be announced yet.
    """
    if record is None:
        return PopiImpactSummary(
            outcome="not_measured", label=impact_label("not_measured", "not_run")
        )
    return PopiImpactSummary(
        outcome=record.outcome,  # type: ignore[arg-type]
        label=impact_label(record.outcome, record.blind_result),
        feature_slug=record.feature_slug if show_slug else None,
    )


def receipt_impact_summary(
    receipt: PopiReceipt, records: Mapping[FeatureKey, PopiImpactRecord]
) -> PopiImpactSummary:
    """Current label for an agent receipt, from a test of the receipt's own source."""
    record = records.get((receipt.submission_id, receipt.feature_slug))
    if record is not None and record.source_sha256 != receipt.source_sha256:
        record = None
    return impact_summary(record)


def record_to_row(
    record: PopiImpactRecord, *, superseded_by_id: UUID | None
) -> PopiImpactRecordRow:
    return PopiImpactRecordRow(
        impact_record_id=record.impact_record_id,
        submission_id=record.submission_id,
        source_sha256=record.source_sha256,
        feature_slug=record.feature_slug,
        evaluation_id=record.evaluation_id,
        receipt_id=record.receipt_id,
        metric=record.metric,
        sample_size=record.sample_size,
        off_value=record.off_value,
        on_value=record.on_value,
        effect=round(record.on_value - record.off_value, _ROUNDING),
        interval_low=record.interval_low,
        interval_high=record.interval_high,
        confidence_level=record.confidence_level,
        blind_on_preferred=record.blind_on_preferred,
        blind_off_preferred=record.blind_off_preferred,
        blind_ties=record.blind_ties,
        blind_result=record.blind_result,  # type: ignore[arg-type]
        eval_set_commitment=record.eval_set_commitment,
        code_revision=record.code_revision,
        outcome=record.outcome,  # type: ignore[arg-type]
        outcome_detail=_assess_record(
            record, PopiImpactThresholds.model_validate(record.thresholds_json)
        ).detail,
        label=impact_label(record.outcome, record.blind_result),
        mintable=superseded_by_id is None
        and is_mintable(record.outcome, record.blind_result),
        thresholds=PopiImpactThresholds.model_validate(record.thresholds_json),
        settings_version=record.settings_version,
        supersedes_id=record.supersedes_id,
        superseded_by_id=superseded_by_id,
        correction_reason=record.correction_reason,
        recorded_by=record.recorded_by,
        created_at=record.created_at,
    )


async def load_current_records(
    session: AsyncSession, submission_ids: Collection[str]
) -> dict[FeatureKey, PopiImpactRecord]:
    """Newest record per feature for the given submissions."""
    if not submission_ids:
        return {}
    newer = aliased(PopiImpactRecord)
    rows = (
        await session.scalars(
            select(PopiImpactRecord)
            .where(
                PopiImpactRecord.submission_id.in_(set(submission_ids)),
                ~select(newer.impact_record_id)
                .where(newer.supersedes_id == PopiImpactRecord.impact_record_id)
                .exists(),
            )
            .order_by(PopiImpactRecord.created_at, PopiImpactRecord.impact_record_id)
        )
    ).all()
    return {(r.submission_id, r.feature_slug): r for r in rows}


async def _lock_current_record(
    session: AsyncSession, key: FeatureKey
) -> PopiImpactRecord | None:
    """Newest record for one feature, locked against a concurrent correction."""
    while True:
        record = (await load_current_records(session, [key[0]])).get(key)
        if record is None:
            return None
        await session.execute(
            select(PopiImpactRecord.impact_record_id)
            .where(PopiImpactRecord.impact_record_id == record.impact_record_id)
            .with_for_update()
        )
        successor = await session.scalar(
            select(PopiImpactRecord.impact_record_id).where(
                PopiImpactRecord.supersedes_id == record.impact_record_id
            )
        )
        if successor is None:
            return record


async def record_impact(
    session: AsyncSession,
    payload: PopiImpactRecordRequest,
    *,
    thresholds: PopiImpactThresholds,
    settings_version: int,
    now: datetime | None = None,
) -> PopiImpactRecordRow:
    """Append one on/off result for an agent feature. Nothing is overwritten."""
    if payload.receipt_id is not None:
        receipt = await session.get(PopiReceipt, payload.receipt_id)
        if receipt is None:
            raise HTTPException(status_code=404, detail="PoPI receipt not found")
        track, submission_id = receipt.track, receipt.submission_id
        source_sha256, feature_slug = receipt.source_sha256, receipt.feature_slug
        if payload.feature_slug not in (None, feature_slug):
            raise HTTPException(
                status_code=422,
                detail=f"feature_slug must match the receipt: {feature_slug!r}",
            )
    else:
        evaluation = await session.get(PopiEvaluation, payload.evaluation_id)
        if evaluation is None:
            raise HTTPException(status_code=404, detail="PoPI evaluation not found")
        if evaluation.superseded_at is not None:
            raise HTTPException(
                status_code=409,
                detail="PoPI evaluation is superseded; use the current evaluation",
            )
        track, submission_id = evaluation.track, evaluation.submission_id
        source_sha256 = evaluation.source_sha256
        assert payload.feature_slug is not None  # enforced by the wire model
        feature_slug = payload.feature_slug
    if track != "agent":
        raise HTTPException(
            status_code=422, detail="impact records apply to the agent track only"
        )
    expected_phrase = f"RECORD POPI IMPACT {feature_slug}"
    if payload.confirmation != expected_phrase:
        raise HTTPException(
            status_code=400,
            detail=f"confirmation must match exact phrase: {expected_phrase!r}",
        )

    current = await _lock_current_record(session, (submission_id, feature_slug))
    current_id = current.impact_record_id if current is not None else None
    if payload.supersedes_id != current_id:
        raise HTTPException(
            status_code=409,
            detail=(
                "this feature has no impact record to replace; omit supersedes_id"
                if current_id is None
                else f"this feature already has a current impact record; set "
                f"supersedes_id to {current_id} and give a correction_reason"
            ),
        )

    blind = payload.blind_comparison
    assessment = assess_impact(
        off_value=payload.off_value,
        on_value=payload.on_value,
        interval_low=payload.interval_low,
        interval_high=payload.interval_high,
        confidence_level=payload.confidence_level,
        sample_size=payload.sample_size,
        blind_on_preferred=blind.on_preferred if blind else None,
        blind_off_preferred=blind.off_preferred if blind else None,
        blind_ties=blind.ties if blind else None,
        thresholds=thresholds,
    )
    record = PopiImpactRecord(
        impact_record_id=uuid4(),
        submission_id=submission_id,
        source_sha256=source_sha256,
        feature_slug=feature_slug,
        evaluation_id=payload.evaluation_id,
        receipt_id=payload.receipt_id,
        metric=payload.metric,
        sample_size=payload.sample_size,
        off_value=payload.off_value,
        on_value=payload.on_value,
        interval_low=payload.interval_low,
        interval_high=payload.interval_high,
        confidence_level=payload.confidence_level,
        blind_on_preferred=blind.on_preferred if blind else None,
        blind_off_preferred=blind.off_preferred if blind else None,
        blind_ties=blind.ties if blind else None,
        eval_set_commitment=payload.eval_set_commitment,
        code_revision=payload.code_revision,
        outcome=assessment.outcome,
        blind_result=assessment.blind_result,
        thresholds_json=thresholds.model_dump(mode="json"),
        settings_version=settings_version,
        supersedes_id=payload.supersedes_id,
        correction_reason=payload.correction_reason,
        recorded_by=payload.actor,
        created_at=now or datetime.now(UTC),
    )
    session.add(record)
    try:
        await session.flush()
    except IntegrityError as exc:
        raise HTTPException(
            status_code=409,
            detail="another impact record for this feature was just added; reload it",
        ) from exc
    return record_to_row(record, superseded_by_id=None)


async def list_impact_records(
    session: AsyncSession,
    *,
    submission_id: str | None,
    feature_slug: str | None,
    include_superseded: bool,
    limit: int,
    offset: int,
) -> PopiImpactRecordPage:
    newer = aliased(PopiImpactRecord)
    stmt = select(PopiImpactRecord, newer.impact_record_id).outerjoin(
        newer, newer.supersedes_id == PopiImpactRecord.impact_record_id
    )
    if submission_id is not None:
        stmt = stmt.where(PopiImpactRecord.submission_id == submission_id)
    if feature_slug is not None:
        stmt = stmt.where(PopiImpactRecord.feature_slug == feature_slug)
    if not include_superseded:
        stmt = stmt.where(newer.impact_record_id.is_(None))
    count = int(
        await session.scalar(select(func.count()).select_from(stmt.subquery())) or 0
    )
    rows = (
        await session.execute(
            stmt.order_by(
                PopiImpactRecord.created_at.desc(),
                PopiImpactRecord.impact_record_id.desc(),
            )
            .limit(limit)
            .offset(offset)
        )
    ).all()
    return PopiImpactRecordPage(
        items=[record_to_row(r, superseded_by_id=newer_id) for r, newer_id in rows],
        count=count,
        limit=limit,
        offset=offset,
    )


async def require_mintable_impact(
    session: AsyncSession,
    *,
    submission_id: str,
    source_sha256: str,
    feature_slug: str,
    override_reason: str | None,
    override_confirmation: str | None,
    thresholds: PopiImpactThresholds,
) -> PopiImpactRecord | None:
    """Enforce the impact rule for a new agent receipt.

    Returns the current record for this source. It may be absent or failing only
    when the operator gave an explicit override.
    """
    record = await _lock_current_record(session, (submission_id, feature_slug))
    problem: str | None = None
    if record is None:
        problem = "no impact record exists for this submission and feature"
    elif record.source_sha256 != source_sha256:
        problem = "the impact record was measured on a different source_sha256"
    elif not is_mintable(record.outcome, record.blind_result):
        problem = (
            f"the current impact record is {record.outcome!r}: "
            f"{_assess_record(record, thresholds).detail}"
        )
    else:
        # A record made under looser settings must also meet today's settings.
        today = _assess_record(record, thresholds)
        if not today.mintable:
            problem = (
                f"the impact record does not meet the current thresholds: "
                f"{today.outcome!r}, {today.detail}"
            )

    if override_reason is None:
        if problem is not None:
            raise HTTPException(
                status_code=409,
                detail=(
                    f"agent receipt needs a measured impact: {problem}. Record an "
                    "on/off result first, or override with a public reason"
                ),
            )
        return record

    if problem is None:
        raise HTTPException(
            status_code=409,
            detail="the impact record already qualifies; mint without an override",
        )
    expected_phrase = f"OVERRIDE POPI IMPACT {feature_slug}"
    if override_confirmation != expected_phrase:
        raise HTTPException(
            status_code=400,
            detail=(
                "impact_override_confirmation must match exact phrase: "
                f"{expected_phrase!r}"
            ),
        )
    if record is not None and record.source_sha256 != source_sha256:
        return None
    return record
