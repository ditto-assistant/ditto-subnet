"""Bounty settlement: fee dispositions, awards, approvals, transfers and facts.

Decisions create obligations; obligations move money only through approved
transfers. Each step is its own recorded fact:

- **Dispositions.** Every confirmed entry fee ends in exactly one: refunded in
  full when the work is accepted or the slot is cancelled, or retained once a
  rejected, expired or withdrawn slot is reopened, which is when that outcome
  becomes final (a reopened slot can no longer be appealed).
- **Awards.** An operator awards accepted work an amount with public credit.
  A bounty's awards never exceed its reward pool; a shared award awards each
  accepted claim.
- **Approvals.** Each approval binds the obligation, its payee, its amount and
  the payout policy revision in force. The policy says how many distinct
  operators an amount needs. Whoever decided the award, or accepted the work,
  may not approve its payout. An award's payout also holds while the
  claim hotkey's finalized owner differs from the payee of record, which may
  mean that coldkey was lost or compromised; rebinding a payee ships with
  live transfers. A fee refund always returns to the coldkey that paid it.
- **Transfers.** An approved round is dispatched once. A transfer whose outcome
  is unknown is ``uncertain`` and must be reconciled before anything else; a
  failed or expired one needs fresh approvals for the next round. Partial
  unique indexes keep at most one transfer live per obligation.
- **Facts.** Merge, deployment and adoption are recorded publicly for accepted
  work. None is ever a condition for paying it.

v1 runs rehearsals only: the transfer executor is simulated and moves no
funds, and rehearsals may ask it for a failed or unknown outcome.
"""

from __future__ import annotations

import inspect
import logging
from collections.abc import Callable
from datetime import datetime
from typing import TYPE_CHECKING, Any, Protocol
from uuid import UUID, uuid4

from fastapi import HTTPException
from sqlalchemy import exists, func, select
from sqlalchemy.exc import IntegrityError

from ditto.api_models.bounty import (
    PAYOUT_HOLD_DITTO_UNLINKED,
    BountyApprovalRequest,
    BountyAwardRequest,
    BountyClaimView,
    BountyDispatchRequest,
    BountyFactRequest,
    BountyFeeReceipt,
    BountyObligationView,
    BountyPayoutPolicyRequest,
    BountyPayoutPolicyView,
    BountyReconcileRequest,
    bounty_abandon_transfer_confirmation,
    bounty_approval_confirmation,
    bounty_award_confirmation,
    bounty_credit_idempotency_key,
    bounty_dispatch_confirmation,
    bounty_fact_confirmation,
    bounty_payout_policy_confirmation,
    bounty_reconcile_confirmation,
    simulated_credit_receipt,
    simulated_transfer_block_hash,
)
from ditto.api_server import bounty_claims
from ditto.api_server.bounty_claims import claim_view, locked_bounty
from ditto.api_server.bounty_credits import (
    TransferOutcome,
    resolve_bounty_ditto_account,
)
from ditto.api_server.bounty_obligations import (
    current_policy,
    obligation_state,
    obligation_view,
    required_approvals,
)
from ditto.api_server.contributor_identity import (
    ContributorProofRejected,
    finalized_owner,
)
from ditto.chain import ChainError
from ditto.chain.errors import ExtrinsicNotFoundError
from ditto.db.models import (
    BountyClaim,
    BountyDeliveryFact,
    BountyEvent,
    BountyFeePayment,
    BountyObligation,
    BountyObligationApproval,
    BountyPayoutPolicy,
    BountyReview,
    BountyRevision,
    BountySlot,
    BountySubmission,
    BountyTransfer,
    BountyTransferReconciliation,
)
from ditto.db.queries.contributor_identity import lock_identity_writes

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

    from ditto.chain import ChainClient

logger = logging.getLogger(__name__)
_POLICY_LOCK = "bounty-payout-policy"
# Final outcomes whose entry fee is retained when the slot is reopened.
RETAINED_OUTCOMES = ("rejected", "expired", "withdrawn")


class BountyTransferExecutor(Protocol):
    """Sends a transfer and later reports what became of it.

    A settled outcome is final: the schema refuses to change a transfer once
    it is ``confirmed``, ``failed`` or ``expired``, so a retry round can
    never coexist with a late success. An executor therefore reports
    ``failed`` or ``expired`` only when the transfer can no longer land (for
    example, its extrinsic's mortality has passed), and ``uncertain`` until
    then, from ``execute`` and ``lookup`` alike.

    ``rehearsal`` is the outcome a rehearsal executor is told to report; a
    live executor is always passed ``None``.
    """

    name: str
    simulated: bool

    async def execute(
        self,
        transfer_id: UUID,
        obligation: BountyObligation,
        /,
        *,
        rehearsal: str | None,
        payee_ditto_user_id: str | None = None,
        idempotency_key: str | None = None,
    ) -> TransferOutcome: ...

    async def lookup(
        self,
        transfer_id: UUID,
        obligation: BountyObligation,
        /,
        *,
        rehearsal: str | None,
        receipt: BountyFeeReceipt | None = None,
        manual_outcome: str | None = None,
        fee_escrow_coldkey: str | None = None,
        dispatched_block_number: int | None = None,
        scanned_through_block: int | None = None,
        used_receipts: frozenset[tuple[str, int]] = frozenset(),
        payee_ditto_user_id: str | None = None,
        idempotency_key: str | None = None,
    ) -> TransferOutcome: ...


class SimulatedTransferExecutor:
    """Rehearsal transfers: a deterministic receipt per transfer, no funds.

    A rehearsal may ask for a failed or unknown outcome to practise those
    paths; a live executor takes no such instruction.
    """

    name = "simulated"
    simulated = True
    _STATES = {
        "confirmed": "confirmed",
        "failed": "failed",
        "expired": "expired",
        "unknown": "uncertain",
    }

    async def execute(
        self,
        transfer_id: UUID,
        obligation: BountyObligation,
        /,
        *,
        rehearsal: str | None,
        payee_ditto_user_id: str | None = None,
        idempotency_key: str | None = None,
    ) -> TransferOutcome:
        del payee_ditto_user_id, idempotency_key
        return self._outcome(transfer_id, obligation.asset, rehearsal)

    async def lookup(
        self,
        transfer_id: UUID,
        obligation: BountyObligation,
        /,
        *,
        rehearsal: str | None,
        receipt: BountyFeeReceipt | None = None,
        manual_outcome: str | None = None,
        fee_escrow_coldkey: str | None = None,
        dispatched_block_number: int | None = None,
        scanned_through_block: int | None = None,
        used_receipts: frozenset[tuple[str, int]] = frozenset(),
        payee_ditto_user_id: str | None = None,
        idempotency_key: str | None = None,
    ) -> TransferOutcome:
        del (
            receipt,
            manual_outcome,
            fee_escrow_coldkey,
            dispatched_block_number,
            scanned_through_block,
            used_receipts,
            payee_ditto_user_id,
            idempotency_key,
        )
        return self._outcome(transfer_id, obligation.asset, rehearsal)

    def _outcome(
        self, transfer_id: UUID, asset: str, rehearsal: str | None
    ) -> TransferOutcome:
        # _check_outcome refuses a rehearsal transfer without its outcome.
        if rehearsal is None:
            raise ValueError("a rehearsal transfer needs a rehearsal outcome")
        state = self._STATES[rehearsal]
        if state != "confirmed":
            return TransferOutcome(state)
        if asset == "ditto_credits":
            return TransferOutcome(
                "confirmed", external_receipt=simulated_credit_receipt(transfer_id)
            )
        return TransferOutcome(
            "confirmed", simulated_transfer_block_hash(transfer_id), 0, 0
        )


def _now(clock: Callable[[], datetime] | None) -> datetime:
    return (clock or bounty_claims.utcnow)()


def _confirm(given: str, expected: str) -> None:
    if given != expected:
        raise HTTPException(
            409, f"explicit confirmation is required: type '{expected}'"
        )


def _event(
    session: AsyncSession,
    claim: BountyClaim,
    kind: str,
    at: datetime,
    *,
    obligation_id: UUID | None = None,
    slot: BountySlot | None = None,
) -> None:
    session.add(
        BountyEvent(
            bounty_id=claim.bounty_id,
            kind=kind,
            revision=claim.revision,
            round=slot.round if slot else None,
            slot_id=slot.slot_id if slot else claim.slot_id,
            claim_id=claim.claim_id,
            obligation_id=obligation_id,
            recorded_at=at,
        )
    )


async def record_fee_disposition(
    session: AsyncSession,
    *,
    claim: BountyClaim,
    slot: BountySlot,
    kind: str,
    reason: str,
    now: datetime,
) -> BountyObligation | None:
    """The one final disposition of a claim's confirmed fee, recorded once."""
    payment = await session.scalar(
        select(BountyFeePayment).where(
            BountyFeePayment.claim_id == claim.claim_id,
            BountyFeePayment.outcome == "allocated",
        )
    )
    if payment is None:
        return None
    existing = await session.scalar(
        select(BountyObligation).where(
            BountyObligation.claim_id == claim.claim_id,
            BountyObligation.block_hash == payment.block_hash,
            BountyObligation.extrinsic_index == payment.extrinsic_index,
            BountyObligation.kind.in_(("fee_refund", "fee_retained")),
        )
    )
    if existing is not None:
        if existing.kind != kind:
            # A fee has one final disposition; a different one is a conflict,
            # not a retry the caller can proceed past.
            outcome = "refunded" if existing.kind == "fee_refund" else "retained"
            raise HTTPException(409, f"this entry fee was already {outcome}")
        return existing
    obligation = BountyObligation(
        obligation_id=uuid4(),
        bounty_id=claim.bounty_id,
        claim_id=claim.claim_id,
        kind=kind,
        reason=reason,
        # A fee goes back to, or is retained from, the coldkey that paid it.
        payee_coldkey=payment.payer_coldkey,
        amount_alpha_rao=payment.amount_alpha_rao,
        block_hash=payment.block_hash,
        extrinsic_index=payment.extrinsic_index,
        simulated=payment.simulated,
        created_at=now,
    )
    session.add(obligation)
    await session.flush()
    event = "fee_refund_owed" if kind == "fee_refund" else "fee_retained"
    _event(
        session, claim, event, now, obligation_id=obligation.obligation_id, slot=slot
    )
    return obligation


async def award_claim(
    maker: async_sessionmaker[AsyncSession],
    *,
    claim_id: UUID,
    body: BountyAwardRequest,
    actor: str,
    clock: Callable[[], datetime] | None = None,
) -> BountyClaimView:
    """Award accepted work from the reward pool, with public credit."""
    if not body.reason.strip() or not body.attribution.strip():
        raise HTTPException(400, "reason and attribution must not be blank")
    async with maker() as session, session.begin():
        claim = await session.get(BountyClaim, claim_id)
        if claim is None:
            raise HTTPException(404, "bounty claim not found")
        await locked_bounty(session, claim.bounty_id)
        # Read under the lock, so awards' times order them as they were made.
        now = _now(clock)
        # The pool and payout asset the claim signed: a later revision applies
        # to new claims only.
        signed = await session.get(BountyRevision, (claim.bounty_id, claim.revision))
        assert signed is not None
        asset = signed.payout_asset
        if asset == "ditto_credits":
            if body.amount_credits is None or body.amount_alpha_rao is not None:
                raise HTTPException(
                    409,
                    "this claim's revision pays awards in ditto_credits; "
                    "provide amount_credits",
                )
            _confirm(
                body.confirmation,
                bounty_award_confirmation(
                    claim_id=claim_id, amount_credits=body.amount_credits
                ),
            )
            amount_alpha_rao = 0
            amount_credits: int | None = body.amount_credits
        else:
            if body.amount_alpha_rao is None or body.amount_credits is not None:
                raise HTTPException(
                    409,
                    "this claim's revision pays awards in alpha; "
                    "provide amount_alpha_rao",
                )
            _confirm(
                body.confirmation,
                bounty_award_confirmation(
                    claim_id=claim_id, amount_alpha_rao=body.amount_alpha_rao
                ),
            )
            amount_alpha_rao = body.amount_alpha_rao
            amount_credits = None
        existing = await session.scalar(
            select(BountyObligation).where(
                BountyObligation.claim_id == claim_id, BountyObligation.kind == "award"
            )
        )
        if existing is not None:
            if (
                existing.asset,
                existing.amount_alpha_rao,
                existing.amount_credits,
                existing.attribution,
                existing.decision_reason,
            ) == (
                asset,
                amount_alpha_rao,
                amount_credits,
                body.attribution,
                body.reason,
            ):
                return await claim_view(session, claim, now=now, include_private=True)
            raise HTTPException(409, "this claim was already awarded")
        slot = await session.get(BountySlot, claim.slot_id)
        assert slot is not None
        accepted = await session.scalar(
            select(BountySubmission.submission_id)
            .join(
                BountyReview,
                BountyReview.submission_id == BountySubmission.submission_id,
            )
            .where(
                BountySubmission.claim_id == claim_id,
                BountyReview.decision == "accept",
            )
        )
        if slot.claim_id != claim_id or slot.status != "accepted" or accepted is None:
            raise HTTPException(409, "only accepted work can be awarded")
        if asset == "ditto_credits":
            assert signed.reward_pool_credits is not None
            assert amount_credits is not None
            pool = signed.reward_pool_credits
            awarded = int(
                await session.scalar(
                    select(
                        func.coalesce(func.sum(BountyObligation.amount_credits), 0)
                    ).where(
                        BountyObligation.bounty_id == claim.bounty_id,
                        BountyObligation.kind == "award",
                        BountyObligation.asset == "ditto_credits",
                    )
                )
            )
            if awarded + amount_credits > pool:
                raise HTTPException(
                    409,
                    f"awards would exceed the revision {claim.revision} reward pool: "
                    f"{max(pool - awarded, 0)} ditto credits remain",
                )
        else:
            pool = signed.reward_pool_alpha_rao
            awarded = int(
                await session.scalar(
                    select(
                        func.coalesce(func.sum(BountyObligation.amount_alpha_rao), 0)
                    ).where(
                        BountyObligation.bounty_id == claim.bounty_id,
                        BountyObligation.kind == "award",
                        BountyObligation.asset == "alpha",
                    )
                )
                or 0
            )
            if awarded + amount_alpha_rao > pool:
                raise HTTPException(
                    409,
                    f"awards would exceed the revision {claim.revision} reward pool: "
                    f"{max(pool - awarded, 0)} alpha rao remain",
                )
        obligation = BountyObligation(
            obligation_id=uuid4(),
            bounty_id=claim.bounty_id,
            claim_id=claim_id,
            kind="award",
            reason="accepted_work",
            asset=asset,
            payee_coldkey=claim.payee_coldkey,
            amount_alpha_rao=amount_alpha_rao,
            amount_credits=amount_credits,
            simulated=claim.funding_mode == "rehearsal",
            submission_id=accepted,
            attribution=body.attribution,
            actor=actor,
            decision_reason=body.reason,
            created_at=now,
        )
        session.add(obligation)
        await session.flush()
        _event(
            session,
            claim,
            "award_recorded",
            now,
            obligation_id=obligation.obligation_id,
            slot=slot,
        )
        await session.flush()
        return await claim_view(session, claim, now=now, include_private=True)


def policy_view(policy: BountyPayoutPolicy) -> BountyPayoutPolicyView:
    return BountyPayoutPolicyView(
        revision=policy.revision,
        single_approver_max_alpha_rao=policy.single_approver_max_alpha_rao,
        dual_approver_max_alpha_rao=policy.dual_approver_max_alpha_rao,
        single_approver_max_credits=policy.single_approver_max_credits,
        dual_approver_max_credits=policy.dual_approver_max_credits,
        actor=policy.actor,
        reason=policy.reason,
        created_at=policy.created_at,
    )


async def read_payout_policy(
    session: AsyncSession, *, revision: int | None = None
) -> BountyPayoutPolicyView:
    """The current policy, or one exact revision so a writer can find its own."""
    if revision is not None:
        exact = await session.get(BountyPayoutPolicy, revision)
        if exact is None:
            raise HTTPException(
                404, f"bounty payout policy revision {revision} not found"
            )
        return policy_view(exact)
    policy = await current_policy(session)
    if policy is None:
        raise HTTPException(404, "no bounty payout policy is configured")
    return policy_view(policy)


async def set_payout_policy(
    maker: async_sessionmaker[AsyncSession],
    *,
    body: BountyPayoutPolicyRequest,
    actor: str,
    clock: Callable[[], datetime] | None = None,
) -> BountyPayoutPolicyView:
    """Append a payout policy revision; approvals bind the one in force."""
    if not body.reason.strip():
        raise HTTPException(400, "reason must not be blank")
    if body.dual_approver_max_alpha_rao < body.single_approver_max_alpha_rao:
        raise HTTPException(
            400, "the dual-approver limit cannot be below the single-approver limit"
        )
    if (
        body.single_approver_max_credits is not None
        and body.dual_approver_max_credits is not None
        and body.dual_approver_max_credits < body.single_approver_max_credits
    ):
        raise HTTPException(
            400,
            "the credits dual-approver limit cannot be below the single-approver limit",
        )
    # The phrase names the revision this request writes, so a fresh write and
    # an exact retry of it are both checked against the same one.
    _confirm(
        body.confirmation,
        bounty_payout_policy_confirmation(revision=body.expected_revision + 1),
    )
    now = _now(clock)
    async with maker() as session, session.begin():
        await lock_identity_writes(session, namespace=_POLICY_LOCK)
        policy = await current_policy(session)
        current = policy.revision if policy else 0
        if current != body.expected_revision:
            # An exact retry of the write that made the current revision.
            if (
                policy is not None
                and current == body.expected_revision + 1
                and (
                    policy.single_approver_max_alpha_rao,
                    policy.dual_approver_max_alpha_rao,
                    policy.single_approver_max_credits,
                    policy.dual_approver_max_credits,
                    policy.actor,
                    policy.reason,
                )
                == (
                    body.single_approver_max_alpha_rao,
                    body.dual_approver_max_alpha_rao,
                    body.single_approver_max_credits,
                    body.dual_approver_max_credits,
                    actor,
                    body.reason,
                )
            ):
                return policy_view(policy)
            raise HTTPException(
                409, f"the payout policy changed; its revision is {current}"
            )
        row = BountyPayoutPolicy(
            revision=current + 1,
            single_approver_max_alpha_rao=body.single_approver_max_alpha_rao,
            dual_approver_max_alpha_rao=body.dual_approver_max_alpha_rao,
            single_approver_max_credits=body.single_approver_max_credits,
            dual_approver_max_credits=body.dual_approver_max_credits,
            actor=actor,
            reason=body.reason,
            created_at=now,
        )
        session.add(row)
        await session.flush()
        return policy_view(row)


async def _locked_obligation(
    session: AsyncSession, obligation_id: UUID
) -> tuple[BountyObligation, BountyClaim]:
    obligation = await session.get(BountyObligation, obligation_id)
    if obligation is None:
        raise HTTPException(404, "bounty obligation not found")
    claim = await session.get(BountyClaim, obligation.claim_id)
    assert claim is not None
    # One bounty lock orders every settlement step with the slot changes.
    await locked_bounty(session, obligation.bounty_id)
    return obligation, claim


async def _award_owner(
    maker: async_sessionmaker[AsyncSession],
    chain: ChainClient,
    obligation_id: UUID,
) -> str | None:
    """For an award, its claim hotkey's finalized owner (None if it has none).

    Read before the settlement transaction, as claims do, so no lock is held
    across the chain call. Other obligations never hold, so they skip it.
    """
    async with maker() as session:
        obligation = await session.get(BountyObligation, obligation_id)
        if obligation is None:
            raise HTTPException(404, "bounty obligation not found")
        if obligation.kind != "award":
            return None
        claim = await session.get(BountyClaim, obligation.claim_id)
        assert claim is not None
        hotkey = claim.hotkey
    try:
        return (await finalized_owner(chain, hotkey)).coldkey
    except ContributorProofRejected:
        return None
    except ChainError:
        raise HTTPException(503, "finalized ownership unavailable; retry") from None


def _hold_award(
    obligation: BountyObligation, claim: BountyClaim, owner: str | None
) -> None:
    """An award's payout holds while the hotkey's owner is not its payee."""
    if obligation.kind == "award" and owner != claim.payee_coldkey:
        raise HTTPException(
            409,
            "payout held: the claim hotkey's finalized owner is "
            f"{owner or 'missing'}, not the payee of record {claim.payee_coldkey}",
        )


async def _conflicted(
    session: AsyncSession, obligation: BountyObligation, actor: str
) -> bool:
    """Whether the actor decided this money: the award or the acceptance."""
    if obligation.actor == actor:
        return True
    # Any acceptance this actor recorded for the claim, not just the first.
    return bool(
        await session.scalar(
            select(
                exists()
                .where(BountySubmission.submission_id == BountyReview.submission_id)
                .where(
                    BountySubmission.claim_id == obligation.claim_id,
                    BountyReview.decision == "accept",
                    BountyReview.reviewer_actor == actor,
                )
            )
        )
    )


async def approve_obligation(
    maker: async_sessionmaker[AsyncSession],
    *,
    chain: ChainClient,
    obligation_id: UUID,
    body: BountyApprovalRequest,
    actor: str,
    clock: Callable[[], datetime] | None = None,
) -> BountyObligationView:
    """One operator's approval of the exact payee, amount and policy."""
    now = _now(clock)
    owner = await _award_owner(maker, chain, obligation_id)
    async with maker() as session, session.begin():
        obligation, claim = await _locked_obligation(session, obligation_id)
        if obligation.kind == "fee_retained":
            raise HTTPException(409, "a retained fee moves no money")
        # A policy publication must wait until this approval is committed.
        await lock_identity_writes(session, namespace=_POLICY_LOCK, shared=True)
        policy = await current_policy(session)
        if policy is None:
            raise HTTPException(409, "no bounty payout policy is configured")
        state = await obligation_state(session, obligation, policy)
        if state.state in ("dispatched", "uncertain", "confirmed"):
            raise HTTPException(409, f"this obligation is already {state.state}")
        if body.round != state.round:
            raise HTTPException(409, f"approve round {state.round} of this obligation")
        if obligation.asset == "ditto_credits":
            if (
                body.amount_credits is None
                or body.amount_alpha_rao is not None
                or (body.payee_coldkey, body.amount_credits)
                != (obligation.payee_coldkey, obligation.amount_credits)
            ):
                raise HTTPException(
                    409, "an approval must bind the obligation's exact payee and amount"
                )
            amount_for_policy = int(body.amount_credits)
            expected_confirmation = bounty_approval_confirmation(
                obligation_id=obligation_id,
                round_number=body.round,
                amount_credits=body.amount_credits,
                payee=body.payee_coldkey,
            )
        else:
            if (
                body.amount_alpha_rao is None
                or body.amount_credits is not None
                or (body.payee_coldkey, body.amount_alpha_rao)
                != (obligation.payee_coldkey, obligation.amount_alpha_rao)
            ):
                raise HTTPException(
                    409, "an approval must bind the obligation's exact payee and amount"
                )
            amount_for_policy = int(body.amount_alpha_rao)
            expected_confirmation = bounty_approval_confirmation(
                obligation_id=obligation_id,
                round_number=body.round,
                amount_alpha_rao=body.amount_alpha_rao,
                payee=body.payee_coldkey,
            )
        if body.policy_revision != policy.revision:
            raise HTTPException(
                409,
                f"the payout policy changed; approve under revision {policy.revision}",
            )
        if (
            required_approvals(amount_for_policy, policy, asset=obligation.asset)
            is None
        ):
            raise HTTPException(
                409, "the amount exceeds what the payout policy lets anyone approve"
            )
        _confirm(body.confirmation, expected_confirmation)
        if await _conflicted(session, obligation, actor):
            raise HTTPException(
                403,
                "whoever decided this award or accepted this work cannot approve it",
            )
        already = await session.scalar(
            select(BountyObligationApproval.approval_id).where(
                BountyObligationApproval.obligation_id == obligation_id,
                BountyObligationApproval.round == body.round,
                BountyObligationApproval.actor == actor,
                BountyObligationApproval.policy_revision == policy.revision,
            )
        )
        if already is None:
            _hold_award(obligation, claim, owner)
            session.add(
                BountyObligationApproval(
                    approval_id=uuid4(),
                    obligation_id=obligation_id,
                    round=body.round,
                    asset=obligation.asset,
                    payee_coldkey=body.payee_coldkey,
                    amount_alpha_rao=obligation.amount_alpha_rao,
                    amount_credits=obligation.amount_credits,
                    policy_revision=policy.revision,
                    actor=actor,
                    approved_at=now,
                )
            )
            _event(
                session, claim, "obligation_approved", now, obligation_id=obligation_id
            )
            await session.flush()
        return await obligation_view(session, obligation, policy, include_private=True)


def _resolve_executor(
    executor: Any, *, simulated: bool, asset: str = "alpha"
) -> BountyTransferExecutor:
    """Resolve a single-mode executor from either a direct or hybrid executor."""
    selector = getattr(executor, "for_mode", None)
    if callable(selector):
        params = inspect.signature(selector).parameters
        if "asset" in params:
            return selector(simulated=simulated, asset=asset)
        return selector(simulated=simulated)
    return executor


def _check_executor_configured(executor: Any) -> None:
    checker = getattr(executor, "check_configured", None)
    if callable(checker):
        checker()


def _check_outcome(executor: BountyTransferExecutor, outcome: str | None) -> None:
    """A rehearsal is told its outcome; a live transfer reports its own."""
    if executor.simulated and outcome is None:
        raise HTTPException(400, "a rehearsal transfer needs a rehearsal_outcome")
    if not executor.simulated and outcome is not None:
        raise HTTPException(400, "only a rehearsal executor takes a rehearsal outcome")


def _check_reconcile_inputs(
    executor: BountyTransferExecutor,
    body: BountyReconcileRequest,
    *,
    asset: str = "alpha",
) -> None:
    """Validate reconciliation inputs for rehearsal vs live executors."""
    _check_outcome(executor, body.rehearsal_outcome)
    if executor.simulated and (
        body.receipt is not None or body.manual_outcome is not None
    ):
        raise HTTPException(
            400,
            "a rehearsal executor does not accept a chain receipt or manual_outcome",
        )
    if asset == "ditto_credits" and body.receipt is not None:
        raise HTTPException(
            400, "a ditto_credits transfer does not accept a chain receipt"
        )
    if body.receipt is not None and body.manual_outcome is not None:
        raise HTTPException(
            400, "provide either a chain receipt or manual_outcome, not both"
        )
    if body.manual_outcome is not None:
        if body.reason is None or not body.reason.strip():
            raise HTTPException(
                400,
                "abandoning a transfer with manual_outcome requires a non-blank reason",
            )
    elif body.reason is not None and not body.reason.strip():
        raise HTTPException(400, "reason must not be blank")


def _rehearsal(executor: BountyTransferExecutor, outcome: str | None) -> str | None:
    """What an executor is told to report: a rehearsal its outcome, live nothing."""
    return outcome if executor.simulated else None


def _recordable(
    outcome: TransferOutcome, transfer_id: UUID, *, asset: str = "alpha"
) -> TransferOutcome:
    """The executor's outcome if a transfer can record it, else ``uncertain``.

    An unknown state, or a confirmation without its receipt, says nothing
    reliable about the money, so the transfer waits for reconciliation.
    """
    if asset == "ditto_credits":
        if outcome.state in ("failed", "expired", "uncertain") or (
            outcome.state == "confirmed"
            and outcome.external_receipt is not None
            and len(outcome.external_receipt.strip()) > 0
            and outcome.block_hash is None
            and outcome.block_number is None
            and outcome.extrinsic_index is None
        ):
            return outcome
    else:
        receipt = (outcome.block_hash, outcome.block_number, outcome.extrinsic_index)
        if outcome.state in ("failed", "expired", "uncertain") or (
            outcome.state == "confirmed"
            and None not in receipt
            and outcome.external_receipt is None
        ):
            return outcome
    logger.error(
        "bounty transfer %s: executor reported unrecordable %r; uncertain",
        transfer_id,
        outcome,
    )
    return TransferOutcome("uncertain", error_detail=outcome.error_detail)


async def _record_outcome(
    maker: async_sessionmaker[AsyncSession],
    *,
    transfer_id: UUID,
    outcome: TransferOutcome,
    now: datetime,
    reconciled_by: str | None = None,
    requested: str | None = None,
    reason: str | None = None,
) -> BountyObligationView:
    async with maker() as session, session.begin():
        transfer = await session.get(BountyTransfer, transfer_id)
        assert transfer is not None
        obligation, claim = await _locked_obligation(session, transfer.obligation_id)
        transfer = await session.scalar(
            select(BountyTransfer)
            .where(BountyTransfer.transfer_id == transfer_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        assert transfer is not None
        outcome = _recordable(outcome, transfer_id, asset=transfer.asset)
        # Another request may have settled it first; never move it twice.
        settled = transfer.state not in ("dispatched", "uncertain")
        if settled and outcome.state not in (transfer.state, "uncertain"):
            # An executor contradicting a final outcome broke its contract;
            # the record stays, but an operator must look at the chain.
            logger.error(
                "bounty transfer %s is %s, but its executor now reports %r",
                transfer_id,
                transfer.state,
                outcome,
            )
        if not settled and outcome.state != transfer.state:
            if outcome.state == "confirmed" and not transfer.simulated:
                if transfer.asset == "ditto_credits":
                    duplicate = await session.scalar(
                        select(BountyTransfer.transfer_id).where(
                            BountyTransfer.external_receipt == outcome.external_receipt,
                            BountyTransfer.simulated.is_(False),
                            BountyTransfer.transfer_id != transfer_id,
                        )
                    )
                else:
                    duplicate = await session.scalar(
                        select(BountyTransfer.transfer_id).where(
                            BountyTransfer.block_hash == outcome.block_hash,
                            BountyTransfer.extrinsic_index == outcome.extrinsic_index,
                            BountyTransfer.simulated.is_(False),
                            BountyTransfer.transfer_id != transfer_id,
                        )
                    )
                if duplicate is not None:
                    raise HTTPException(
                        409,
                        "this transfer receipt already settled another bounty transfer",
                    )
            transfer.state = outcome.state
            if outcome.state != "uncertain":
                transfer.settled_at = now
            if outcome.state == "confirmed":
                if transfer.asset == "ditto_credits":
                    transfer.external_receipt = outcome.external_receipt
                    transfer.error_detail = None
                else:
                    transfer.block_hash = outcome.block_hash
                    transfer.block_number = outcome.block_number
                    transfer.extrinsic_index = outcome.extrinsic_index
            elif outcome.error_detail is not None:
                transfer.error_detail = outcome.error_detail[:500]
            kind = {
                "confirmed": "transfer_confirmed",
                "failed": "transfer_failed",
                "expired": "transfer_failed",
                "uncertain": "transfer_uncertain",
            }[outcome.state]
            _event(session, claim, kind, now, obligation_id=obligation.obligation_id)
        elif not settled and outcome.error_detail is not None:
            transfer.error_detail = outcome.error_detail[:500]
        if outcome.scanned_through_block is not None and not settled:
            previous = transfer.abandon_scan_through_block or 0
            if outcome.scanned_through_block > previous:
                transfer.abandon_scan_through_block = outcome.scanned_through_block
        if reconciled_by is not None:
            # Every reconciliation is recorded with its operator, including a
            # check that leaves the transfer uncertain.
            session.add(
                BountyTransferReconciliation(
                    transfer_id=transfer_id,
                    actor=reconciled_by,
                    requested=requested,
                    reason=reason,
                    state=transfer.state,
                    recorded_at=now,
                )
            )
        try:
            await session.flush()
        except IntegrityError as exc:
            constraint = getattr(exc.orig, "constraint_name", None)
            if (
                outcome.state == "confirmed"
                and not transfer.simulated
                and (
                    constraint
                    in (
                        "bounty_transfers_live_receipt_idx",
                        "bounty_transfers_live_external_receipt_idx",
                    )
                    or "bounty_transfers_live_receipt_idx" in str(exc)
                    or "bounty_transfers_live_external_receipt_idx" in str(exc)
                )
            ):
                raise HTTPException(
                    409,
                    "this transfer receipt already settled another bounty transfer",
                ) from None
            raise
        return await obligation_view(
            session, obligation, await current_policy(session), include_private=True
        )


async def _dispatch_chain_context(
    maker: async_sessionmaker[AsyncSession],
    chain: ChainClient,
    executor: Any,
    obligation_id: UUID,
    body: BountyDispatchRequest,
) -> tuple[str | None, int | None]:
    """Preflight deterministic checks, then read chain state without holding locks.

    Deterministic state/round/mode/confirmation conflicts fail immediately before
    any chain RPC so chain outages never mask a 400/409. All checks are
    revalidated under the bounty lock inside ``dispatch_obligation``.
    """
    async with maker() as session:
        obligation = await session.get(BountyObligation, obligation_id)
        if obligation is None:
            raise HTTPException(404, "bounty obligation not found")
        needs_chain_head = not obligation.simulated and obligation.asset == "alpha"
        needs_chain_rpc = obligation.kind == "award" or needs_chain_head
        if not needs_chain_rpc:
            return None, None
        active_executor = _resolve_executor(
            executor, simulated=obligation.simulated, asset=obligation.asset
        )
        _check_executor_configured(active_executor)
        _check_outcome(active_executor, body.rehearsal_outcome)
        if obligation.simulated != active_executor.simulated:
            raise HTTPException(
                409, "this obligation and the transfer executor differ in funding mode"
            )
        state = await obligation_state(
            session, obligation, await current_policy(session)
        )
        if state.state != "approved":
            raise HTTPException(
                409, f"only an approved obligation is dispatched; it is {state.state}"
            )
        if body.round != state.round:
            raise HTTPException(409, f"dispatch round {state.round} of this obligation")
        _confirm(
            body.confirmation,
            bounty_dispatch_confirmation(
                obligation_id=obligation_id, round_number=body.round
            ),
        )
        hotkey: str | None = None
        if obligation.kind == "award":
            claim = await session.get(BountyClaim, obligation.claim_id)
            if claim is None:
                raise HTTPException(409, "award obligation references a missing claim")
            hotkey = claim.hotkey
    owner: str | None = None
    if hotkey is not None:
        try:
            owner = (await finalized_owner(chain, hotkey)).coldkey
        except ContributorProofRejected:
            owner = None
        except ChainError:
            raise HTTPException(503, "finalized ownership unavailable; retry") from None
    dispatched_block_number: int | None = None
    if needs_chain_head:
        try:
            head = await chain.get_finalized_block()
        except (ChainError, ExtrinsicNotFoundError):
            raise HTTPException(
                503, "finalized chain head unavailable; retry"
            ) from None
        if head.number <= 0:
            raise HTTPException(503, "finalized chain head unavailable; retry")
        dispatched_block_number = int(head.number)
    return owner, dispatched_block_number


async def dispatch_obligation(
    maker: async_sessionmaker[AsyncSession],
    *,
    chain: ChainClient,
    executor: Any,
    obligation_id: UUID,
    body: BountyDispatchRequest,
    actor: str,
    clock: Callable[[], datetime] | None = None,
) -> BountyObligationView:
    """Dispatch an approved round once; record the outcome, or uncertainty."""
    now = _now(clock)
    owner, dispatched_block_number = await _dispatch_chain_context(
        maker, chain, executor, obligation_id, body
    )
    payee_ditto_user_id: str | None = None
    ditto_link_source: str | None = None
    idempotency_key: str | None = None
    async with maker() as session, session.begin():
        obligation, claim = await _locked_obligation(session, obligation_id)
        active_executor = _resolve_executor(
            executor, simulated=obligation.simulated, asset=obligation.asset
        )
        _check_executor_configured(active_executor)
        _check_outcome(active_executor, body.rehearsal_outcome)
        if obligation.simulated != active_executor.simulated:
            raise HTTPException(
                409, "this obligation and the transfer executor differ in funding mode"
            )
        # Serialize the policy/approval check and durable dispatch record with
        # policy publication. Release this with the transaction, before execute.
        await lock_identity_writes(session, namespace=_POLICY_LOCK, shared=True)
        state = await obligation_state(
            session, obligation, await current_policy(session)
        )
        if state.state != "approved":
            raise HTTPException(
                409, f"only an approved obligation is dispatched; it is {state.state}"
            )
        if body.round != state.round:
            raise HTTPException(409, f"dispatch round {state.round} of this obligation")
        _confirm(
            body.confirmation,
            bounty_dispatch_confirmation(
                obligation_id=obligation_id, round_number=body.round
            ),
        )
        _hold_award(obligation, claim, owner)
        if obligation.asset == "ditto_credits":
            resolved = await resolve_bounty_ditto_account(
                session,
                payee_coldkey=obligation.payee_coldkey,
                claim_hotkey=claim.hotkey,
                finalized_owner_coldkey=owner,
            )
            if resolved is None:
                raise HTTPException(
                    409,
                    f"payout held ({PAYOUT_HOLD_DITTO_UNLINKED}): payee coldkey "
                    f"{obligation.payee_coldkey} has no verified linked Ditto "
                    "account; link coldkey or claim hotkey to Ditto and retry dispatch",
                )
            payee_ditto_user_id = resolved.ditto_user_id
            ditto_link_source = resolved.source
            idempotency_key = bounty_credit_idempotency_key(obligation_id, body.round)
        transfer = BountyTransfer(
            transfer_id=uuid4(),
            obligation_id=obligation_id,
            round=body.round,
            asset=obligation.asset,
            executor=active_executor.name,
            simulated=active_executor.simulated,
            state="dispatched",
            payee_ditto_user_id=payee_ditto_user_id,
            ditto_link_source=ditto_link_source,
            idempotency_key=idempotency_key,
            dispatched_block_number=dispatched_block_number,
            actor=actor,
            dispatched_at=now,
        )
        session.add(transfer)
        _event(session, claim, "transfer_dispatched", now, obligation_id=obligation_id)
        await session.flush()
        transfer_id = transfer.transfer_id
        session.expunge(obligation)
    # The dispatch is recorded before anything is sent, so a crash leaves a
    # transfer to reconcile, never one to send twice.
    try:
        if obligation.asset == "ditto_credits":
            outcome = await active_executor.execute(
                transfer_id,
                obligation,
                rehearsal=_rehearsal(active_executor, body.rehearsal_outcome),
                payee_ditto_user_id=payee_ditto_user_id,
                idempotency_key=idempotency_key,
            )
        else:
            outcome = await active_executor.execute(
                transfer_id,
                obligation,
                rehearsal=_rehearsal(active_executor, body.rehearsal_outcome),
            )
    except Exception as exc:
        # Whatever failed, the transfer may have been sent: record it uncertain
        # for reconciliation, and keep the failure for diagnosis.
        logger.exception("bounty transfer %s execute failed; uncertain", transfer_id)
        outcome = TransferOutcome(
            "uncertain",
            error_detail=(
                f"{type(exc).__name__}: {exc}"[:500]
                if obligation.asset == "ditto_credits"
                else None
            ),
        )
    return await _record_outcome(
        maker, transfer_id=transfer_id, outcome=outcome, now=_now(clock)
    )


async def reconcile_transfer(
    maker: async_sessionmaker[AsyncSession],
    *,
    executor: Any,
    transfer_id: UUID,
    body: BountyReconcileRequest,
    actor: str,
    clock: Callable[[], datetime] | None = None,
) -> BountyObligationView:
    """Settle a dispatched or uncertain transfer from what the executor shows."""
    used_receipts: frozenset[tuple[str, int]] = frozenset()
    payee_ditto_user_id: str | None = None
    idempotency_key: str | None = None
    transfer_asset = "alpha"
    async with maker() as session, session.begin():
        transfer = await session.get(BountyTransfer, transfer_id)
        if transfer is None:
            raise HTTPException(404, "bounty transfer not found")
        obligation, claim = await _locked_obligation(session, transfer.obligation_id)
        transfer_asset = transfer.asset
        active_executor = _resolve_executor(
            executor, simulated=transfer.simulated, asset=transfer.asset
        )
        _check_executor_configured(active_executor)
        _check_reconcile_inputs(active_executor, body, asset=transfer.asset)
        expected_confirmation = (
            bounty_abandon_transfer_confirmation(transfer_id=transfer_id)
            if body.manual_outcome is not None
            else bounty_reconcile_confirmation(transfer_id=transfer_id)
        )
        _confirm(body.confirmation, expected_confirmation)
        if transfer.state not in ("dispatched", "uncertain"):
            raise HTTPException(409, f"this transfer is already {transfer.state}")
        # Only the executor that sent a transfer can say what became of it.
        if transfer.simulated != active_executor.simulated:
            raise HTTPException(
                409, "this transfer and the transfer executor differ in funding mode"
            )
        if transfer.executor != active_executor.name:
            raise HTTPException(
                409,
                f"this transfer was sent by executor {transfer.executor!r}, "
                f"not {active_executor.name!r}",
            )
        if body.manual_outcome is not None and transfer.actor == actor:
            raise HTTPException(
                403,
                "a different operator must abandon a dispatched transfer "
                "(the dispatching operator cannot set manual_outcome)",
            )
        revision = await session.get(BountyRevision, (claim.bounty_id, claim.revision))
        assert revision is not None
        fee_escrow_coldkey = revision.fee_escrow_coldkey
        dispatched_block_number = transfer.dispatched_block_number
        scanned_through_block = transfer.abandon_scan_through_block
        payee_ditto_user_id = transfer.payee_ditto_user_id
        idempotency_key = transfer.idempotency_key
        if (
            body.manual_outcome is not None
            and not transfer.simulated
            and transfer.asset == "alpha"
        ):
            rows = (
                await session.execute(
                    select(
                        BountyTransfer.block_hash, BountyTransfer.extrinsic_index
                    ).where(
                        BountyTransfer.simulated.is_(False),
                        BountyTransfer.block_hash.is_not(None),
                        BountyTransfer.extrinsic_index.is_not(None),
                    )
                )
            ).all()
            used_receipts = frozenset(
                (str(bh).lower(), int(idx))
                for bh, idx in rows
                if bh is not None and idx is not None
            )
        session.expunge(obligation)
    try:
        if transfer_asset == "ditto_credits":
            outcome = await active_executor.lookup(
                transfer_id,
                obligation,
                rehearsal=_rehearsal(active_executor, body.rehearsal_outcome),
                receipt=body.receipt,
                manual_outcome=body.manual_outcome,
                fee_escrow_coldkey=fee_escrow_coldkey,
                dispatched_block_number=dispatched_block_number,
                scanned_through_block=scanned_through_block,
                used_receipts=used_receipts,
                payee_ditto_user_id=payee_ditto_user_id,
                idempotency_key=idempotency_key,
            )
        else:
            outcome = await active_executor.lookup(
                transfer_id,
                obligation,
                rehearsal=_rehearsal(active_executor, body.rehearsal_outcome),
                receipt=body.receipt,
                manual_outcome=body.manual_outcome,
                fee_escrow_coldkey=fee_escrow_coldkey,
                dispatched_block_number=dispatched_block_number,
                scanned_through_block=scanned_through_block,
                used_receipts=used_receipts,
            )
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("bounty transfer %s lookup failed; uncertain", transfer_id)
        outcome = TransferOutcome(
            "uncertain",
            error_detail=(
                f"{type(exc).__name__}: {exc}"[:500]
                if transfer_asset == "ditto_credits"
                else None
            ),
        )
    requested_label: str | None = (
        body.rehearsal_outcome if active_executor.simulated else body.manual_outcome
    )
    return await _record_outcome(
        maker,
        transfer_id=transfer_id,
        outcome=outcome,
        now=_now(clock),
        reconciled_by=actor,
        requested=requested_label,
        reason=body.reason,
    )


async def record_fact(
    maker: async_sessionmaker[AsyncSession],
    *,
    claim_id: UUID,
    body: BountyFactRequest,
    actor: str,
    clock: Callable[[], datetime] | None = None,
) -> BountyClaimView:
    """Record a public merge, deployment or adoption fact for accepted work."""
    if not body.reference.strip():
        raise HTTPException(400, "reference must not be blank")
    now = _now(clock)
    async with maker() as session, session.begin():
        claim = await session.get(BountyClaim, claim_id)
        if claim is None:
            raise HTTPException(404, "bounty claim not found")
        await locked_bounty(session, claim.bounty_id)
        _confirm(
            body.confirmation,
            bounty_fact_confirmation(claim_id=claim_id, kind=body.kind),
        )
        existing = await session.scalar(
            select(BountyDeliveryFact).where(
                BountyDeliveryFact.claim_id == claim_id,
                BountyDeliveryFact.kind == body.kind,
            )
        )
        if existing is not None:
            if existing.reference == body.reference:
                return await claim_view(session, claim, now=now)
            raise HTTPException(
                409, f"this claim's {body.kind} fact is already recorded"
            )
        slot = await session.get(BountySlot, claim.slot_id)
        assert slot is not None
        if slot.claim_id != claim_id or slot.status != "accepted":
            raise HTTPException(409, "delivery facts are recorded for accepted work")
        session.add(
            BountyDeliveryFact(
                claim_id=claim_id,
                kind=body.kind,
                reference=body.reference,
                actor=actor,
                recorded_at=now,
            )
        )
        _event(session, claim, "fact_recorded", now, slot=slot)
        await session.flush()
        return await claim_view(session, claim, now=now)
