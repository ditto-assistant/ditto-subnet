"""Unit tests for :mod:`ditto.db.queries.audit` against SQLite-in-memory.

The append-only, hash-chained score audit log: entries link by SHA-256, replay
verifies, and any tampering (edited content or a broken link) is detectable.
"""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

from sqlalchemy.ext.asyncio import AsyncSession

from ditto.db.queries.audit import (
    EVENT_SCORE,
    append_audit_entry,
    get_audit_head,
    list_audit_entries,
    verify_audit_chain,
)

_VALIDATOR = "5GrwvaEF5zXb26Fz9rcQpDWS57CtERHpNehXCPcNoHGKutQY"
_T0 = datetime(2026, 6, 8, 12, 0, 0, tzinfo=UTC)


async def _append_score(
    session: AsyncSession, *, composite: float = 0.8, seq_hint: int = 0
) -> None:
    async with session.begin():
        await append_audit_entry(
            session,
            agent_id=uuid4(),
            validator_hotkey=_VALIDATOR,
            event=EVENT_SCORE,
            payload={"run_id": f"run_{seq_hint}", "composite": composite, "seed": 42},
            recorded_at=_T0,
        )


class TestAppendAndChain:
    async def test_head_none_when_empty(self, session: AsyncSession) -> None:
        assert await get_audit_head(session) is None


class TestTamperDetection:
    async def test_edited_payload_breaks_verification(
        self, session: AsyncSession
    ) -> None:
        for i in range(3):
            await _append_score(session, seq_hint=i)
        entries = await list_audit_entries(session)
        # Tamper: rewrite a historical entry's payload without re-hashing.
        entries[1].payload = {"run_id": "run_1", "composite": 0.999, "seed": 42}
        assert verify_audit_chain(entries) is False

    async def test_broken_link_breaks_verification(self, session: AsyncSession) -> None:
        for i in range(3):
            await _append_score(session, seq_hint=i)
        entries = await list_audit_entries(session)
        # Tamper: drop the middle entry, so seq 3's prev_hash no longer links.
        assert verify_audit_chain([entries[0], entries[2]]) is False
