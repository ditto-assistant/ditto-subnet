"""Live Finney chain adapters for build-bounty entry fees and manual payouts.

No hot wallet or signing key ever lives on the Platform VM:
- Entry fees are verified against finalized ``SubtensorModule.transfer_stake``
  extrinsics on Finney (``FinneyBountyFeeVerifier``).
- Payouts are dispatched as ``uncertain`` (``ManualBountyTransferExecutor``),
  executed off-VM from custody/escrow by an operator, and confirmed only when
  ``reconcile`` verifies the finalized on-chain transfer receipt against Finney.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import TYPE_CHECKING, Any
from uuid import UUID

from fastapi import HTTPException

from ditto.api_models.bounty import BountyFeeReceipt
from ditto.api_server.bounty_claims import (
    BountyFeeRejected,
    BountyFeeVerifier,
    SimulatedBountyFeeVerifier,
    VerifiedBountyFee,
)
from ditto.api_server.bounty_settlement import (
    BountyTransferExecutor,
    SimulatedTransferExecutor,
    TransferOutcome,
)
from ditto.api_server.payment_verifier.verifier import _to_ss58
from ditto.chain.errors import ChainError, ExtrinsicNotFoundError

if TYPE_CHECKING:
    from ditto.chain import ChainClient, ExtrinsicInfo
    from ditto.db.models import BountyClaim, BountyObligation

logger = logging.getLogger(__name__)

_SUBTENSOR_MODULE = "SubtensorModule"
_TRANSFER_STAKE_FUNCTION = "transfer_stake"
_PROXY_MODULE = "Proxy"
_PROXY_FUNCTION = "proxy"


def _int_arg(args: dict[str, Any], name: str) -> int | None:
    raw = args.get(name)
    if isinstance(raw, bool):
        return None
    if isinstance(raw, int):
        return raw
    if isinstance(raw, str) and raw.isdigit():
        return int(raw)
    return None


def _extract_transfer_stake(
    ext: ExtrinsicInfo, *, allow_proxy: bool
) -> tuple[str, dict[str, Any]]:
    """Return ``(origin_coldkey, call_args)`` for ``SubtensorModule.transfer_stake``."""
    if (
        ext.call_module == _SUBTENSOR_MODULE
        and ext.call_function == _TRANSFER_STAKE_FUNCTION
    ):
        return _to_ss58(ext.signer_address), ext.call_args
    if (
        allow_proxy
        and ext.call_module == _PROXY_MODULE
        and ext.call_function == _PROXY_FUNCTION
    ):
        inner = ext.call_args.get("call")
        if (
            isinstance(inner, dict)
            and inner.get("call_module") == _SUBTENSOR_MODULE
            and inner.get("call_function") == _TRANSFER_STAKE_FUNCTION
        ):
            inner_args = inner.get("call_args")
            if isinstance(inner_args, list):
                mapped = {
                    str(entry["name"]): entry.get("value")
                    for entry in inner_args
                    if isinstance(entry, dict) and "name" in entry
                }
            elif isinstance(inner_args, dict):
                mapped = inner_args
            else:
                mapped = {}
            return _to_ss58(ext.call_args.get("real")), mapped
    raise ValueError(
        f"expected {_SUBTENSOR_MODULE}.{_TRANSFER_STAKE_FUNCTION}, "
        f"got {ext.call_module}.{ext.call_function}"
    )


async def _fetch_finalized_extrinsic(
    chain: ChainClient, receipt: BountyFeeReceipt
) -> tuple[str, ExtrinsicInfo]:
    """Verify ``receipt`` is in a finalized canonical block and return its extrinsic."""
    if receipt.block_number <= 0:
        raise ValueError("live receipt requires a positive finalized block number")
    canonical = (await chain.get_finalized_block_hash(receipt.block_number)).lower()
    if canonical != receipt.block_hash.lower():
        raise ValueError(
            f"block {receipt.block_number} resolves to {canonical}, "
            f"not {receipt.block_hash}"
        )
    try:
        ext = await chain.get_extrinsic(receipt.block_number, receipt.extrinsic_index)
    except ChainError as pylon_error:
        logger.warning(
            "pylon bounty extrinsic read failed; falling back to archive "
            "block=%s idx=%s err=%s",
            receipt.block_number,
            receipt.extrinsic_index,
            pylon_error,
        )
        ext = await chain.get_extrinsic_at_block_hash(
            receipt.block_number, canonical, receipt.extrinsic_index
        )
    succeeded = await chain.check_extrinsic_success(canonical, receipt.extrinsic_index)
    if not succeeded:
        raise ValueError(
            f"extrinsic {receipt.extrinsic_index} at {canonical} did not succeed"
        )
    return canonical, ext


def _resolve_chain(
    chain: ChainClient | Callable[[], ChainClient],
) -> ChainClient:
    if hasattr(chain, "get_finalized_block_hash"):
        return chain  # type: ignore[return-value]
    return chain()  # type: ignore[operator]


class FinneyBountyFeeVerifier:
    """Verify a live bounty entry fee against finalized Finney stake transfer state."""

    def __init__(
        self, chain: ChainClient | Callable[[], ChainClient], *, netuid: int
    ) -> None:
        self._chain = chain
        self._netuid = netuid

    async def verify(
        self, receipt: BountyFeeReceipt, *, claim: BountyClaim
    ) -> VerifiedBountyFee:
        if claim.funding_mode != "live":
            raise BountyFeeRejected(
                "rehearsal bounty fees must use the rehearsal verifier"
            )
        try:
            canonical, ext = await _fetch_finalized_extrinsic(
                _resolve_chain(self._chain), receipt
            )
        except (ValueError, ExtrinsicNotFoundError) as exc:
            raise BountyFeeRejected(str(exc)) from exc
        try:
            origin, args = _extract_transfer_stake(ext, allow_proxy=False)
        except ValueError as exc:
            raise BountyFeeRejected(str(exc)) from exc
        if origin != claim.payee_coldkey:
            raise BountyFeeRejected(
                "fee transfer signer does not match the claim payee coldkey"
            )
        if _to_ss58(args.get("destination_coldkey")) != claim.fee_escrow_coldkey:
            raise BountyFeeRejected(
                "fee transfer destination does not match the bounty escrow coldkey"
            )
        if _to_ss58(args.get("hotkey")) != claim.fee_escrow_hotkey:
            raise BountyFeeRejected(
                "fee transfer hotkey does not match the bounty escrow hotkey"
            )
        origin_netuid = _int_arg(args, "origin_netuid")
        dest_netuid = _int_arg(args, "destination_netuid")
        if origin_netuid != claim.netuid or dest_netuid != claim.netuid:
            raise BountyFeeRejected(
                f"fee transfer must be same-subnet SN{claim.netuid} alpha"
            )
        amount = _int_arg(args, "alpha_amount")
        if amount != claim.fee_alpha_rao:
            raise BountyFeeRejected(
                f"fee transfer amount {amount} does not equal "
                f"required {claim.fee_alpha_rao}"
            )
        return VerifiedBountyFee(
            block_hash=canonical,
            block_number=receipt.block_number,
            extrinsic_index=receipt.extrinsic_index,
            payer_coldkey=claim.payee_coldkey,
            amount_alpha_rao=claim.fee_alpha_rao,
            simulated=False,
        )


class HybridBountyFeeVerifier:
    """Route rehearsal claims to the simulated verifier and live claims to Finney."""

    def __init__(
        self,
        *,
        simulated: BountyFeeVerifier | None = None,
        live: BountyFeeVerifier,
    ) -> None:
        self._simulated = simulated or SimulatedBountyFeeVerifier()
        self._live = live

    async def verify(
        self, receipt: BountyFeeReceipt, *, claim: BountyClaim
    ) -> VerifiedBountyFee:
        if claim.funding_mode == "rehearsal":
            return await self._simulated.verify(receipt, claim=claim)
        return await self._live.verify(receipt, claim=claim)


class ManualBountyTransferExecutor:
    """Custody/manual-reconciled live transfer executor (no hot wallet on Platform VM).

    ``execute`` records the intent as ``uncertain`` so operators execute the
    on-chain ``SubtensorModule.transfer_stake`` off-VM from custody/escrow.
    ``lookup`` confirms the transfer only after verifying the finalized on-chain
    extrinsic on Finney, or records an explicit ``failed`` / ``expired`` outcome
    when the operator marks an unsent attempt abandoned.
    """

    name = "manual_chain"
    simulated = False

    def __init__(
        self, chain: ChainClient | Callable[[], ChainClient], *, netuid: int
    ) -> None:
        self._chain = chain
        self._netuid = netuid

    async def execute(
        self,
        transfer_id: UUID,
        obligation: BountyObligation,
        /,
        *,
        rehearsal: str | None,
    ) -> TransferOutcome:
        if rehearsal is not None:
            raise ValueError("a live executor does not accept a rehearsal outcome")
        logger.info(
            "manual_chain bounty transfer %s queued for off-VM payout "
            "obligation=%s payee=%s amount=%s",
            transfer_id,
            obligation.obligation_id,
            obligation.payee_coldkey,
            obligation.amount_alpha_rao,
        )
        return TransferOutcome("uncertain")

    async def lookup(
        self,
        _transfer_id: UUID,
        obligation: BountyObligation,
        /,
        *,
        rehearsal: str | None,
        receipt: BountyFeeReceipt | None = None,
        manual_outcome: str | None = None,
    ) -> TransferOutcome:
        if rehearsal is not None:
            raise ValueError("a live executor does not accept a rehearsal outcome")
        if receipt is not None and manual_outcome is not None:
            raise HTTPException(
                400, "provide either a chain receipt or manual_outcome, not both"
            )
        if manual_outcome is not None:
            if manual_outcome not in ("failed", "expired"):
                raise HTTPException(400, "manual_outcome must be 'failed' or 'expired'")
            return TransferOutcome(manual_outcome)
        if receipt is None:
            return TransferOutcome("uncertain")
        try:
            canonical, ext = await _fetch_finalized_extrinsic(
                _resolve_chain(self._chain), receipt
            )
        except (ValueError, ExtrinsicNotFoundError) as exc:
            raise HTTPException(409, f"chain receipt rejected: {exc}") from exc
        except ChainError as exc:
            raise HTTPException(
                503, "finalized chain verification unavailable; retry"
            ) from exc
        try:
            _origin, args = _extract_transfer_stake(ext, allow_proxy=True)
        except ValueError as exc:
            raise HTTPException(409, f"chain receipt rejected: {exc}") from exc
        if _to_ss58(args.get("destination_coldkey")) != obligation.payee_coldkey:
            raise HTTPException(
                409,
                "chain receipt destination does not match the obligation payee coldkey",
            )
        origin_netuid = _int_arg(args, "origin_netuid")
        dest_netuid = _int_arg(args, "destination_netuid")
        if origin_netuid != self._netuid or dest_netuid != self._netuid:
            raise HTTPException(
                409, f"chain receipt must transfer SN{self._netuid} alpha"
            )
        amount = _int_arg(args, "alpha_amount")
        if amount != obligation.amount_alpha_rao:
            raise HTTPException(
                409,
                f"chain receipt amount {amount} does not match "
                f"obligation {obligation.amount_alpha_rao}",
            )
        return TransferOutcome(
            "confirmed", canonical, receipt.block_number, receipt.extrinsic_index
        )


class HybridBountyTransferExecutor:
    """Selects simulated or live transfer execution by obligation funding mode."""

    def __init__(
        self,
        *,
        simulated: BountyTransferExecutor | None = None,
        live: BountyTransferExecutor,
    ) -> None:
        self._simulated = simulated or SimulatedTransferExecutor()
        self._live = live

    def for_mode(self, *, simulated: bool) -> BountyTransferExecutor:
        return self._simulated if simulated else self._live
