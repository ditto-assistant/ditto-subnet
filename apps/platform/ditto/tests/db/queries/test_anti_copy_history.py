"""The unreduced generation history the copy gate attributes holds with.

``list_eligible_ledger`` keeps one representative row per attested payment
owner. That is correct for ranking and wrong for copy attribution: the rows it
discards are exactly the ones that answer "who had this code first". red-dragon
v18 was held as a duplicate of an owner with two submissions total because
red-dragon's own v17 -- which had carried the shared module set for two days --
never survived owner reduction into the gate's view.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from ditto.db.models import (
    Agent,
    AgentKingship,
    AgentStatus,
    EvaluationPayment,
    Score,
)
from ditto.db.queries.scores import (
    list_anti_copy_history,
    list_eligible_ledger,
    list_owner_anti_copy_history,
)

pytestmark = pytest.mark.asyncio

_BENCH = 8
_BASE = datetime(2026, 8, 9, 15, 49, 16, tzinfo=UTC)


async def _generation(
    session: AsyncSession,
    *,
    name: str,
    hotkey: str,
    coldkey: str | None,
    created_at: datetime,
    composites: tuple[float, ...] = (0.90, 0.91, 0.92),
    status: AgentStatus = AgentStatus.SCORED,
    bench_version: int = _BENCH,
    content_fingerprint: dict | None = None,
) -> UUID:
    agent_id = uuid4()
    session.add(
        Agent(
            agent_id=agent_id,
            miner_hotkey=hotkey,
            name=name,
            sha256=f"{agent_id.hex}{agent_id.hex}",
            size_bytes=524288,
            status=status,
            created_at=created_at,
            content_fingerprint=content_fingerprint,
            normalized_source_hash=f"nsh-{name}",
        )
    )
    await session.flush()
    if coldkey is not None:
        session.add(
            EvaluationPayment(
                block_hash=f"0x{agent_id.hex}",
                extrinsic_index=0,
                agent_id=agent_id,
                miner_hotkey=hotkey,
                miner_coldkey=coldkey,
                amount_rao=1,
                dest_address="5Destination",
                timestamp=created_at,
            )
        )
    for index, composite in enumerate(composites):
        session.add(
            Score(
                agent_id=agent_id,
                validator_hotkey=f"validator-{index}",
                bench_version=bench_version,
                run_id=f"{name}-{index}",
                signature="ab" * 64,
                seed=42,
                composite=composite,
                tool_mean=composite,
                memory_mean=composite,
                median_ms=500,
                n=114,
                generated_at=created_at + timedelta(minutes=index),
                created_at=created_at + timedelta(minutes=index),
                updated_at=created_at + timedelta(minutes=index),
            )
        )
    await session.flush()
    return agent_id


async def test_history_keeps_every_generation_the_ledger_reduces_away(
    session: AsyncSession,
) -> None:
    """The red-dragon shape: one owner, several generations, one ledger row."""
    v17 = await _generation(
        session,
        name="red-dragon-v17",
        hotkey="5DcpbvmTro",
        coldkey="5HgisASb3W",
        created_at=_BASE,
        composites=(0.92, 0.93, 0.94),
    )
    v18 = await _generation(
        session,
        name="red-dragon-v18",
        hotkey="5DcpbvmTro",
        coldkey="5HgisASb3W",
        created_at=_BASE + timedelta(days=1),
        composites=(0.94, 0.95, 0.96),
    )
    # Second hotkey on the same payment coldkey -- the kingbear pair.
    kingbear = await _generation(
        session,
        name="kingbear-mem-v1",
        hotkey="5KingbearHk",
        coldkey="5HgisASb3W",
        created_at=_BASE - timedelta(days=15),
        composites=(0.88, 0.89, 0.90),
    )

    ledger = await list_eligible_ledger(session, bench_version=_BENCH)
    history = await list_anti_copy_history(
        session, bench_version=_BENCH, before=_BASE + timedelta(days=2)
    )

    # One row survives owner reduction for the whole coldkey; all three are in
    # the history, which is the entire point of this query.
    assert len({row.agent_id for row in ledger}) == 1
    assert {row.agent_id for row in history} == {v17, v18, kingbear}


async def test_history_is_bounded_by_upload_chronology(
    session: AsyncSession,
) -> None:
    """Later rows are dead weight: every consumer compares upload order."""
    earlier = await _generation(
        session,
        name="earlier",
        hotkey="5Earlier",
        coldkey="5EarlierCold",
        created_at=_BASE,
    )
    await _generation(
        session,
        name="later",
        hotkey="5Later",
        coldkey="5LaterCold",
        created_at=_BASE + timedelta(hours=2),
    )

    history = await list_anti_copy_history(
        session, bench_version=_BENCH, before=_BASE + timedelta(hours=1)
    )
    assert [row.agent_id for row in history] == [earlier]


async def test_history_carries_the_moderation_columns(
    session: AsyncSession,
) -> None:
    """Fingerprints and payment provenance must survive, or nothing matches."""
    sketch = {"v": 2, "k": 256, "card": 3, "m": ["a", "b", "c"], "corpus": "kit-v2"}
    agent_id = await _generation(
        session,
        name="fingerprinted",
        hotkey="5Fingerprinted",
        coldkey="5FingerprintedCold",
        created_at=_BASE,
        content_fingerprint=sketch,
    )

    (row,) = await list_anti_copy_history(
        session, bench_version=_BENCH, before=_BASE + timedelta(hours=1)
    )
    assert row.agent_id == agent_id
    assert row.content_fingerprint == sketch
    assert row.normalized_source_hash == "nsh-fingerprinted"
    assert row.miner_coldkey == "5FingerprintedCold"
    assert row.first_seen.replace(tzinfo=UTC) == _BASE
    # Median of the three validator composites, same rule as the ledger.
    assert row.composite == pytest.approx(0.91)


async def test_history_excludes_unscored_and_other_eras(
    session: AsyncSession,
) -> None:
    """Held, banned and cross-version rows are not part of the pool.

    A held artifact is precisely one whose provenance is unresolved, so it must
    not silently become the named source of someone else's hold.
    """
    scored = await _generation(
        session,
        name="scored",
        hotkey="5Scored",
        coldkey="5ScoredCold",
        created_at=_BASE,
    )
    await _generation(
        session,
        name="held",
        hotkey="5Held",
        coldkey="5HeldCold",
        created_at=_BASE,
        status=AgentStatus.ATH_PENDING_REVIEW,
    )
    await _generation(
        session,
        name="other-era",
        hotkey="5OtherEra",
        coldkey="5OtherEraCold",
        created_at=_BASE,
        bench_version=_BENCH - 1,
    )

    history = await list_anti_copy_history(
        session, bench_version=_BENCH, before=_BASE + timedelta(hours=1)
    )
    assert [row.agent_id for row in history] == [scored]


async def test_released_king_alibi_pool_reads_live_and_banned_kings_only(
    session: AsyncSession,
) -> None:
    """The copy gate's public-release alibi needs kings the scored pool omits.

    Source release covers ``scored``, ``live`` and ``banned`` kings. A king that
    is live now, or was banned after its source went public, is in neither
    scored-only pool, but its source is still public. The alibi read returns
    exactly those kings, never a non-king and never a scored row (already in
    the default pool).
    """
    live_king = await _generation(
        session,
        name="live-king",
        hotkey="5LiveKing",
        coldkey="5LiveOwner",
        created_at=_BASE,
        status=AgentStatus.LIVE,
    )
    banned_king = await _generation(
        session,
        name="banned-king",
        hotkey="5BannedKing",
        coldkey="5BannedOwner",
        created_at=_BASE,
        status=AgentStatus.BANNED,
    )
    scored_king = await _generation(
        session,
        name="scored-king",
        hotkey="5ScoredKing",
        coldkey="5ScoredOwner",
        created_at=_BASE,
    )
    await _generation(
        session,
        name="banned-never-king",
        hotkey="5BannedPlain",
        coldkey="5PlainOwner",
        created_at=_BASE,
        status=AgentStatus.BANNED,
    )
    for agent_id in (live_king, banned_king, scored_king):
        session.add(AgentKingship(agent_id=agent_id, first_crowned_at=_BASE))
    await session.flush()

    default_pool = await list_anti_copy_history(
        session, bench_version=_BENCH, before=_BASE + timedelta(hours=1)
    )
    alibi_pool = await list_anti_copy_history(
        session,
        bench_version=_BENCH,
        before=_BASE + timedelta(hours=1),
        statuses=(AgentStatus.LIVE, AgentStatus.BANNED),
        kings_only=True,
    )

    assert {row.agent_id for row in default_pool} == {scored_king}
    assert {row.agent_id for row in alibi_pool} == {live_king, banned_king}


async def test_released_king_alibi_pool_spans_earlier_bench_eras(
    session: AsyncSession,
) -> None:
    """A king released on an earlier bench version is still public.

    The default read stays era-scoped (see
    ``test_history_excludes_unscored_and_other_eras``); the kings-only alibi
    read must not be, or a king that reigned on bench N-1 can never account
    for a bench-N candidate's match.
    """
    earlier_era_king = await _generation(
        session,
        name="earlier-era-king",
        hotkey="5EraKing",
        coldkey="5EraOwner",
        created_at=_BASE,
        status=AgentStatus.LIVE,
        bench_version=_BENCH - 1,
    )
    earlier_era_scored_king = await _generation(
        session,
        name="earlier-era-scored-king",
        hotkey="5EraScoredKing",
        coldkey="5EraScoredOwner",
        created_at=_BASE,
        composites=(0.70, 0.80),
        bench_version=_BENCH - 1,
    )
    for agent_id in (earlier_era_king, earlier_era_scored_king):
        session.add(AgentKingship(agent_id=agent_id, first_crowned_at=_BASE))
    await session.flush()

    default_pool = await list_anti_copy_history(
        session, bench_version=_BENCH, before=_BASE + timedelta(hours=1)
    )
    alibi_pool = await list_anti_copy_history(
        session,
        bench_version=_BENCH,
        before=_BASE + timedelta(hours=1),
        statuses=(AgentStatus.SCORED, AgentStatus.LIVE, AgentStatus.BANNED),
        kings_only=True,
    )

    assert default_pool == []
    # One median row per agent even with an even score count.
    assert sorted(row.agent_id for row in alibi_pool) == sorted(
        [earlier_era_king, earlier_era_scored_king]
    )


async def test_owner_anti_copy_history_spans_eras_live_and_inflight_clean_statuses(
    session: AsyncSession,
) -> None:
    """Owner lineage history sees earlier-era, live, and in-flight clean uploads."""
    owner_hk = "5OwnerLineageHotkeyA"
    sibling_hk = "5OwnerSiblingHotkeyA"
    linked_hk = "5OwnerLinkedHotkeyA"
    owner_ck = "5OwnerLineageColdA"
    other_hk = "5OtherOwnerHotkeyB"
    other_ck = "5OtherOwnerColdB"

    # Clean earlier same-owner generations that list_anti_copy_history misses:
    earlier_era_scored = await _generation(
        session,
        name="lineage-prev-era",
        hotkey=owner_hk,
        coldkey=owner_ck,
        created_at=_BASE - timedelta(days=5),
        status=AgentStatus.SCORED,
        bench_version=_BENCH - 1,
    )
    live_champion = await _generation(
        session,
        name="lineage-live",
        hotkey=owner_hk,
        coldkey=owner_ck,
        created_at=_BASE - timedelta(days=2),
        status=AgentStatus.LIVE,
        bench_version=_BENCH - 1,
    )
    inflight_evaluating = await _generation(
        session,
        name="lineage-evaluating",
        hotkey=owner_hk,
        coldkey=owner_ck,
        created_at=_BASE - timedelta(hours=2),
        composites=(),
        status=AgentStatus.EVALUATING,
    )
    screening_passed = await _generation(
        session,
        name="lineage-screened",
        hotkey=owner_hk,
        coldkey=owner_ck,
        created_at=_BASE - timedelta(hours=1),
        composites=(),
        status=AgentStatus.SCREENING_PASSED,
    )
    same_coldkey_sibling = await _generation(
        session,
        name="lineage-same-coldkey",
        hotkey=sibling_hk,
        coldkey=owner_ck,
        created_at=_BASE - timedelta(days=3),
        status=AgentStatus.SCORED,
        bench_version=_BENCH - 1,
    )
    linked_hotkey_prior = await _generation(
        session,
        name="lineage-linked-hk",
        hotkey=linked_hk,
        coldkey="5RotatedColdA",
        created_at=_BASE - timedelta(days=4),
        status=AgentStatus.SCORED,
        bench_version=_BENCH - 1,
    )
    candidate_id = await _generation(
        session,
        name="lineage-current",
        hotkey=owner_hk,
        coldkey=owner_ck,
        created_at=_BASE,
        composites=(),
        status=AgentStatus.EVALUATING,
    )

    # Rows that MUST be excluded (non-clean statuses, later upload, other owner):
    for status_name, status_val in (
        ("banned", AgentStatus.BANNED),
        ("rejected", AgentStatus.REJECTED),
        ("quarantined", AgentStatus.QUARANTINED),
        ("held", AgentStatus.ATH_PENDING_REVIEW),
        ("failed", AgentStatus.SCREENING_FAILED),
        ("uploaded", AgentStatus.UPLOADED),
        ("screening", AgentStatus.SCREENING),
    ):
        await _generation(
            session,
            name=f"lineage-{status_name}",
            hotkey=owner_hk,
            coldkey=owner_ck,
            created_at=_BASE - timedelta(hours=3),
            composites=(),
            status=status_val,
        )
    await _generation(
        session,
        name="lineage-later",
        hotkey=owner_hk,
        coldkey=owner_ck,
        created_at=_BASE + timedelta(minutes=5),
        status=AgentStatus.SCORED,
        bench_version=_BENCH,
    )
    await _generation(
        session,
        name="other-owner-scored",
        hotkey=other_hk,
        coldkey=other_ck,
        created_at=_BASE - timedelta(days=1),
        status=AgentStatus.SCORED,
        bench_version=_BENCH,
    )

    # Confirm the default bench-scoped history misses all six owner generations.
    default_history = await list_anti_copy_history(
        session, bench_version=_BENCH, before=_BASE
    )
    assert {row.agent_id for row in default_history}.isdisjoint(
        {
            earlier_era_scored,
            live_champion,
            inflight_evaluating,
            screening_passed,
            same_coldkey_sibling,
            linked_hotkey_prior,
        }
    )

    owner_rows = await list_owner_anti_copy_history(
        session,
        miner_hotkey=owner_hk,
        miner_coldkey=owner_ck,
        linked_owner_hotkeys=frozenset({linked_hk}),
        before=_BASE,
        exclude_agent_id=candidate_id,
    )
    assert {row.agent_id for row in owner_rows} == {
        earlier_era_scored,
        live_champion,
        inflight_evaluating,
        screening_passed,
        same_coldkey_sibling,
        linked_hotkey_prior,
    }
