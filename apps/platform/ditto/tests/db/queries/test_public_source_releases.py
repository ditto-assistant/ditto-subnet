"""Publication predicates require completed emissions before the embargo starts."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from ditto.api_models.source_disclosure import SourceDisclosure
from ditto.api_server.endpoints.public import _public_artifact_release
from ditto.db.models import Agent, AgentStatus, Score
from ditto.db.queries.artifact_release import (
    available_public_source_agent_ids,
    list_first_score_quorums,
    list_public_source_releases,
)
from ditto.db.queries.artifact_release_settings import (
    ArtifactReleasePolicy,
)
from ditto.db.queries.king_reign import (
    KingEmissionProof,
    get_king_reveal,
    record_emission_confirmed,
    record_first_crowned,
    record_weight_confirmed,
)

pytestmark = pytest.mark.asyncio

_QUORUM = 3
_PUBLIC_120H = ArtifactReleasePolicy(
    disclosure=SourceDisclosure.PUBLIC, embargo_hours=120
)
_NEVER = ArtifactReleasePolicy(disclosure=SourceDisclosure.NEVER, embargo_hours=120)
_UPLOADED = datetime(2026, 8, 4, 6, 21, 53, tzinfo=UTC)


async def _submission(
    session: AsyncSession,
    *,
    name: str,
    scores: int = _QUORUM,
    status: AgentStatus = AgentStatus.SCORED,
    crowned_at: datetime | None = None,
    emission_confirmed_at: datetime | None = None,
    weight_confirmed_at: datetime | None = None,
) -> UUID:
    agent_id = uuid4()
    session.add(
        Agent(
            agent_id=agent_id,
            miner_hotkey="5" + name[0].upper() * 47,
            name=name,
            sha256=name[0] * 64,
            size_bytes=524288,
            status=status,
            created_at=_UPLOADED,
        )
    )
    await session.flush()
    for index in range(scores):
        session.add(
            Score(
                agent_id=agent_id,
                validator_hotkey=f"validator-{index}",
                bench_version=8,
                run_id=f"{name}-{index}",
                signature="ab" * 64,
                seed=42,
                composite=0.9,
                tool_mean=0.9,
                memory_mean=0.9,
                median_ms=500,
                n=114,
                generated_at=_UPLOADED + timedelta(minutes=index),
                created_at=_UPLOADED + timedelta(minutes=index),
                updated_at=_UPLOADED + timedelta(minutes=index),
            )
        )
    await session.flush()
    if crowned_at is not None:
        await record_first_crowned(session, agent_id=agent_id, now=crowned_at)
    if weight_confirmed_at is not None:
        await record_weight_confirmed(
            session, agent_id=agent_id, now=weight_confirmed_at
        )
    if emission_confirmed_at is not None:
        await record_emission_confirmed(
            session,
            agent_id=agent_id,
            proof=KingEmissionProof(emission_confirmed_at, 100, "0xabc", 1, "digest"),
        )
    await session.flush()
    return agent_id


async def test_below_quorum_king_is_not_published(session: AsyncSession) -> None:
    agent_id = await _submission(
        session,
        name="quorumless",
        scores=2,
        crowned_at=datetime(2026, 8, 4, 8, 0, tzinfo=UTC),
        emission_confirmed_at=datetime(2026, 8, 4, 11, 46, 31, tzinfo=UTC),
    )

    assert (
        await list_public_source_releases(
            session, agent_ids=[agent_id], quorum=_QUORUM, policy=_PUBLIC_120H
        )
        == {}
    )


async def test_banned_king_is_still_published(session: AsyncSession) -> None:
    """A ban does not withhold a king's source, so it still counts as public."""
    confirmed = datetime(2026, 8, 4, 11, 46, 31, tzinfo=UTC)
    agent_id = await _submission(
        session,
        name="banned-king",
        status=AgentStatus.BANNED,
        crowned_at=datetime(2026, 8, 4, 8, 0, tzinfo=UTC),
        emission_confirmed_at=confirmed,
    )

    assert await list_public_source_releases(
        session, agent_ids=[agent_id], quorum=_QUORUM, policy=_PUBLIC_120H
    ) == {agent_id: confirmed + timedelta(hours=120)}


async def test_agrees_with_the_public_route_projection(
    session: AsyncSession,
) -> None:
    """Drift guard: two implementations of "is this downloadable", one answer.

    ``_public_artifact_release`` decides what the unauthenticated route serves;
    this query decides what the anti-copy gate treats as already-public. If they
    disagree the gate either excuses copies of private artifacts or keeps
    holding miners for public ones -- so pin them to each other rather than to a
    hand-written expectation.
    """
    confirmed = datetime(2026, 8, 4, 11, 46, 31, tzinfo=UTC)
    agent_id = await _submission(
        session,
        name="king",
        crowned_at=datetime(2026, 8, 4, 8, 0, tzinfo=UTC),
        emission_confirmed_at=confirmed,
    )
    releases = await list_public_source_releases(
        session, agent_ids=[agent_id], quorum=_QUORUM, policy=_PUBLIC_120H
    )
    available_at = releases[agent_id]

    quorum = (
        await list_first_score_quorums(session, agent_ids=[agent_id], quorum=_QUORUM)
    )[agent_id]
    reveal = (await get_king_reveal(session, agent_ids=[agent_id]))[agent_id]

    def serves(now: datetime) -> bool:
        return _public_artifact_release(
            status=AgentStatus.SCORED,
            score_quorum=quorum,
            policy=_PUBLIC_120H,
            king_reveal=reveal,
            now=now,
        ).download_available

    assert serves(available_at) is True
    assert serves(available_at - timedelta(seconds=1)) is False
    assert agent_id in await available_public_source_agent_ids(
        session, quorum=_QUORUM, policy=_PUBLIC_120H, now=available_at
    )
    assert agent_id not in await available_public_source_agent_ids(
        session,
        quorum=_QUORUM,
        policy=_PUBLIC_120H,
        now=available_at - timedelta(seconds=1),
    )

    assert agent_id in await available_public_source_agent_ids(
        session,
        quorum=_QUORUM,
        policy=_PUBLIC_120H,
        now=available_at - timedelta(seconds=1),
        include_pending=True,
    )


async def test_legacy_weights_do_not_release_or_enter_available_index(
    session: AsyncSession,
) -> None:
    confirmed = _UPLOADED + timedelta(hours=2)
    agent_id = await _submission(
        session,
        name="legacy",
        crowned_at=_UPLOADED,
        weight_confirmed_at=confirmed,
    )
    assert (
        await list_public_source_releases(
            session, agent_ids=[agent_id], quorum=_QUORUM, policy=_PUBLIC_120H
        )
        == {}
    )
    assert agent_id not in await available_public_source_agent_ids(
        session,
        quorum=_QUORUM,
        policy=_PUBLIC_120H,
        now=confirmed + timedelta(days=100),
    )
    reveal = (await get_king_reveal(session, agent_ids=[agent_id]))[agent_id]
    assert reveal.weight_confirmed_at == confirmed
    assert reveal.emission_confirmed_at is None
    quorum = (
        await list_first_score_quorums(
            session,
            agent_ids=[agent_id],
            quorum=_QUORUM,
        )
    )[agent_id]
    release = _public_artifact_release(
        status=AgentStatus.SCORED,
        score_quorum=quorum,
        policy=_PUBLIC_120H,
        king_reveal=reveal,
        now=confirmed + timedelta(days=100),
    )
    assert release.download_available is False
    assert release.available_at is None
    assert release.status == "embargoed"


@pytest.mark.parametrize("policy", [_PUBLIC_120H, _NEVER])
async def test_actual_publication_survives_policy_pause_and_agent_suspension(
    session: AsyncSession,
    policy: ArtifactReleasePolicy,
) -> None:
    from ditto.db.models import ArtifactFetchAudit
    from ditto.db.queries.artifact_fetch_audit import ENDPOINT_PUBLIC_ARTIFACT

    agent_id = await _submission(session, name="published", status=AgentStatus.BANNED)
    first_fetch = _UPLOADED + timedelta(hours=1)
    for offset in (0, 2):
        session.add(
            ArtifactFetchAudit(
                agent_id=agent_id,
                endpoint=ENDPOINT_PUBLIC_ARTIFACT,
                requester_kind="public",
                artifact_sha256="p" * 64,
                fetched_at=first_fetch + timedelta(hours=offset),
            )
        )
    await session.flush()
    assert await list_public_source_releases(
        session,
        agent_ids=[agent_id],
        quorum=_QUORUM,
        policy=policy,
    ) == {agent_id: first_fetch}
    # Historical publication must never reopen today's download index.
    assert agent_id not in await available_public_source_agent_ids(
        session,
        quorum=_QUORUM,
        policy=policy,
        now=first_fetch + timedelta(days=100),
    )
