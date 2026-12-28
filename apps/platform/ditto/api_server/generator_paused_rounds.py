"""Occasional rounds while PoPI's single-pass gate pauses the regular ones.

The generator ledger pays only column scores from the last ``window_days``, and
dueling seasons draw their miner columns from the same ledger. With every round
paused by ``popi_settings.single_pass_generator_gate`` both run dry once the
last scored round leaves the window. ``paused_round_interval_days`` lets one
ordinary round through every so many days. It is a normal round in every
respect (commitment, fresh secret seed, column selection, panel, scoring,
reveal); only how often it may open differs.

**The stop.** At ``paused_round_interval_days = 0`` (shipped) the gate is
absolute, exactly as before the setting existed. Setting it back to 0 stops a
round under way too: no further panel run is leased, a committed round is void
at its opening, and a running one closes at its last epoch on whatever was
reported. Turning the gate off instead resumes regular rounds.

**The bounds.** Within any ``paused_round_interval_days``:

* a scored (or unchanged and skipped) round closes the interval, and
* at most :data:`MAX_SPENDING_ROUNDS` rounds may lease panel runs, so a round
  that ended void is retried once and never in a loop. A round that leased
  nothing spent nothing and does not count.

A round leases no further panel run once its metered inference reaches
``paused_round_max_cost_usd``. Runs already leased finish, each inside its own
grant budget, so the total can pass the limit by what those still spend. The
frontier oracle's one run per round is outside the limit: its answers settle a
score that already counts.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import TYPE_CHECKING

from sqlalchemy import exists, func, select

from ditto.db.models import GeneratorRound, GeneratorRoundAttempt, InferenceGrant

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from ditto.api_models.generator import GeneratorCompetitionSettings

MAX_SPENDING_ROUNDS = 2
"""Rounds per interval that may lease panel runs: one, and one retry."""
_IN_FLIGHT = ("generating", "running", "scoring")


def paused_rounds_enabled(settings: GeneratorCompetitionSettings) -> bool:
    return settings.paused_round_interval_days > 0


async def paused_round_blocker(
    session: AsyncSession, settings: GeneratorCompetitionSettings, *, now: datetime
) -> str | None:
    """Why no round may open under the gate now, or None when one is due."""
    if not paused_rounds_enabled(settings):
        return "paused_round_interval_days is 0"
    days = settings.paused_round_interval_days
    since = now - timedelta(days=days)
    in_flight = await session.scalar(
        select(GeneratorRound.round_index)
        .where(GeneratorRound.status.in_(_IN_FLIGHT))
        .order_by(GeneratorRound.round_index)
        .limit(1)
    )
    if in_flight is not None:
        return f"round {in_flight} is in flight"
    # A skipped round is never scored; closing it carried its source forward.
    measured = func.coalesce(GeneratorRound.scored_at, GeneratorRound.closed_at)
    measured_at = await session.scalar(
        select(func.max(measured)).where(
            GeneratorRound.status.in_(("scored", "skipped")), measured > since
        )
    )
    if measured_at is not None:
        due = measured_at + timedelta(days=days)
        return (
            f"the last round was measured {measured_at:%Y-%m-%d %H:%M} UTC; "
            f"the next is due {due:%Y-%m-%d %H:%M} UTC"
        )
    spent = await session.scalar(
        select(func.count())
        .select_from(GeneratorRound)
        .where(
            GeneratorRound.opened_at > since,
            exists().where(
                GeneratorRoundAttempt.round_index == GeneratorRound.round_index
            ),
        )
    )
    if int(spent or 0) >= MAX_SPENDING_ROUNDS:
        return (
            f"{spent} rounds ran panel agents in the last {days} day(s) and none "
            "was scored"
        )
    return None


async def round_cost_microusd(session: AsyncSession, row: GeneratorRound) -> int:
    """Metered inference of every panel run leased for ``row`` so far."""
    return int(
        await session.scalar(
            select(
                func.sum(
                    InferenceGrant.cost_microusd
                    + InferenceGrant.embedding_cost_microusd
                    + InferenceGrant.decision_cost_microusd
                )
            )
            .join(
                GeneratorRoundAttempt,
                (GeneratorRoundAttempt.agent_id == InferenceGrant.agent_id)
                & (
                    GeneratorRoundAttempt.validator_hotkey
                    == InferenceGrant.validator_hotkey
                )
                & (
                    GeneratorRoundAttempt.ticket_deadline
                    == InferenceGrant.ticket_deadline
                ),
            )
            .where(
                GeneratorRoundAttempt.round_index == row.round_index,
                GeneratorRoundAttempt.kind == "panel",
                InferenceGrant.bench_version == row.bench_version,
            )
        )
        or 0
    )


async def paused_round_over_cost(
    session: AsyncSession, settings: GeneratorCompetitionSettings, row: GeneratorRound
) -> bool:
    limit = settings.paused_round_max_cost_usd * 1_000_000
    return await round_cost_microusd(session, row) >= limit
