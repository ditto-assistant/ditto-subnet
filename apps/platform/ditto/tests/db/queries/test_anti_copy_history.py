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
    AgentStatus,
    EvaluationPayment,
    Score,
)
from ditto.db.queries.scores import (
    list_anti_copy_history,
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
