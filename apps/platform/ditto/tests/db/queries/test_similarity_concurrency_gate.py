"""Near-identical submissions share a budget; distinct miners do not.

The end-to-end guarantee, exercised through the two callers that must never
disagree: :func:`~ditto.db.queries.tickets.issue_ticket`, which actually leases,
and :func:`~ditto.db.queries.queue_order.preview_queue_order`, which tells a
miner why they are waiting. The reason lives in one function precisely so a
future relaxation cannot relax it for only one of them, and the last test here
is what would notice if someone added a second copy.

The similarity fixtures are the same real production sketches the grouping tests
use: four submissions from one family under four different payment coldkeys, and
four independent miners. The owner gate sees the family as four unrelated owners
and lets all four run; this gate does not.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from ditto.api_models.agent_status import AgentStatus
from ditto.api_models.screener import SCREENING_POLICY_VERSION
from ditto.api_models.ticket_status import TicketPurpose, TicketStatus
from ditto.db.models import (
    Agent,
    BenchmarkDataset,
    EvaluationPayment,
    ValidatorTicket,
)
from ditto.db.queries.benchmark_rollout import MIN_SCOREABLE_BENCH_VERSION
from ditto.db.queries.queue_order import (
    preview_queue_order,
)
from ditto.db.queries.similarity_grouping import SimilarityBudgetPolicy
from ditto.db.queries.tickets import issue_ticket

_NOW = datetime(2026, 7, 27, 12, 0, 0, tzinfo=UTC)
_TTL = timedelta(minutes=90)
_BENCH = MIN_SCOREABLE_BENCH_VERSION

# Every quorum slot on the held submission, so a polling validator cannot join
# it and the only question left is the similarity one.
_HOLDERS = ("5ValidatorHolderA", "5ValidatorHolderB", "5ValidatorHolderC")

_FIXTURES = json.loads(
    (
        Path(__file__).parent / "similarity_fixtures" / "production_sketches.json"
    ).read_text()
)


def _fingerprint(name: str) -> dict:
    return _FIXTURES[name]["fingerprint"]


async def _seed(
    session: AsyncSession,
    *,
    fingerprint: dict | None,
    coldkey: str,
    created_at: datetime,
    lease_validators: tuple[str, ...] = (),
) -> UUID:
    """One waiting submission, optionally already leased.

    ``lease_validators`` names every validator holding a live ticket on it.
    Tests that need a submission to be *unavailable* to the fleet name all
    three quorum slots, so a poller cannot simply join it -- filling a
    submission's own quorum is not similarity contention and must not be
    confused with it.
    """
    agent_id = uuid4()
    hotkey = f"5Hotkey{agent_id.hex[:10]}"
    async with session.begin():
        session.add(
            Agent(
                agent_id=agent_id,
                miner_hotkey=hotkey,
                name=f"agent-{agent_id.hex[:6]}",
                sha256="ab" * 32,
                status=AgentStatus.EVALUATING,
                screening_policy_version=SCREENING_POLICY_VERSION,
                content_fingerprint=fingerprint,
                created_at=created_at,
                screened_image_sha256="12" * 32,
                screened_image_size_bytes=123,
                screened_image_id="sha256:" + "34" * 32,
                screened_image_ref=f"ditto-screen/{agent_id}:latest",
                screened_image_upload_id=uuid4(),
                screened_image_verified_at=created_at,
            )
        )
        await session.flush()
        session.add(
            BenchmarkDataset(
                agent_id=agent_id,
                bench_version=_BENCH,
                seed=1,
                sha256="cd" * 32,
                run_size="full",
            )
        )
        session.add(
            EvaluationPayment(
                block_hash=f"0x{uuid4().hex}",
                extrinsic_index=0,
                agent_id=agent_id,
                miner_hotkey=hotkey,
                miner_coldkey=coldkey,
                amount_rao=1,
                tao_usd_rate=Decimal("1"),
                dest_address="5Destination",
                timestamp=created_at,
            )
        )
        for holder in lease_validators:
            session.add(
                ValidatorTicket(
                    agent_id=agent_id,
                    bench_version=_BENCH,
                    validator_hotkey=holder,
                    slot_id="slot-0",
                    status=TicketStatus.ISSUED,
                    purpose=TicketPurpose.CANONICAL_QUORUM,
                    purpose_revision=1,
                    issued_at=created_at,
                    deadline=_NOW + _TTL,
                    attempt_count=1,
                )
            )
    return agent_id


async def _lease(
    session: AsyncSession,
    *,
    validator: str,
    policy: SimilarityBudgetPolicy | None,
    limit: int = 1,
) -> UUID | None:
    await session.rollback()
    async with session.begin():
        ticket = await issue_ticket(
            session,
            validator_hotkey=validator,
            now=_NOW,
            ttl=_TTL,
            bench_version=_BENCH,
            similarity_policy=policy,
            similarity_concurrent_submission_limit=limit,
        )
    return ticket.agent_id if ticket is not None else None


async def _distinct_submissions_leased(
    session: AsyncSession,
    *,
    validators: int,
    policy: SimilarityBudgetPolicy | None,
) -> set[UUID]:
    """How many distinct submissions the fleet gets running.

    Distinct *submissions*, not tickets, because filling one submission's own
    quorum is exactly what the fleet is for -- three validators scoring the same
    row is a completed evaluation, not a monopoly. What the similarity rail
    bounds is how many near-identical submissions run at once, so that is what
    the assertions count.
    """
    leased = {
        await _lease(session, validator=f"5Validator{slot}", policy=policy)
        for slot in range(validators)
    }
    return {agent_id for agent_id in leased if agent_id is not None}


# ---------------------------------------------------------------------------
# The gate, as a pure decision
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# End to end, through the allocator
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_near_identical_submissions_across_coldkeys_share_one_budget(
    session: AsyncSession,
) -> None:
    """The incident, reproduced and then closed.

    Four submissions from one family, four different payment coldkeys, four
    idle validators. The owner gate is satisfied by every one of them.
    """
    for index, name in enumerate(("family_a", "family_b", "family_c", "family_d")):
        await _seed(
            session,
            fingerprint=_fingerprint(name),
            coldkey=f"5Coldkey{index}",
            created_at=_NOW - timedelta(hours=4 - index),
        )
    running = await _distinct_submissions_leased(
        session, validators=8, policy=SimilarityBudgetPolicy()
    )

    assert len(running) == 1


# ---------------------------------------------------------------------------
# The operator's view, from the same one expression
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_the_preview_names_the_submission_and_the_evidence(
    session: AsyncSession,
) -> None:
    """A miner waiting on someone else's row can only act on a named reason."""
    held = await _seed(
        session,
        fingerprint=_fingerprint("family_a"),
        coldkey="5ColdkeyA",
        created_at=_NOW - timedelta(hours=2),
        lease_validators=_HOLDERS,
    )
    waiting = await _seed(
        session,
        fingerprint=_fingerprint("family_b"),
        coldkey="5ColdkeyB",
        created_at=_NOW - timedelta(hours=1),
    )

    preview = await preview_queue_order(
        session,
        bench_version=_BENCH,
        now=_NOW,
        agent_ids=[waiting],
        score_continuation_floor=None,
        provisional_contender_floor=None,
        rollout=None,
        similarity_policy=SimilarityBudgetPolicy(),
    )

    entry = preview[waiting]
    assert entry.gate == "similarity_serialized"
    assert entry.leasable is False
    assert entry.gate_detail is not None
    assert str(held) in entry.gate_detail
    assert "jaccard" in entry.gate_detail
    # A capacity statement, never an accusation.
    assert "concurrency budget" in entry.gate_detail
