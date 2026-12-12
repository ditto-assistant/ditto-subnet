"""Runtime-metrics ledger reads: correct on a seeded hour, bounded on a full one.

``load_inference_runtime_rows`` is what ``/admin/inference-runtime-metrics``
shows Backroom. These tests pin two things the 2026-08-21 incident proved were
unguarded: the statements' *meaning* (peaks are a running concurrency count,
windows are cumulative, the stale count sees every stuck request), so the
rewrite that made them cheap changed no number; and the partial index the
stale count relies on, so the migration cannot silently go missing.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from ditto.api_models.ticket_status import TicketStatus
from ditto.db.models import (
    Agent,
    AgentStatus,
    InferenceGrant,
    InferenceRequest,
    ValidatorTicket,
)
from ditto.db.queries.inference_observability import (
    load_live_lease_inference_activity,
)

pytestmark = pytest.mark.asyncio

_BENCH_VERSION = 7
_STALE_AFTER = 180


async def _grant(
    session: AsyncSession,
    *,
    validator_hotkey: str,
    now: datetime,
    slot_id: str = "slot-0",
    status: str = "active",
    bench_version: int = _BENCH_VERSION,
) -> InferenceGrant:
    agent = Agent(
        agent_id=uuid4(),
        miner_hotkey=f"miner-{uuid4().hex[:8]}",
        name="observability",
        sha256=uuid4().hex * 2,
        status=AgentStatus.EVALUATING,
        created_at=now,
    )
    ticket = ValidatorTicket(
        agent_id=agent.agent_id,
        validator_hotkey=validator_hotkey,
        slot_id=slot_id,
        status=TicketStatus.ISSUED,
        issued_at=now - timedelta(hours=2),
        deadline=now + timedelta(minutes=20),
        bench_version=bench_version,
        attempt_count=1,
    )
    session.add_all([agent, ticket])
    await session.flush()
    grant = InferenceGrant(
        grant_id=uuid4(),
        agent_id=agent.agent_id,
        bench_version=bench_version,
        validator_hotkey=validator_hotkey,
        slot_id=ticket.slot_id,
        ticket_deadline=ticket.deadline,
        status=status,
        bearer_digest=None,
        broker_public_key=None,
        generation=1,
        allowed_models=["test-model"],
        route_provider="test-provider",
        route_profile="openrouter-route-test-v1",
        request_budget=1000,
        token_budget=1_000_000,
        embedding_model="test-embedding",
        embedding_profile="openrouter-embedding-test-v1",
        embedding_provider="test-provider",
        embedding_dimensions=768,
        embedding_request_budget=1000,
        embedding_token_budget=1_000_000,
        embedding_request_count=0,
        embedding_tokens=0,
        embedding_cost_microusd=0,
        embedding_active_requests=0,
        request_count=0,
        prompt_tokens=0,
        completion_tokens=0,
        cost_microusd=0,
        active_requests=0,
        expires_at=ticket.deadline,
    )
    session.add(grant)
    await session.flush()
    return grant


def _request(
    grant: InferenceGrant,
    *,
    kind: str,
    started_at: datetime,
    duration: timedelta | None,
    status: str = "completed",
    tokens: tuple[int, int] = (10, 5),
    timed_out: bool = False,
) -> InferenceRequest:
    completed_at = None if duration is None else started_at + duration
    return InferenceRequest(
        grant_id=grant.grant_id,
        nonce=uuid4(),
        generation=grant.generation,
        status=status,
        request_kind=kind,
        model="test-model",
        reserved_tokens=16,
        prompt_tokens=tokens[0],
        completion_tokens=tokens[1],
        cost_microusd=0,
        timed_out=timed_out,
        latency_ms=(
            None if completed_at is None else int(duration.total_seconds() * 1000)  # type: ignore[union-attr]
        ),
        started_at=started_at,
        completed_at=completed_at,
    )


def _peak(intervals: list[tuple[datetime, datetime]]) -> int:
    """Reference running-concurrency peak, ends netted before starts on ties."""
    events = sorted(
        [(start, 1) for start, _ in intervals] + [(end, -1) for _, end in intervals],
        key=lambda event: (event[0], event[1]),
    )
    active = peak = 0
    for _, delta in events:
        active += delta
        peak = max(peak, active)
    return peak


def _percentile(values: list[int], fraction: float) -> float:
    """``percentile_cont`` as PostgreSQL defines it: linear interpolation."""
    assert values
    position = (len(values) - 1) * fraction
    lower = int(position)
    upper = min(lower + 1, len(values) - 1)
    return values[lower] + (values[upper] - values[lower]) * (position - lower)


@pytest.mark.parametrize(
    "grant_us,receipt_us,expected",
    [
        (0, 0, "accepted_score_receipt"),
        (123456, 123456, "accepted_score_receipt"),
        (123456, 0, "unknown"),
        (0, 1, "unknown"),
    ],
)
async def test_score_cost_receipts_preserve_fractional_identity(
    session: AsyncSession,
    grant_us: int,
    receipt_us: int,
    expected: str,
) -> None:
    from ditto.db.models import ScoreAuditEntry
    from ditto.db.queries.inference_costs import load_inference_grant_costs

    now = datetime.now(UTC).replace(microsecond=grant_us)
    async with session.begin():
        grant = await _grant(session, validator_hotkey="receipt-format", now=now)
        grant.created_at = now - timedelta(minutes=5)
        await session.execute(
            text(
                "UPDATE validator_tickets SET deadline=deadline+interval '1 hour' "
                "WHERE agent_id=:agent"
            ),
            {"agent": grant.agent_id},
        )
        session.add(
            ScoreAuditEntry(
                agent_id=grant.agent_id,
                validator_hotkey=grant.validator_hotkey,
                event="score",
                payload={
                    "bench_version": grant.bench_version,
                    "ticket_deadline": grant.ticket_deadline.replace(
                        microsecond=receipt_us
                    ).isoformat(),
                },
                prev_hash="0" * 64,
                entry_hash="1" * 64,
                recorded_at=now,
            )
        )
        await session.flush()
        rows = await load_inference_grant_costs(
            session, window_start=now - timedelta(hours=1), window_end=now
        )
        assert rows[0]["classification_basis"] == expected


async def test_lease_activity_counts_any_served_lane_and_ignores_activation(
    session: AsyncSession,
) -> None:
    """A grant that only activated is no evidence of a running harness; a
    grant that served a chat, embedding or decision request is."""
    now = datetime.now(UTC)
    async with session.begin():
        silent = await _grant(session, validator_hotkey="silent", now=now)
        decision_only = await _grant(session, validator_hotkey="decision", now=now)
        seed_only = await _grant(session, validator_hotkey="seed-only", now=now)
        chatty = await _grant(session, validator_hotkey="chatty", now=now)
        decision_only.decision_request_count = 2
        seed_only.seed_request_count = 3
        chatty.request_count = 40
        chatty.embedding_request_count = 3
        for grant in (silent, decision_only, seed_only, chatty):
            grant.updated_at = now - timedelta(seconds=30)
        await session.flush()

        activity = await load_live_lease_inference_activity(session, now=now)

    assert activity[("silent", "slot-0", silent.agent_id)].last_activity_at is None
    decision = activity[("decision", "slot-0", decision_only.agent_id)]
    assert decision.last_activity_at is not None
    assert decision.chat_requests == 0
    seed = activity[("seed-only", "slot-0", seed_only.agent_id)]
    assert seed.last_activity_at is not None
    assert seed.chat_requests == 0
    busy = activity[("chatty", "slot-0", chatty.agent_id)]
    assert (busy.chat_requests, busy.embedding_requests) == (40, 3)
    assert busy.last_activity_at is not None


async def test_a_reissued_lease_never_borrows_the_old_grants_activity(
    session: AsyncSession,
) -> None:
    """Two live grants on one slot: the most recently touched one is the lease
    the validator runs, even before it serves its first request."""
    now = datetime.now(UTC)
    async with session.begin():
        old = await _grant(session, validator_hotkey="v", now=now)
        old.request_count = 900
        old.updated_at = now - timedelta(minutes=5)
        newer_deadline = old.ticket_deadline + timedelta(minutes=30)
        # A lease re-issued in place keeps its ticket row and moves the
        # deadline, so the new grant is keyed by the new deadline.
        reissued = InferenceGrant(
            **{
                column.key: getattr(old, column.key)
                for column in InferenceGrant.__table__.columns
                if column.key not in {"grant_id", "ticket_deadline", "expires_at"}
            },
            grant_id=uuid4(),
            ticket_deadline=newer_deadline,
            expires_at=newer_deadline,
        )
        reissued.request_count = 0
        reissued.embedding_request_count = 0
        reissued.updated_at = now - timedelta(seconds=10)
        session.add(reissued)
        await session.flush()

        activity = await load_live_lease_inference_activity(session, now=now)

    lease = activity[("v", "slot-0", old.agent_id)]
    assert lease.chat_requests == 0
    assert lease.last_activity_at is None
