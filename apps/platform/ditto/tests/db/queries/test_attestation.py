"""Tests for :mod:`ditto.db.queries.attestation`.

Includes the load-bearing ownership tests: a mutually signed owner link gives
the linked hotkeys one emission position while preserving their rows.
"""

from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from ditto.api_models.agent_status import AgentStatus
from ditto.db.models import Agent, EvaluationPayment
from ditto.db.queries.attestation import (
    AttestationReplayedError,
    list_attestations_for_hotkey,
    list_linked_hotkeys,
    record_attestation,
    revoke_attestation,
)
from ditto.db.queries.benchmark_rollout import MIN_SCOREABLE_BENCH_VERSION
from ditto.db.queries.scores import (
    MIN_ELIGIBLE_CASES,
    upsert_score,
)

_NETUID = 118
_A = "5AAAaT8U7LVwnnJNUU8VL1XEipicatoaDVVq7cHo227gogVZm"
_B = "5BBBeW46xGXgs5mUiveU4sbTyGBzmstUspZC92UhjJM694ty"
_C = "5CCCvaEF5zXb26Fz9rcQpDWS57CtERHpNehXCPcNoHGKutQY"
_VALIDATOR = "5CiPPseXPECbkjWCa6MnjNokrgYjMqmKndv2rSnekmSK2DjL"
# SS58-shaped witnesses that sort below and above every fixture hotkey, so the
# fixture validator stays the lower-median row of a full quorum.
_QUORUM_WITNESSES = ("5" + "1" * 47, "5" + "z" * 47)

_ISSUED = datetime(2026, 7, 26, 12, 0, 0, tzinfo=UTC)


async def _attest(
    session: AsyncSession,
    *,
    a: str,
    b: str,
    netuid: int = _NETUID,
    lo_kind: str = "hotkey",
    hi_kind: str = "hotkey",
    nonce: UUID | None = None,
):
    """Record a link. Signature verification is covered separately; these tests
    exercise the relational invariants."""
    lo, hi = (a, b) if a <= b else (b, a)
    async with session.begin():
        return await record_attestation(
            session,
            netuid=netuid,
            hotkey_lo=lo,
            hotkey_hi=hi,
            nonce=nonce or uuid4(),
            issued_at=_ISSUED,
            lo_key_kind=lo_kind,
            lo_signer=lo,
            lo_signature="ab" * 64,
            hi_key_kind=hi_kind,
            hi_signer=hi,
            hi_signature="cd" * 64,
        )


class TestRecordAttestation:
    async def test_replayed_nonce_is_rejected(self, session: AsyncSession) -> None:
        """The replay guard: a captured attestation cannot be submitted twice."""
        nonce = uuid4()
        lo, hi = (_A, _B) if _A <= _B else (_B, _A)
        async with session.begin():
            await record_attestation(
                session,
                netuid=_NETUID,
                hotkey_lo=lo,
                hotkey_hi=hi,
                nonce=nonce,
                issued_at=_ISSUED,
                lo_key_kind="hotkey",
                lo_signer=lo,
                lo_signature="ab" * 64,
                hi_key_kind="hotkey",
                hi_signer=hi,
                hi_signature="cd" * 64,
            )
        lo2, hi2 = (_A, _C) if _A <= _C else (_C, _A)
        with pytest.raises(AttestationReplayedError, match="nonce"):
            async with session.begin():
                await record_attestation(
                    session,
                    netuid=_NETUID,
                    hotkey_lo=lo2,
                    hotkey_hi=hi2,
                    nonce=nonce,  # same nonce, different pair
                    issued_at=_ISSUED,
                    lo_key_kind="hotkey",
                    lo_signer=lo2,
                    lo_signature="ab" * 64,
                    hi_key_kind="hotkey",
                    hi_signer=hi2,
                    hi_signature="cd" * 64,
                )

    async def test_lost_race_on_active_pair_is_a_replay(
        self, session: AsyncSession, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A concurrent duplicate passes both pre-insert SELECTs, then loses at
        the partial unique index; it must surface as a replay (409), not 500."""
        await _attest(session, a=_A, b=_B)
        monkeypatch.setattr(session, "scalar", AsyncMock(return_value=None))
        with pytest.raises(AttestationReplayedError, match="already links"):
            await _attest(session, a=_A, b=_B)

    async def test_lost_race_on_nonce_is_a_replay(
        self, session: AsyncSession, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        nonce = uuid4()
        await _attest(session, a=_A, b=_B, nonce=nonce)
        monkeypatch.setattr(session, "scalar", AsyncMock(return_value=None))
        with pytest.raises(AttestationReplayedError, match="nonce"):
            await _attest(session, a=_A, b=_C, nonce=nonce)

    async def test_reversed_pair_is_the_same_link(self, session: AsyncSession) -> None:
        """Canonical ordering means a pair cannot be linked twice by swapping."""
        await _attest(session, a=_A, b=_B)
        with pytest.raises(AttestationReplayedError, match="already links"):
            await _attest(session, a=_B, b=_A)

    async def test_grade_is_recorded(self, session: AsyncSession) -> None:
        await _attest(session, a=_A, b=_B, lo_kind="coldkey", hi_kind="coldkey")
        links = await list_linked_hotkeys(session, hotkey=_A, netuid=_NETUID)
        assert links[0].grade == "coldkey-coldkey"


class TestRevocation:
    async def test_revoked_link_stops_resolving(self, session: AsyncSession) -> None:
        row = await _attest(session, a=_A, b=_B)
        async with session.begin():
            await revoke_attestation(
                session,
                attestation_id=row.attestation_id,
                revoked_by=_A,
                reason="key sold",
            )
        assert await list_linked_hotkeys(session, hotkey=_A, netuid=_NETUID) == []
        assert await list_linked_hotkeys(session, hotkey=_B, netuid=_NETUID) == []

    async def test_revoked_row_is_retained_for_audit(
        self, session: AsyncSession
    ) -> None:
        """ "Was the link live when that submission was screened" is the
        question a dispute turns on, so the row is never deleted."""
        row = await _attest(session, a=_A, b=_B)
        async with session.begin():
            await revoke_attestation(
                session,
                attestation_id=row.attestation_id,
                revoked_by=_A,
                reason="key sold",
            )
        rows = await list_attestations_for_hotkey(session, hotkey=_B, netuid=_NETUID)
        assert len(rows) == 1
        assert rows[0].revoked_at is not None
        assert rows[0].revoked_reason == "key sold"

    async def test_revoking_twice_is_a_noop(self, session: AsyncSession) -> None:
        row = await _attest(session, a=_A, b=_B)
        async with session.begin():
            await revoke_attestation(
                session,
                attestation_id=row.attestation_id,
                revoked_by=_A,
                reason="first",
            )
        async with session.begin():
            again = await revoke_attestation(
                session,
                attestation_id=row.attestation_id,
                revoked_by=_A,
                reason="second",
            )
        assert again is None


async def _seed_scored_agent(
    session: AsyncSession,
    *,
    miner: str,
    coldkey: str,
    composite: float,
    created_at: datetime,
) -> Agent:
    agent = Agent(
        agent_id=uuid4(),
        miner_hotkey=miner,
        name=f"agent-{miner[-4:]}",
        sha256=uuid4().hex + uuid4().hex,
        size_bytes=524288,
        status=AgentStatus.SCORED,
        created_at=created_at,
    )
    async with session.begin():
        session.add(agent)
        await session.flush()
        session.add(
            EvaluationPayment(
                block_hash=f"0x{agent.agent_id.hex}",
                extrinsic_index=0,
                agent_id=agent.agent_id,
                miner_hotkey=miner,
                miner_coldkey=coldkey,
                amount_rao=1,
                dest_address="5Destination",
                timestamp=created_at,
            )
        )
        # A full quorum: authority ledger reads omit sub-quorum rows.
        for quorum_hotkey in (_VALIDATOR, *_QUORUM_WITNESSES):
            await upsert_score(
                session,
                agent_id=agent.agent_id,
                validator_hotkey=quorum_hotkey,
                run_id="run_1",
                seed=42,
                composite=composite,
                tool_mean=composite,
                memory_mean=composite,
                median_ms=500,
                n=MIN_ELIGIBLE_CASES,
                generated_at=created_at,
                bench_version=MIN_SCOREABLE_BENCH_VERSION,
            )
    return agent
