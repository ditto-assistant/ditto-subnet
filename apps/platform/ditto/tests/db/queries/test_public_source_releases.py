"""Publication predicates require completed emissions before the embargo starts."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession

from ditto.api_models.source_disclosure import SourceDisclosure
from ditto.api_server.endpoints.public import _public_artifact_release
from ditto.db.models import (
    Agent,
    AgentStatus,
    Score,
)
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
from ditto.tests.source_release_fixtures import (
    record_collected_proof,
    set_release_policy_history,
)

pytestmark = pytest.mark.asyncio

_QUORUM = 3
_PUBLIC_120H = ArtifactReleasePolicy(
    disclosure=SourceDisclosure.PUBLIC, embargo_hours=120
)
_NEVER = ArtifactReleasePolicy(disclosure=SourceDisclosure.NEVER, embargo_hours=120)
_UPLOADED = datetime(2026, 8, 4, 6, 21, 53, tzinfo=UTC)


@pytest_asyncio.fixture(autouse=True)
async def _no_seeded_policy(session: AsyncSession) -> None:
    await set_release_policy_history(session)


async def _released_at(session: AsyncSession, agent_id: UUID) -> datetime | None:
    releases = await list_public_source_releases(
        session, agent_ids=[agent_id], quorum=_QUORUM
    )
    return releases.get(agent_id)


async def _submission(
    session: AsyncSession,
    *,
    name: str,
    scores: int = _QUORUM,
    status: AgentStatus = AgentStatus.SCORED,
    crowned_at: datetime | None = None,
    emission_confirmed_at: datetime | None = None,
    emission_recorded_at: datetime | None = None,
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
        await record_collected_proof(
            session,
            agent_id=agent_id,
            confirmed_at=emission_confirmed_at,
            recorded_at=emission_recorded_at,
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
        await list_public_source_releases(session, agent_ids=[agent_id], quorum=_QUORUM)
        == {}
    )


async def test_banned_king_is_still_published(session: AsyncSession) -> None:
    """A ban does not withhold a king's source, so it still counts as public."""
    await set_release_policy_history(session, (_UPLOADED, "public", 120))
    confirmed = datetime(2026, 8, 4, 11, 46, 31, tzinfo=UTC)
    agent_id = await _submission(
        session,
        name="banned-king",
        status=AgentStatus.BANNED,
        crowned_at=datetime(2026, 8, 4, 8, 0, tzinfo=UTC),
        emission_confirmed_at=confirmed,
    )

    assert await list_public_source_releases(
        session, agent_ids=[agent_id], quorum=_QUORUM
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
    await set_release_policy_history(session, (_UPLOADED, "public", 120))
    confirmed = datetime(2026, 8, 4, 11, 46, 31, tzinfo=UTC)
    agent_id = await _submission(
        session,
        name="king",
        crowned_at=datetime(2026, 8, 4, 8, 0, tzinfo=UTC),
        emission_confirmed_at=confirmed,
    )
    releases = await list_public_source_releases(
        session, agent_ids=[agent_id], quorum=_QUORUM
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
        await list_public_source_releases(session, agent_ids=[agent_id], quorum=_QUORUM)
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
    ) == {agent_id: first_fetch}
    # Historical publication must never reopen today's download index.
    assert agent_id not in await available_public_source_agent_ids(
        session,
        quorum=_QUORUM,
        policy=policy,
        now=first_fetch + timedelta(days=100),
    )


_PUBLIC = "public"
_WITHHELD = "never"
_CONFIRMED = _UPLOADED + timedelta(hours=2)
_OPENED = _CONFIRMED + timedelta(hours=48)


class TestReleaseHistory:
    """A release that opened under one revision stays a fact under the next."""

    async def _king(self, session: AsyncSession, **kwargs: Any) -> UUID:
        kwargs.setdefault("emission_confirmed_at", _CONFIRMED)
        return await _submission(session, name="king", crowned_at=_UPLOADED, **kwargs)

    @pytest.mark.parametrize("later", [(_PUBLIC, 8760), (_WITHHELD, 48)])
    async def test_later_tightening_does_not_undo_a_release(
        self, session: AsyncSession, later: tuple[str, int]
    ) -> None:
        """The 2026-12-23 incident: a year-long embargo, set as a stopgap,
        made every king released under 48 hours look unreleased."""
        agent_id = await self._king(session)
        await set_release_policy_history(
            session,
            (_UPLOADED, _PUBLIC, 48),
            (_OPENED + timedelta(hours=1), *later),
        )
        assert await _released_at(session, agent_id) == _OPENED

    @pytest.mark.parametrize("later", [(_PUBLIC, 8760), (_WITHHELD, 48)])
    async def test_clock_still_running_at_the_change_never_opened(
        self, session: AsyncSession, later: tuple[str, int]
    ) -> None:
        agent_id = await self._king(session)
        await set_release_policy_history(
            session, (_UPLOADED, _PUBLIC, 48), (_OPENED, *later)
        )
        released = await _released_at(session, agent_id)
        assert released == (
            _CONFIRMED + timedelta(hours=8760) if later[0] == _PUBLIC else None
        )

    async def test_shortened_embargo_opens_no_earlier_than_its_revision(
        self, session: AsyncSession
    ) -> None:
        shortened = _CONFIRMED + timedelta(hours=100)
        agent_id = await self._king(session)
        await set_release_policy_history(
            session, (_UPLOADED, _PUBLIC, 8760), (shortened, _PUBLIC, 24)
        )
        assert await _released_at(session, agent_id) == shortened

    async def test_release_waits_for_public_policy_to_resume(
        self, session: AsyncSession
    ) -> None:
        resumed = _OPENED + timedelta(days=9)
        agent_id = await self._king(session)
        await set_release_policy_history(
            session, (_UPLOADED, _WITHHELD, 48), (resumed, _PUBLIC, 48)
        )
        assert await _released_at(session, agent_id) == resumed

    async def test_built_in_default_counts_before_the_first_revision(
        self, session: AsyncSession
    ) -> None:
        agent_id = await self._king(session)
        await set_release_policy_history(
            session, (_OPENED + timedelta(hours=1), _WITHHELD, 48)
        )
        assert await _released_at(session, agent_id) == _OPENED

    async def test_late_proof_does_not_backdate_a_release(
        self, session: AsyncSession
    ) -> None:
        """The collector can attribute a payout days after it. The route
        served nothing until then, so nothing was public."""
        recorded = _OPENED + timedelta(days=5)
        agent_id = await self._king(session, emission_recorded_at=recorded)
        await set_release_policy_history(session, (_UPLOADED, _PUBLIC, 48))
        assert await _released_at(session, agent_id) == recorded
        # Withheld before the proof arrived: never public at all.
        await set_release_policy_history(
            session,
            (_UPLOADED, _PUBLIC, 48),
            (recorded - timedelta(hours=1), _WITHHELD, 48),
        )
        assert await _released_at(session, agent_id) is None

    async def test_out_of_order_proof_keeps_the_release_it_started(
        self, session: AsyncSession
    ) -> None:
        """An earlier payout attributed later moves the anchor, not history."""
        agent_id = await self._king(session)
        await record_collected_proof(
            session,
            agent_id=agent_id,
            confirmed_at=_CONFIRMED - timedelta(hours=1),
            recorded_at=_OPENED + timedelta(days=3),
        )
        await set_release_policy_history(
            session,
            (_UPLOADED, _PUBLIC, 48),
            (_OPENED + timedelta(hours=1), _WITHHELD, 48),
        )
        assert await _released_at(session, agent_id) == _OPENED

    async def test_anchor_without_a_recorded_proof_is_not_a_release(
        self, session: AsyncSession
    ) -> None:
        agent_id = await self._king(session, emission_confirmed_at=None)
        await record_emission_confirmed(
            session,
            agent_id=agent_id,
            proof=KingEmissionProof(_CONFIRMED, 100, "0xabc", 1, "digest"),
        )
        assert await _released_at(session, agent_id) is None

    async def test_every_copy_check_sees_the_earlier_release(
        self, session: AsyncSession
    ) -> None:
        from ditto.db.queries.copy_hold_reference import (
            derive_reference_public_release,
        )
        from ditto.db.queries.unreleased_copy import released_agent_ids

        agent_id = await self._king(session)
        stopgap = _OPENED + timedelta(days=1)
        await set_release_policy_history(
            session, (_UPLOADED, _PUBLIC, 48), (stopgap, _PUBLIC, 8760)
        )
        fork_uploaded = stopgap + timedelta(hours=1)
        assert await released_agent_ids(session, at=fork_uploaded) == [agent_id]
        assert await released_agent_ids(session, at=_OPENED) == []
        reference = await derive_reference_public_release(
            session, reference_agent_id=agent_id, held_uploaded_at=fork_uploaded
        )
        assert reference.public_before_upload is True
        assert reference.published_at == _OPENED
        early = await derive_reference_public_release(
            session,
            reference_agent_id=agent_id,
            held_uploaded_at=_OPENED - timedelta(minutes=1),
        )
        assert early.public_before_upload is False


class TestPipelinePaused:
    """#2704: a stalled emission collector reads as a paused pipeline, publicly."""

    _NETUID = 118
    _NOW = datetime(2026, 8, 6, 12, 0, tzinfo=UTC)

    async def _cursor(self, session: AsyncSession, *, age: timedelta) -> datetime:
        from ditto.db.models import SourceEmissionCollectorCursor

        updated_at = self._NOW - age
        session.add(
            SourceEmissionCollectorCursor(
                netuid=self._NETUID,
                block=9_200_000,
                block_hash="0x" + "ab" * 32,
                updated_at=updated_at,
            )
        )
        await session.flush()
        return updated_at

    async def _snapshot(
        self, session: AsyncSession, statuses: dict[UUID, AgentStatus]
    ) -> dict:
        from ditto.api_server.endpoints.public import _artifact_release_snapshot

        return await _artifact_release_snapshot(
            session,
            statuses=statuses,
            now=self._NOW,
            policy=_PUBLIC_120H,
            netuid=self._NETUID,
        )

    async def _three(self, session: AsyncSession) -> dict[UUID, AgentStatus]:
        crowned = datetime(2026, 8, 5, 8, 0, tzinfo=UTC)
        awaiting = await _submission(session, name="awaiting", crowned_at=crowned)
        earned = await _submission(
            session,
            name="earned",
            crowned_at=crowned,
            emission_confirmed_at=crowned + timedelta(hours=1),
        )
        uncrowned = await _submission(session, name="uncrowned")
        return {
            awaiting: AgentStatus.SCORED,
            earned: AgentStatus.SCORED,
            uncrowned: AgentStatus.SCORED,
        }

    async def test_stalled_cursor_marks_only_the_crowned_unearned_row(
        self, session: AsyncSession
    ) -> None:
        from ditto.db.queries.source_emission_collector import (
            SOURCE_EMISSION_CURSOR_STALL_SECONDS,
        )

        statuses = await self._three(session)
        awaiting, earned, uncrowned = statuses
        since = await self._cursor(
            session,
            age=timedelta(seconds=SOURCE_EMISSION_CURSOR_STALL_SECONDS + 60),
        )
        releases = await self._snapshot(session, statuses)

        assert releases[awaiting].status == "embargoed"
        assert releases[awaiting].pipeline_paused is True
        assert releases[awaiting].pipeline_paused_since == since
        # The pause never changes the status, the clock or the download.
        assert releases[awaiting].available_at is None
        assert releases[awaiting].download_available is False
        # Past the stage the collector gates, or never eligible: no pause.
        for agent_id in (earned, uncrowned):
            assert releases[agent_id].pipeline_paused is False
            assert releases[agent_id].pipeline_paused_since is None

    async def test_current_or_missing_cursor_is_not_a_pause(
        self, session: AsyncSession
    ) -> None:
        from ditto.api_server.endpoints.public import _artifact_release_snapshot

        statuses = await self._three(session)
        awaiting = next(iter(statuses))
        # No cursor yet: the collector has not started, not a stall.
        assert (await self._snapshot(session, statuses))[
            awaiting
        ].pipeline_paused is False
        await self._cursor(session, age=timedelta(minutes=30))
        assert (await self._snapshot(session, statuses))[
            awaiting
        ].pipeline_paused is False
        # A caller that passes no netuid reads no cursor (old behaviour).
        unread = await _artifact_release_snapshot(
            session, statuses=statuses, now=self._NOW, policy=_PUBLIC_120H
        )
        assert unread[awaiting].pipeline_paused is False

    async def test_cursor_is_read_only_when_a_row_can_pause(
        self, session: AsyncSession, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from ditto.api_server.endpoints import public
        from ditto.db.queries.source_emission_collector import (
            SOURCE_EMISSION_CURSOR_STALL_SECONDS,
        )

        statuses = await self._three(session)
        awaiting, earned, uncrowned = statuses
        await self._cursor(
            session,
            age=timedelta(seconds=SOURCE_EMISSION_CURSOR_STALL_SECONDS + 60),
        )
        reads: list[int] = []
        real = public.source_release_pipeline_paused_since

        async def counted(*args, **kwargs):
            reads.append(1)
            return await real(*args, **kwargs)

        monkeypatch.setattr(public, "source_release_pipeline_paused_since", counted)
        # Nothing awaiting winner emissions: earned and never-crowned rows.
        await self._snapshot(
            session, {earned: statuses[earned], uncrowned: statuses[uncrowned]}
        )
        # A withholding policy: every row is withheld, none can pause.
        withheld = await public._artifact_release_snapshot(
            session,
            statuses=statuses,
            now=self._NOW,
            policy=_NEVER,
            netuid=self._NETUID,
        )
        assert reads == []
        assert withheld[awaiting].pipeline_paused is False

        releases = await self._snapshot(session, statuses)
        assert reads == [1]
        assert releases[awaiting].pipeline_paused is True

    async def test_admin_and_public_share_the_stall_predicate(self) -> None:
        from ditto.db.queries.source_emission_collector import (
            SOURCE_EMISSION_CURSOR_STALL_SECONDS,
            source_emission_cursor_stalled,
        )

        edge = self._NOW - timedelta(seconds=SOURCE_EMISSION_CURSOR_STALL_SECONDS)
        assert source_emission_cursor_stalled(edge, self._NOW) is False
        assert (
            source_emission_cursor_stalled(edge - timedelta(seconds=1), self._NOW)
            is True
        )
