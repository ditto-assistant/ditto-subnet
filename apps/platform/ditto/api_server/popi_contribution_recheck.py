"""Daily recheck of merged contributions, and what in them needs a person.

The loop only appends checks, exactly as an operator's own check does. It never
revokes a receipt, changes a decision or touches a payout: a person decides that.
What needs attention is worked out from the stored checks, so it survives a
restart, and a loop that stops shows up as overdue checks.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Final
from uuid import UUID

from sqlalchemy import select

from ditto.api_models.popi_contributions import PopiContributionHealth
from ditto.api_server import popi_contribution_rewards as rewards
from ditto.api_server import popi_contributions as contributions
from ditto.db.models import (
    PopiContribution,
    PopiContributionCheck,
    PopiContributionDecision,
    PopiReceipt,
)

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

    from ditto.api_server.github_link import GithubLinkClient
    from ditto.chain import ChainClient

logger = logging.getLogger(__name__)

RECHECK_AFTER: Final = timedelta(hours=24)
# Half a day of failed hourly retries before a person is told.
OVERDUE_AFTER: Final = timedelta(hours=36)
WAKE_SECONDS: Final = 3600.0


@dataclass(frozen=True)
class Watched:
    """A contribution that can still get a receipt, or whose receipt is active."""

    contribution: PopiContribution
    latest: PopiContributionCheck | None
    receipt: PopiReceipt | None
    was_linked: bool
    was_signed: bool

    def since(self) -> datetime:
        """When it was last read, or registered if it never was."""
        if self.latest is None:
            return self.contribution.registered_at
        return self.latest.checked_at

    def attention(self) -> list[str]:
        return rewards.attention_codes(
            self.latest,
            self.receipt,
            was_linked=self.was_linked,
            was_signed=self.was_signed,
        )


async def watched(session: AsyncSession) -> list[Watched]:
    """Everything worth rechecking, the longest unread first."""
    last_decision = (
        select(PopiContributionDecision.contribution_id, PopiContributionDecision.kind)
        .distinct(PopiContributionDecision.contribution_id)
        .order_by(
            PopiContributionDecision.contribution_id,
            PopiContributionDecision.created_at.desc(),
            PopiContributionDecision.decision_id.desc(),
        )
        .subquery()
    )
    rows = (
        await session.execute(
            select(PopiContribution, PopiReceipt)
            .outerjoin(
                PopiReceipt,
                PopiReceipt.contribution_id == PopiContribution.contribution_id,
            )
            .outerjoin(
                last_decision,
                last_decision.c.contribution_id == PopiContribution.contribution_id,
            )
            # Settled: a revoked receipt, or a rejection with no receipt.
            .where(
                PopiReceipt.revoked_at.is_(None),
                PopiReceipt.receipt_id.is_not(None)
                | last_decision.c.kind.is_distinct_from("reject"),
            )
        )
    ).all()
    ids = [contribution.contribution_id for contribution, _ in rows]
    latest = await contributions.latest_checks(session, ids)
    history = await rewards.check_history(session, ids)
    found = [
        Watched(
            contribution,
            latest.get(contribution.contribution_id),
            receipt,
            *history.get(contribution.contribution_id, (False, False)),
        )
        for contribution, receipt in rows
    ]
    found.sort(key=lambda w: (w.since(), str(w.contribution.contribution_id)))
    return found


async def health(
    session: AsyncSession, *, now: datetime | None = None
) -> PopiContributionHealth:
    """Counts only, so a public alert can say that something is wrong but not who.

    The digest changes when the set of problems does, so an alert can tell a new
    problem from one it already reported.
    """
    at = now or datetime.now(UTC)
    items = await watched(session)
    problems = [
        f"{item.contribution.contribution_id}:{','.join(codes)}"
        for item in items
        if (codes := item.attention())
    ]
    overdue = [
        str(item.contribution.contribution_id)
        for item in items
        if at - item.since() > OVERDUE_AFTER
    ]
    return PopiContributionHealth(
        as_of=at,
        watched=len(items),
        needs_attention=len(problems),
        overdue_checks=len(overdue),
        digest=hashlib.sha256(
            "\n".join([*sorted(problems), "overdue", *sorted(overdue)]).encode()
        ).hexdigest()
        if problems or overdue
        else None,
    )


class ContributionRecheckLoop:
    """Platform-role loop that reads each watched contribution once a day."""

    def __init__(
        self,
        *,
        session_maker: async_sessionmaker[AsyncSession],
        github: GithubLinkClient,
        chain: ChainClient,
        netuid: int,
        wake_seconds: float = WAKE_SECONDS,
    ) -> None:
        self._session_maker = session_maker
        self._github = github
        self._chain = chain
        self._netuid = netuid
        self._wake_seconds = wake_seconds
        self._stop = asyncio.Event()
        self._task: asyncio.Task[None] | None = None

    async def start(self) -> None:
        if self._task is None:
            self._stop = asyncio.Event()
            self._task = asyncio.create_task(
                self._run(), name="popi-contribution-recheck"
            )

    async def aclose(self) -> None:
        self._stop.set()
        task, self._task = self._task, None
        if task is not None:
            # A check writes in one short transaction at its end, so stopping
            # one part-way leaves nothing behind and the next start repeats it.
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def sweep(self, *, now: datetime | None = None) -> int:
        """Recheck what is due, one at a time. Returns how many were recorded.

        One that fails, or a provider that is down, is logged and tried again on
        the next wake. It never becomes a recorded result.
        """
        at = now or datetime.now(UTC)
        async with self._session_maker() as session:
            due: Sequence[UUID] = [
                item.contribution.contribution_id
                for item in await watched(session)
                if item.latest is None or at - item.since() >= RECHECK_AFTER
            ]
        recorded = 0
        for contribution_id in due:
            if self._stop.is_set():
                break
            try:
                await contributions.check_contribution(
                    self._session_maker,
                    github=self._github,
                    chain=self._chain,
                    netuid=self._netuid,
                    contribution_id=contribution_id,
                )
            except Exception:
                logger.exception("contribution %s recheck failed", contribution_id)
                continue
            recorded += 1
        async with self._session_maker() as session:
            state = await health(session)
        if state.needs_attention or state.overdue_checks:
            logger.error(
                "merged contributions need a person: attention=%d overdue=%d",
                state.needs_attention,
                state.overdue_checks,
            )
        return recorded

    async def _run(self) -> None:
        while not self._stop.is_set():
            try:
                await self.sweep()
            except Exception:
                logger.exception("contribution recheck sweep failed")
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=self._wake_seconds)
            except TimeoutError:
                continue
