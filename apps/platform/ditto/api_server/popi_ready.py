"""Accepted agent evaluations that qualify for a PoPI receipt and have none.

Read only. Nothing here mints: an operator confirms each receipt.
"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ditto.api_models.popi import (
    PopiCouncilVerdictSummary,
    PopiCouncilVote,
    PopiMintDraft,
    PopiReadyToRewardItem,
    PopiReadyToRewardPage,
)
from ditto.api_server import popi_declines, popi_impact
from ditto.api_server.popi import load_settings
from ditto.db.models import (
    PopiCapability,
    PopiEvaluation,
    PopiImpactRecord,
    PopiReceipt,
)


def _council_verdict(evaluation: PopiEvaluation) -> PopiCouncilVerdictSummary:
    votes = [PopiCouncilVote.model_validate(v) for v in evaluation.council_votes_json]
    accepts = sum(1 for v in votes if v.verdict == "accept")
    if len(votes) >= 2 and accepts == len(votes):
        return PopiCouncilVerdictSummary(consensus="unanimous_accept", votes=votes)
    if len(votes) >= 3 and accepts > len(votes) - accepts:
        return PopiCouncilVerdictSummary(consensus="tiebreaker_accept", votes=votes)
    # The votes alone do not accept it, so an operator decided.
    return PopiCouncilVerdictSummary(consensus="human_override", votes=votes)


def _draft(evaluation: PopiEvaluation, record: PopiImpactRecord) -> PopiMintDraft:
    verdict = _council_verdict(evaluation)
    title = record.feature_slug.replace("-", " ").replace("_", " ").strip()
    summary = next(
        (v.rationale for v in verdict.votes if v.verdict == "accept"),
        evaluation.public_rationale or title,
    )
    return PopiMintDraft(
        track="agent",
        miner_coldkey=evaluation.miner_coldkey,
        miner_hotkey=evaluation.miner_hotkey,
        submission_id=evaluation.submission_id,
        source_sha256=evaluation.source_sha256,
        feature_slug=record.feature_slug,
        feature_title=title[:1].upper() + title[1:],
        feature_summary=summary,
        impact_tier=evaluation.recommended_tier,  # type: ignore[arg-type]
        council_verdict=verdict,
    )


async def build_ready_to_reward(
    session: AsyncSession, *, limit: int, offset: int
) -> PopiReadyToRewardPage:
    values, _ = await load_settings(session)
    evaluations = (
        await session.scalars(
            select(PopiEvaluation)
            .where(
                PopiEvaluation.track == "agent",
                PopiEvaluation.council_status == "accepted",
                PopiEvaluation.superseded_at.is_(None),
            )
            .order_by(
                PopiEvaluation.evaluated_at.desc(), PopiEvaluation.evaluation_id.desc()
            )
        )
    ).all()
    submissions = {e.submission_id for e in evaluations}
    records = await popi_impact.load_current_records(session, submissions)
    # A revoked receipt still counts: a second mint for the same feature is refused.
    minted = {
        (submission_id, slug)
        for submission_id, slug in (
            await session.execute(
                select(PopiReceipt.submission_id, PopiReceipt.feature_slug).where(
                    PopiReceipt.track == "agent",
                    PopiReceipt.submission_id.in_(submissions),
                )
            )
        ).tuples()
    }
    decisions = await popi_declines.load(session, submissions)
    ready: list[tuple[PopiEvaluation, PopiImpactRecord]] = []
    listed: set[popi_impact.FeatureKey] = set()
    for evaluation in evaluations:
        declined = decisions.get(
            ("agent", evaluation.submission_id), popi_declines.NONE
        )
        for key, record in records.items():
            if (
                key[0] == evaluation.submission_id
                and key not in minted
                and key not in listed
                and not declined.blocks(key[1])
                and record.source_sha256 == evaluation.source_sha256
                and popi_impact.qualifies(record, values.impact_thresholds)
            ):
                listed.add(key)
                ready.append((evaluation, record))
    page = ready[offset : offset + limit]
    entries = await session.scalars(
        select(PopiCapability).where(
            PopiCapability.slug.in_({r.feature_slug for _, r in page})
        )
    )
    catalog = {entry.slug: entry.state for entry in entries}
    return PopiReadyToRewardPage(
        items=[
            PopiReadyToRewardItem(
                evaluation_id=evaluation.evaluation_id,
                evaluated_at=evaluation.evaluated_at,
                impact=popi_impact.record_to_row(record, superseded_by_id=None),
                catalog_state=catalog.get(record.feature_slug),  # type: ignore[arg-type]
                mint_request=_draft(evaluation, record),
                confirmation=f"MINT POPI RECEIPT {record.feature_slug}",
            )
            for evaluation, record in page
        ],
        count=len(ready),
        limit=limit,
        offset=offset,
    )
