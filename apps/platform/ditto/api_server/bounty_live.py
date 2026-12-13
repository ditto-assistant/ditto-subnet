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
DEFAULT_MAX_ABANDON_SCAN_BLOCKS = 720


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
        self,
        chain: ChainClient | Callable[[], ChainClient],
        *,
        netuid: int,
        award_funding_coldkey: str | None = None,
        max_abandon_scan_blocks: int = DEFAULT_MAX_ABANDON_SCAN_BLOCKS,
    ) -> None:
        self._chain = chain
        self._netuid = netuid
        self._award_funding_coldkey = award_funding_coldkey
        self._max_abandon_scan_blocks = max_abandon_scan_blocks

    def _expected_source_coldkey(
        self, obligation: BountyObligation, fee_escrow_coldkey: str | None
    ) -> str:
        if obligation.kind == "fee_refund":
            if not fee_escrow_coldkey:
                raise HTTPException(
                    409,
                    "fee refund reconciliation requires the revision "
                    "fee_escrow_coldkey",
                )
            return fee_escrow_coldkey
        if obligation.kind == "award":
            if not self._award_funding_coldkey:
                raise HTTPException(
                    503,
                    "award payout reconciliation requires "
                    "DITTO_BOUNTY_AWARD_FUNDING_COLDKEY to be configured",
                )
            return self._award_funding_coldkey
        raise HTTPException(
            409,
            f"unsupported bounty obligation kind for live payout: {obligation.kind}",
        )

    def _matches_payout_transfer(
        self,
        ext: ExtrinsicInfo,
        *,
        expected_source: str,
        obligation: BountyObligation,
    ) -> bool:
        try:
            origin, args = _extract_transfer_stake(ext, allow_proxy=True)
        except ValueError:
            return False
        return (
            origin == expected_source
            and _to_ss58(args.get("destination_coldkey")) == obligation.payee_coldkey
            and _int_arg(args, "origin_netuid") == self._netuid
            and _int_arg(args, "destination_netuid") == self._netuid
            and _int_arg(args, "alpha_amount") == obligation.amount_alpha_rao
        )

    async def _scan_finalized_payouts_since_dispatch(
        self,
        *,
        obligation: BountyObligation,
        expected_source: str,
        dispatched_block_number: int,
        scanned_through_block: int | None,
        used_receipts: frozenset[tuple[str, int]],
    ) -> tuple[bool, int | None]:
        """Scan up to ``_max_abandon_scan_blocks`` finalized blocks since dispatch.

        Returns ``(complete, new_scanned_through_block)``. If a matching
        finalized ``transfer_stake`` is found in the scanned chunk, raises
        HTTP 409 naming the receipt so the operator reconciles instead of
        abandoning. When the dispatch is older than one chunk, returns
        ``(False, chunk_end)`` so the caller checkpoints progress and retries
        until the entire finalized range through head has been verified.
        """
        chain = _resolve_chain(self._chain)
        try:
            head = await chain.get_finalized_block()
        except (ChainError, ExtrinsicNotFoundError) as exc:
            raise HTTPException(503, "finalized chain scan unavailable; retry") from exc
        start_block = (
            max(dispatched_block_number, scanned_through_block + 1)
            if scanned_through_block is not None
            else dispatched_block_number
        )
        if head.number < start_block:
            return True, scanned_through_block
        chunk_end = min(head.number, start_block + self._max_abandon_scan_blocks - 1)
        for block_num in range(start_block, chunk_end + 1):
            try:
                block_hash = (await chain.get_finalized_block_hash(block_num)).lower()
                extrinsics = await chain.get_block_extrinsics(block_num, block_hash)
            except (ChainError, ExtrinsicNotFoundError) as exc:
                raise HTTPException(
                    503, "finalized chain scan unavailable; retry"
                ) from exc
            for ext in extrinsics:
                if (block_hash, ext.extrinsic_index) in used_receipts:
                    continue
                if not self._matches_payout_transfer(
                    ext, expected_source=expected_source, obligation=obligation
                ):
                    continue
                try:
                    succeeded = await chain.check_extrinsic_success(
                        block_hash, ext.extrinsic_index
                    )
                except (ChainError, ExtrinsicNotFoundError) as exc:
                    raise HTTPException(
                        503, "finalized chain scan unavailable; retry"
                    ) from exc
                if succeeded:
                    raise HTTPException(
                        409,
                        "cannot abandon transfer: matching finalized transfer_stake "
                        f"found at block {block_num} ({block_hash}) extrinsic "
                        f"{ext.extrinsic_index}; reconcile with that receipt instead",
                    )
        return chunk_end >= head.number, chunk_end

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
        fee_escrow_coldkey: str | None = None,
        dispatched_block_number: int | None = None,
        scanned_through_block: int | None = None,
        used_receipts: frozenset[tuple[str, int]] = frozenset(),
        payee_ditto_user_id: str | None = None,
        idempotency_key: str | None = None,
    ) -> TransferOutcome:
        del payee_ditto_user_id, idempotency_key
        if rehearsal is not None:
            raise ValueError("a live executor does not accept a rehearsal outcome")
        if receipt is not None and manual_outcome is not None:
            raise HTTPException(
                400, "provide either a chain receipt or manual_outcome, not both"
            )
        if manual_outcome is not None:
            if manual_outcome not in ("failed", "expired"):
                raise HTTPException(400, "manual_outcome must be 'failed' or 'expired'")
            expected_source = self._expected_source_coldkey(
                obligation, fee_escrow_coldkey
            )
            if dispatched_block_number is None or dispatched_block_number <= 0:
                raise HTTPException(
                    409,
                    "live transfer is missing its dispatched_block_number; "
                    "cannot scan finalized blocks before abandoning",
                )
            complete, new_scanned = await self._scan_finalized_payouts_since_dispatch(
                obligation=obligation,
                expected_source=expected_source,
                dispatched_block_number=dispatched_block_number,
                scanned_through_block=scanned_through_block,
                used_receipts=used_receipts,
            )
            if not complete:
                return TransferOutcome("uncertain", scanned_through_block=new_scanned)
            return TransferOutcome(manual_outcome, scanned_through_block=new_scanned)
        if receipt is None:
            return TransferOutcome("uncertain")
        expected_source = self._expected_source_coldkey(obligation, fee_escrow_coldkey)
        if dispatched_block_number is None or dispatched_block_number <= 0:
            raise HTTPException(
                409,
                "live transfer is missing its dispatched_block_number; "
                "cannot verify receipt recency",
            )
        if receipt.block_number < dispatched_block_number:
            raise HTTPException(
                409,
                f"chain receipt block {receipt.block_number} predates transfer "
                f"dispatch block {dispatched_block_number}",
            )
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
            origin, args = _extract_transfer_stake(ext, allow_proxy=True)
        except ValueError as exc:
            raise HTTPException(409, f"chain receipt rejected: {exc}") from exc
        if origin != expected_source:
            raise HTTPException(
                409,
                "chain receipt source does not match the expected payout "
                "source coldkey",
            )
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
    """Selects simulated or live transfer execution by obligation mode and asset."""

    def __init__(
        self,
        *,
        simulated: BountyTransferExecutor | None = None,
        live: BountyTransferExecutor,
        live_credits: BountyTransferExecutor | None = None,
    ) -> None:
        self._simulated = simulated or SimulatedTransferExecutor()
        self._live = live
        self._live_credits = live_credits

    def for_mode(
        self, *, simulated: bool, asset: str = "alpha"
    ) -> BountyTransferExecutor:
        if simulated:
            return self._simulated
        if asset == "ditto_credits":
            if self._live_credits is None:
                raise HTTPException(
                    503,
                    "Ditto credits bounty payouts are not enabled "
                    "(DITTO_BOUNTY_CREDITS_ENABLED)",
                )
            return self._live_credits
        return self._live

    async def aclose(self) -> None:
        """Close any sub-executor that owns an async client (e.g. credits HTTP pool)."""
        for delegate in (self._simulated, self._live, self._live_credits):
            closer = getattr(delegate, "aclose", None)
            if callable(closer):
                await closer()
