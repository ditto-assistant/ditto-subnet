"""Which accepted PoPI work an operator decided not to reward.

A decline belongs to one submission, so a later version of the same agent starts
fresh. It never enters the capability catalog, which is the only prior art the
council sees, and it does not change the council's verdict.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Collection, Sequence
from dataclasses import dataclass, field

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ditto.api_models.popi import PopiRewardDecisionRow, PopiRewardDecline
from ditto.db.models import PopiRewardDecision

SubmissionKey = tuple[str, str]
"""``(track, submission_id)``."""


@dataclass
class RewardDecisions:
    """The decision log of one submission, folded to what is in force."""

    log: list[PopiRewardDecision] = field(default_factory=list)
    active: dict[str | None, PopiRewardDecision] = field(default_factory=dict)

    def add(self, row: PopiRewardDecision) -> None:
        self.log.append(row)
        if row.action == "decline":
            self.active[row.feature_slug] = row
        else:
            self.active.pop(row.feature_slug, None)

    @property
    def whole(self) -> bool:
        return None in self.active

    def blocks(self, feature_slug: str) -> bool:
        return self.whole or feature_slug in self.active


NONE = RewardDecisions()


async def load(
    session: AsyncSession, submission_ids: Collection[str]
) -> dict[SubmissionKey, RewardDecisions]:
    if not submission_ids:
        return {}
    rows = await session.scalars(
        select(PopiRewardDecision)
        .where(PopiRewardDecision.submission_id.in_(set(submission_ids)))
        .order_by(PopiRewardDecision.id)
    )
    found: defaultdict[SubmissionKey, RewardDecisions] = defaultdict(RewardDecisions)
    for row in rows:
        found[(row.track, row.submission_id)].add(row)
    return dict(found)


async def lock(session: AsyncSession, *, track: str, submission_id: str) -> None:
    """Serialize declines and mints for one submission until the transaction ends."""
    await session.execute(
        select(
            func.pg_advisory_xact_lock(
                func.hashtextextended(f"popi-reward:{track}:{submission_id}", 0)
            )
        )
    )


async def require_not_declined(
    session: AsyncSession, *, track: str, submission_id: str, feature_slug: str
) -> None:
    await lock(session, track=track, submission_id=submission_id)
    decisions = (await load(session, [submission_id])).get((track, submission_id), NONE)
    if decisions.blocks(feature_slug):
        scope = "submission" if decisions.whole else "feature"
        raise HTTPException(
            status_code=409,
            detail=(
                f"an operator declined the reward for this {scope}; "
                "undo the decline before minting"
            ),
        )


def public_declines(
    decisions: RewardDecisions, *, show_slug: bool, withheld: str | None = None
) -> list[PopiRewardDecline]:
    return [
        PopiRewardDecline(
            label="Not rewarded" if slug is None else "One feature not rewarded",
            covers="submission" if slug is None else "feature",
            feature_slug=slug if show_slug else None,
            public_reason=withheld or row.public_reason or "",
            decided_at=row.created_at,
        )
        for slug, row in decisions.active.items()
    ]


def log_rows(log: Sequence[PopiRewardDecision]) -> list[PopiRewardDecisionRow]:
    return [
        PopiRewardDecisionRow.model_validate(row, from_attributes=True) for row in log
    ]
