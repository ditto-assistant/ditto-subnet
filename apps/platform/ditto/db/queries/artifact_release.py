"""Derive retroactive public-source release times from accepted scores."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import and_, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ditto.api_models.agent_status import AgentStatus
from ditto.db.models import (
    Agent,
    AgentKingship,
    ArtifactFetchAudit,
    Score,
    SourceEmissionPayout,
    SourceEmissionPayoutResolution,
)
from ditto.db.queries.artifact_fetch_audit import ENDPOINT_PUBLIC_ARTIFACT
from ditto.db.queries.artifact_release_settings import (
    ArtifactReleasePolicy,
    ArtifactReleasePolicyPeriod,
    artifact_release_policy_periods,
)
from ditto.db.queries.king_reign import get_king_reveal


@dataclass(frozen=True)
class ArtifactScoreQuorum:
    """The first benchmark-version quorum completed by one submission."""

    agent_id: UUID
    bench_version: int
    finalized_at: datetime


def _as_utc(value: datetime) -> datetime:
    """Normalize SQLite's naive timestamps to the Postgres UTC contract."""
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


async def list_first_score_quorums(
    session: AsyncSession,
    *,
    agent_ids: list[UUID] | set[UUID] | tuple[UUID, ...],
    quorum: int,
) -> dict[UUID, ArtifactScoreQuorum]:
    """Return each agent's earliest completed same-version score quorum.

    ``Score.created_at`` is the platform-controlled first-insert time. It does
    not move when a validator re-scores the same agent/version, so the third
    row is a stable, retroactive record of when 3/3 was first reached. Scores
    from different benchmark versions never combine into a quorum.

    Invariant this depends on: no code path deletes and re-inserts a score row
    (``upsert_score`` updates in place). A delete + insert would move
    ``created_at`` and silently shift a published release time.
    """
    if not agent_ids:
        return {}

    ranked = (
        select(
            Score.agent_id.label("agent_id"),
            Score.bench_version.label("bench_version"),
            Score.created_at.label("created_at"),
            func.row_number()
            .over(
                partition_by=(Score.agent_id, Score.bench_version),
                order_by=(Score.created_at.asc(), Score.validator_hotkey.asc()),
            )
            .label("score_number"),
        )
        .where(Score.agent_id.in_(agent_ids))
        .subquery()
    )
    rows = (
        await session.execute(
            select(
                ranked.c.agent_id,
                ranked.c.bench_version,
                ranked.c.created_at,
            )
            .where(ranked.c.score_number == quorum)
            .order_by(
                ranked.c.created_at.asc(),
                ranked.c.bench_version.asc(),
                ranked.c.agent_id.asc(),
            )
        )
    ).all()

    result: dict[UUID, ArtifactScoreQuorum] = {}
    for agent_id, bench_version, finalized_at in rows:
        result.setdefault(
            agent_id,
            ArtifactScoreQuorum(
                agent_id=agent_id,
                bench_version=int(bench_version),
                finalized_at=_as_utc(finalized_at),
            ),
        )
    return result


# Statuses whose king source the public routes release. A ban does not withhold
# a king's source; the crown, verified completed winner emissions for the exact
# submission, and the embargo still gate it. Rejected submissions never release.
SOURCE_RELEASE_STATUSES = frozenset(
    {AgentStatus.SCORED, AgentStatus.LIVE, AgentStatus.BANNED}
)


async def list_public_source_releases(
    session: AsyncSession,
    *,
    agent_ids: list[UUID] | set[UUID] | tuple[UUID, ...],
    quorum: int,
) -> dict[UUID, datetime]:
    """Publication evidence for anti-copy review, never download authorization.

    The earlier of two facts: when a release first opened under any policy
    revision (:func:`list_eligible_source_releases`), and the first recorded
    public handoff of the exact artifact. Both survive a later longer embargo
    or ``disclosure = never``. Only the exact artifact SHA and unauthenticated
    public artifact route count; private operator/validator reads do not.
    Callers must compare the returned time with the candidate's upload time.
    Missing audit records do not prove publication, and legacy weight-only
    confirmations remain insufficient without an actual public fetch receipt.
    """
    releases = await list_eligible_source_releases(
        session, agent_ids=agent_ids, quorum=quorum
    )
    if not agent_ids:
        return releases
    rows = (
        await session.execute(
            select(ArtifactFetchAudit.agent_id, func.min(ArtifactFetchAudit.fetched_at))
            .join(Agent, Agent.agent_id == ArtifactFetchAudit.agent_id)
            .where(
                ArtifactFetchAudit.agent_id.in_(agent_ids),
                ArtifactFetchAudit.endpoint == ENDPOINT_PUBLIC_ARTIFACT,
                ArtifactFetchAudit.requester_kind == "public",
                ArtifactFetchAudit.requester_id.is_(None),
                ArtifactFetchAudit.artifact_sha256 == Agent.sha256,
            )
            .group_by(ArtifactFetchAudit.agent_id)
        )
    ).all()
    for agent_id, fetched_at in rows:
        published_at = _as_utc(fetched_at)
        releases[agent_id] = min(releases.get(agent_id, published_at), published_at)
    return releases


@dataclass(frozen=True)
class EmissionConfirmation:
    """One proof the release clock ran from, and when Platform recorded it."""

    confirmed_at: datetime
    """The clock's anchor: the embargo counts from here."""
    recorded_at: datetime
    """The route could not serve the source before this, whatever the anchor."""


def first_release_opening(
    periods: Sequence[ArtifactReleasePolicyPeriod],
    confirmations: Sequence[EmissionConfirmation],
    *,
    quorum_at: datetime,
) -> datetime | None:
    """The earliest time any policy revision actually let the source out.

    Under a public revision in force over ``[start, end)`` the route starts
    serving at the latest of the revision's start, the embargo's end, the
    confirmation being recorded and the score quorum. That counts only when it
    falls before ``end``: a clock still running when the operator lengthened
    the embargo or withheld source never opened. The revision in force now has
    no end, so its opening can lie in the future; callers compare it with an
    upload time.
    """
    openings: list[datetime] = []
    for period in periods:
        if not period.policy.releases_publicly:
            continue
        embargo = timedelta(hours=period.policy.embargo_hours)
        for confirmation in confirmations:
            opened = max(
                confirmation.confirmed_at + embargo,
                confirmation.recorded_at,
                quorum_at,
            )
            if period.start is not None:
                opened = max(opened, period.start)
            if period.end is None or opened < period.end:
                openings.append(opened)
    return min(openings) if openings else None


async def _emission_confirmations(
    session: AsyncSession, confirmed: dict[UUID, datetime]
) -> dict[UUID, list[EmissionConfirmation]]:
    """The proofs each confirmed king's release clock can have run from.

    ``emission_confirmed_at`` is a payout block's time, but the collector can
    attribute that payout days later, and an out-of-order proof can move the
    anchor to an earlier block after the fact. So this reads two proofs per
    king: the first one recorded, which started the clock, and the one behind
    the current anchor. Each keeps its own recording time.

    A king with no recorded proof gets none and so no release: when the route
    could first serve it is unknown.
    """
    proof = SourceEmissionPayoutResolution
    payout = SourceEmissionPayout
    matching = and_(
        proof.agent_id.in_(confirmed), proof.artifact_sha256 == Agent.sha256
    )
    first = (
        select(
            proof.agent_id,
            proof.netuid,
            proof.block_hash,
            proof.created_at,
        )
        .join(Agent, Agent.agent_id == proof.agent_id)
        .where(matching)
        .distinct(proof.agent_id)
        .order_by(proof.agent_id, proof.created_at, proof.block_hash)
        .subquery()
    )
    out: dict[UUID, list[EmissionConfirmation]] = {}
    for agent_id, recorded_at, block_timestamp in await session.execute(
        select(
            first.c.agent_id,
            first.c.created_at,
            payout.proof[("receipt", "block_timestamp")].as_float(),
        ).outerjoin(
            payout,
            and_(
                payout.netuid == first.c.netuid,
                payout.block_hash == first.c.block_hash,
            ),
        )
    ):
        recorded = _as_utc(recorded_at)
        out[agent_id] = [
            EmissionConfirmation(
                # A payout is never later than its recording, so without the
                # block time the recording time can only date the release late.
                confirmed_at=(
                    recorded
                    if block_timestamp is None
                    else datetime.fromtimestamp(block_timestamp, UTC)
                ),
                recorded_at=recorded,
            )
        ]
    for agent_id, recorded_at in await session.execute(
        select(proof.agent_id, proof.created_at)
        .join(Agent, Agent.agent_id == proof.agent_id)
        .join(
            AgentKingship,
            and_(
                AgentKingship.agent_id == proof.agent_id,
                AgentKingship.emission_block_hash == proof.block_hash,
            ),
        )
        .where(matching)
    ):
        out[agent_id].append(
            EmissionConfirmation(
                confirmed_at=_as_utc(confirmed[agent_id]),
                recorded_at=_as_utc(recorded_at),
            )
        )
    return out


async def list_eligible_source_releases(
    session: AsyncSession,
    *,
    agent_ids: list[UUID] | set[UUID] | tuple[UUID, ...],
    quorum: int,
) -> dict[UUID, datetime]:
    """When each agent's source first became downloadable, under any revision.

    Source release is **king-only** and its clock starts at completed winner
    emissions, not at upload or score quorum. An agent is present here only
    when it (1) completed a same-version score quorum, (2) held the crown and
    has a recorded winner-emission proof, (3) is currently in
    ``SOURCE_RELEASE_STATUSES`` (``scored``, ``live`` or ``banned``), and
    (4) its embargo ran out while a public policy revision was in force
    (:func:`first_release_opening`). Agents that never reigned -- the
    overwhelming majority -- are simply absent.

    Publication is a fact about the past, so it is read from the append-only
    revision history: a later longer embargo or ``disclosure = never`` closes
    the download route but does not make copied source unreleased again. It is
    not a download authorization; the public route reads the live policy.

    Status is read as it stands now, so an artifact that was downloadable and
    has since been rejected or reopened for review does not count. That can
    only omit a release and preserve a copy hold.
    """
    if not agent_ids:
        return {}

    # Kings first. `agent_kingship` is tiny and indexed on the primary key,
    # whereas the quorum lookup windows over every score row of every id it is
    # given -- and this runs on the score-finalization path with the whole
    # eligible ledger as input. Narrowing to confirmed kings before asking about
    # quorums keeps the expensive query proportional to the published
    # artifacts rather than to the ledger.
    reveals = await get_king_reveal(session, agent_ids=list(agent_ids))
    confirmed = {
        agent_id: reveal.emission_confirmed_at
        for agent_id, reveal in reveals.items()
        if reveal.emission_confirmed_at is not None
    }
    if not confirmed:
        return {}
    quorums = await list_first_score_quorums(
        session, agent_ids=list(confirmed), quorum=quorum
    )
    releasable = set(
        await session.scalars(
            select(Agent.agent_id).where(
                Agent.agent_id.in_(quorums),
                Agent.status.in_(SOURCE_RELEASE_STATUSES),
            )
        )
    )
    if not releasable:
        return {}
    confirmations = await _emission_confirmations(
        session, {agent_id: confirmed[agent_id] for agent_id in releasable}
    )
    periods = await artifact_release_policy_periods(session)
    releases: dict[UUID, datetime] = {}
    for agent_id, pairs in confirmations.items():
        opened = first_release_opening(
            periods, pairs, quorum_at=quorums[agent_id].finalized_at
        )
        if opened is not None:
            releases[agent_id] = opened
    return releases


async def available_public_source_agent_ids(
    session: AsyncSession,
    *,
    quorum: int,
    policy: ArtifactReleasePolicy,
    now: datetime,
    include_pending: bool = False,
) -> set[UUID]:
    """Return eligible source ids, optionally including scheduled disclosures.

    Kingship is intentionally the leading relation: it is the tiny eligibility
    ledger, while ``agents`` is the unbounded public activity history. Only the
    confirmed kings reach the score-quorum window. Pending disclosures may be
    listed without changing the download endpoint or its embargo enforcement.
    """
    if not policy.releases_publicly:
        return set()
    cutoff = now - timedelta(hours=policy.embargo_hours)
    candidates = set(
        await session.scalars(
            select(AgentKingship.agent_id)
            .join(Agent, Agent.agent_id == AgentKingship.agent_id)
            .where(
                AgentKingship.emission_confirmed_at.is_not(None),
                *(
                    []
                    if include_pending
                    else [AgentKingship.emission_confirmed_at <= cutoff]
                ),
                Agent.status.in_(SOURCE_RELEASE_STATUSES),
            )
        )
    )
    if not candidates:
        return set()
    quorums = await list_first_score_quorums(
        session, agent_ids=candidates, quorum=quorum
    )
    return set(quorums)
