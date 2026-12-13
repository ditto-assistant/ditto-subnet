"""What a bounty obligation's settlement state is, and how it reads publicly.

An obligation's state is derived, never stored, from its approvals and its
transfers, so no write can leave the two disagreeing:

- a retained fee moves no money and is simply ``retained``;
- a live transfer gives its own state (``dispatched``, ``uncertain`` or
  ``confirmed``);
- after a failed or expired transfer the next round needs fresh approvals,
  and until the first arrives the obligation reads ``failed``;
- otherwise the round is ``approved`` once the payout policy's required number
  of distinct operators approved it under the revision in force, and
  ``awaiting_approval`` before that;
- an amount above the policy's dual-approver limit is ``over_policy_limit``:
  nobody can approve it until a policy revision raises the limit, so this
  outranks ``failed``, whose fresh approvals could not arrive. With no
  policy configured yet, the round awaits approval with no known requirement.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from sqlalchemy import func, select

from ditto.api_models.bounty import (
    PAYOUT_HOLD_DITTO_UNLINKED,
    BountyFeeReceipt,
    BountyObligationView,
    BountyTransferView,
)
from ditto.api_server.bounty_credits import (
    ResolvedBountyDittoAccount,
    resolve_bounty_ditto_accounts_batch,
)
from ditto.db.models import (
    BountyClaim,
    BountyObligation,
    BountyObligationApproval,
    BountyPayoutPolicy,
    BountyTransfer,
)

if TYPE_CHECKING:
    from uuid import UUID

    from sqlalchemy.ext.asyncio import AsyncSession

LIVE_TRANSFER_STATES = ("dispatched", "uncertain", "confirmed")
DITTO_ACCOUNT_LOOKUP_SKIP_STATES = frozenset((*LIVE_TRANSFER_STATES, "retained"))
SETTLED_FAILURES = ("failed", "expired")


async def current_policy(session: AsyncSession) -> BountyPayoutPolicy | None:
    return await session.scalar(
        select(BountyPayoutPolicy).order_by(BountyPayoutPolicy.revision.desc()).limit(1)
    )


def required_approvals(
    amount: int,
    policy: BountyPayoutPolicy | None,
    *,
    asset: str = "alpha",
) -> int | None:
    """Distinct approvers an amount needs; ``None`` when nobody may approve it."""
    if policy is None:
        return None
    if asset == "ditto_credits":
        single = policy.single_approver_max_credits
        dual = policy.dual_approver_max_credits
        if single is None or dual is None:
            return None
    else:
        single = policy.single_approver_max_alpha_rao
        dual = policy.dual_approver_max_alpha_rao
    # The schema keeps single <= dual; bounding it here too means no policy
    # can ever let one operator approve more than the dual cap.
    if amount <= min(single, dual):
        return 1
    if amount <= dual:
        return 2
    return None


def _obligation_amount(obligation: BountyObligation) -> int:
    if obligation.asset == "ditto_credits":
        assert obligation.amount_credits is not None
        return int(obligation.amount_credits)
    return int(obligation.amount_alpha_rao)


@dataclass(frozen=True)
class ObligationState:
    state: str
    round: int
    approvals: int
    required: int | None
    transfers: list[BountyTransfer]
    # The payout policy revision ``approvals`` and ``required`` are read under.
    revision: int | None


async def obligation_state(
    session: AsyncSession,
    obligation: BountyObligation,
    policy: BountyPayoutPolicy | None,
) -> ObligationState:
    return (await obligation_states(session, [obligation], policy))[
        obligation.obligation_id
    ]


async def obligation_states(
    session: AsyncSession,
    obligations: list[BountyObligation],
    policy: BountyPayoutPolicy | None,
) -> dict[UUID, ObligationState]:
    """Each obligation's state, in two reads however many obligations there are."""
    settled = [o.obligation_id for o in obligations if o.kind != "fee_retained"]
    transfers: dict[UUID, list[BountyTransfer]] = {}
    # Keep every revision: a dispatched round's authorizing policy is history,
    # while an undispatched round must use the policy currently in force.
    approvals: dict[tuple[UUID, int], dict[int, int]] = {}
    policies: dict[int, BountyPayoutPolicy] = {}
    if settled:
        for transfer in await session.scalars(
            select(BountyTransfer)
            .where(BountyTransfer.obligation_id.in_(settled))
            .order_by(BountyTransfer.round)
        ):
            transfers.setdefault(transfer.obligation_id, []).append(transfer)
    if settled:
        for (
            obligation_id,
            round_number,
            approved_policy,
            count,
        ) in await session.execute(
            select(
                BountyObligationApproval.obligation_id,
                BountyObligationApproval.round,
                BountyPayoutPolicy,
                func.count(func.distinct(BountyObligationApproval.actor)),
            )
            .join(
                BountyPayoutPolicy,
                BountyPayoutPolicy.revision == BountyObligationApproval.policy_revision,
            )
            .where(
                BountyObligationApproval.obligation_id.in_(settled),
            )
            .group_by(
                BountyObligationApproval.obligation_id,
                BountyObligationApproval.round,
                BountyPayoutPolicy.revision,
            )
        ):
            policies[approved_policy.revision] = approved_policy
            approvals.setdefault((obligation_id, round_number), {})[
                approved_policy.revision
            ] = int(count)
    return {
        o.obligation_id: _derive(
            o, transfers.get(o.obligation_id, []), approvals, policy, policies
        )
        for o in obligations
    }


def _derive(
    obligation: BountyObligation,
    transfers: list[BountyTransfer],
    approved: dict[tuple[UUID, int], dict[int, int]],
    policy: BountyPayoutPolicy | None,
    policies: dict[int, BountyPayoutPolicy],
) -> ObligationState:
    if obligation.kind == "fee_retained":
        return ObligationState("retained", 0, 0, 0, [], None)
    latest = transfers[-1] if transfers else None
    if latest is not None and latest.state in LIVE_TRANSFER_STATES:
        # Approvals are append-only. Dispatch checks the current revision while
        # holding the policy/claim locks, and no approval is permitted after
        # dispatch. Thus the last approved revision in this round is exactly
        # the revision that authorized its durable transfer, even if a newer
        # policy was published during execution or after confirmation.
        revisions = approved.get((obligation.obligation_id, latest.round), {})
        revision = max(revisions, default=None)
        return ObligationState(
            latest.state,
            latest.round,
            revisions.get(revision, 0) if revision is not None else 0,
            required_approvals(
                _obligation_amount(obligation),
                policies.get(revision),
                asset=obligation.asset,
            )
            if revision is not None
            else None,
            transfers,
            revision,
        )
    round_number = latest.round + 1 if latest is not None else 1
    approvals = (
        approved.get((obligation.obligation_id, round_number), {}).get(
            policy.revision, 0
        )
        if policy is not None
        else 0
    )
    required = required_approvals(
        _obligation_amount(obligation), policy, asset=obligation.asset
    )
    if policy is not None and required is None:
        state = "over_policy_limit"
    elif required is not None and approvals >= required:
        state = "approved"
    elif latest is not None and approvals == 0:
        # A failed or expired transfer needs fresh approvals before any retry.
        state = "failed"
    else:
        state = "awaiting_approval"
    return ObligationState(
        state,
        round_number,
        approvals,
        required,
        transfers,
        policy.revision if policy is not None else None,
    )


def transfer_view(
    transfer: BountyTransfer, *, include_private: bool = False
) -> BountyTransferView:
    return BountyTransferView(
        transfer_id=transfer.transfer_id,
        round=transfer.round,
        asset=transfer.asset,  # type: ignore[arg-type]
        state=transfer.state,  # type: ignore[arg-type]
        receipt=(
            BountyFeeReceipt(
                block_hash=transfer.block_hash,
                block_number=transfer.block_number,
                extrinsic_index=transfer.extrinsic_index,
            )
            # The schema records all three or none; never fill one in.
            if transfer.block_hash is not None
            and transfer.block_number is not None
            and transfer.extrinsic_index is not None
            else None
        ),
        external_receipt=transfer.external_receipt,
        idempotency_key=transfer.idempotency_key if include_private else None,
        payee_ditto_user_id=(transfer.payee_ditto_user_id if include_private else None),
        ditto_link_source=(transfer.ditto_link_source if include_private else None),  # type: ignore[arg-type]
        error_detail=transfer.error_detail if include_private else None,
        simulated=transfer.simulated,
        dispatched_at=transfer.dispatched_at,
        settled_at=transfer.settled_at,
    )


async def obligation_view(
    session: AsyncSession,
    obligation: BountyObligation,
    policy: BountyPayoutPolicy | None,
    *,
    state: ObligationState | None = None,
    include_private: bool = False,
    ditto_account: ResolvedBountyDittoAccount | None = None,
    ditto_account_resolved: bool = False,
) -> BountyObligationView:
    """Build an obligation view; pass precomputed state/account to skip extra reads."""
    if state is None:
        state = await obligation_state(session, obligation, policy)
    resolved_account = ditto_account
    if (
        obligation.asset == "ditto_credits"
        and not ditto_account_resolved
        and state.state not in DITTO_ACCOUNT_LOOKUP_SKIP_STATES
    ):
        claim = await session.get(BountyClaim, obligation.claim_id)
        if claim is not None:
            resolved_map = await resolve_bounty_ditto_accounts_batch(
                session, pairs=[(obligation.payee_coldkey, claim.hotkey)]
            )
            resolved_account = resolved_map.get(
                (obligation.payee_coldkey, claim.hotkey)
            )
    payout_hold_reason: str | None = None
    payee_ditto_user_id: str | None = None
    ditto_link_source = None
    if obligation.asset == "ditto_credits":
        if state.state in ("dispatched", "uncertain", "confirmed"):
            latest = state.transfers[-1] if state.transfers else None
            if include_private and latest is not None:
                payee_ditto_user_id = latest.payee_ditto_user_id
                ditto_link_source = latest.ditto_link_source
        elif state.state != "retained":
            if resolved_account is None:
                payout_hold_reason = PAYOUT_HOLD_DITTO_UNLINKED
            elif include_private:
                payee_ditto_user_id = resolved_account.ditto_user_id
                ditto_link_source = resolved_account.source
    return BountyObligationView(
        obligation_id=obligation.obligation_id,
        kind=obligation.kind,  # type: ignore[arg-type]
        reason=obligation.reason,  # type: ignore[arg-type]
        asset=obligation.asset,  # type: ignore[arg-type]
        payee_coldkey=obligation.payee_coldkey,
        amount_alpha_rao=obligation.amount_alpha_rao,
        amount_credits=obligation.amount_credits,
        payee_ditto_user_id=payee_ditto_user_id,
        ditto_link_source=ditto_link_source,  # type: ignore[arg-type]
        payout_hold_reason=payout_hold_reason,
        state=state.state,  # type: ignore[arg-type]
        round=state.round,
        approvals=state.approvals,
        approvals_required=state.required,
        attribution=obligation.attribution,
        simulated=obligation.simulated,
        created_at=obligation.created_at,
        transfers=[
            transfer_view(transfer, include_private=include_private)
            for transfer in state.transfers
        ],
    )
