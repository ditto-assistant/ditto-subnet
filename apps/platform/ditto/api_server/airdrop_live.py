"""SN118 manual custody. Platform never signs or broadcasts a transfer."""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from typing import TYPE_CHECKING, Annotated
from uuid import UUID

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, model_validator
from scalecodec.utils.ss58 import ss58_decode
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ditto.api_models.airdrop import AirdropAsset
from ditto.api_server.bounty_live import _extract_transfer_stake, _int_arg
from ditto.api_server.payment_verifier.verifier import _to_ss58
from ditto.chain.treasury_ledger_read import _availability
from ditto.db.models import AirdropRecipient

if TYPE_CHECKING:
    from ditto.api_server.airdrop import AirdropSettlement
    from ditto.chain import ChainClient

FINNEY = "0x2f0555cc76fc2840a25a6ea3b9637146806f1f44b090c175ffde2a7e5ab36c03"


class CustodyPolicy(BaseModel):
    """Deployment approval covers one exact ordered manifest, including its key."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    source: Annotated[str, Field(min_length=48, max_length=48)]
    reserve_rao: Annotated[int, Field(ge=0)]
    cap_rao: Annotated[int, Field(gt=0, le=20_000 * 10**9)]
    approved_digest: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")] | None = None

    @model_validator(mode="after")
    def check_address(self) -> CustodyPolicy:
        if (
            not self.source.startswith("5")
            or len(ss58_decode(self.source, valid_ss58_format=42)) != 64
        ):
            raise ValueError("expected a Finney account")
        return self


class ManualAlpha:
    """Register one immutable batch and reconcile with direct Finney transfers."""

    live = True
    name = "manual_finney_118"

    def __init__(self, policy: CustodyPolicy, chain: Callable[[], ChainClient]):
        self.policy = policy
        self.chain = chain

    def bind(self, digest: str) -> str:
        p = self.policy
        terms = f"sn118-airdrop-v1:{p.source}:{p.reserve_rao}:{p.cap_rao}:{digest}"
        return hashlib.sha256(terms.encode()).hexdigest()

    async def available(self, asset: AirdropAsset) -> int | None:
        if asset != "alpha":
            return None
        source = self.policy.source
        async with self.chain()._treasury_reader() as reader:
            if await reader.get_block_hash(0) != FINNEY:
                return None
            head = await reader.get_chain_finalised_head()
            raw = await reader.client.runtime_call(
                "StakeInfoRuntimeApi",
                "get_stake_availability_for_coldkeys",
                [[source], [118]],
                block_hash=head,
            )
        _, _, available = _availability(raw, source, 118)
        return max(0, available - self.policy.reserve_rao)

    async def settle(
        self,
        *,
        run_id: UUID,
        asset: AirdropAsset,
        recipient_key: str,
        payee: str,
        amount: int,
    ) -> AirdropSettlement:
        from ditto.api_server.airdrop import AirdropSettlement

        if (
            asset != "alpha"
            or payee == self.policy.source
            or not 0 < amount <= self.policy.cap_rao
        ):
            return AirdropSettlement("failed", error="invalid custody terms")
        del run_id, recipient_key
        return AirdropSettlement(
            "uncertain",
            error="Awaiting off-VM custody and finalized receipt",
        )

    async def verify(
        self, reference: str, payee: str, amount: int, after: float
    ) -> str:
        chain = self.chain()
        block, index = map(int, reference.split(":"))
        if await chain.get_finalized_block_hash(0) != FINNEY:
            raise ValueError("wrong network")
        canonical = await chain.get_finalized_block_hash(block)
        if await chain.get_block_timestamp_ms(canonical) <= after * 1000:
            raise ValueError("pre-intent receipt")
        ext = await chain.get_extrinsic_at_block_hash(block, canonical, index)
        origin, args = _extract_transfer_stake(ext, allow_proxy=False)
        if not (
            origin == self.policy.source
            and _to_ss58(args.get("destination_coldkey")) == payee
            and _int_arg(args, "origin_netuid") == 118
            and _int_arg(args, "destination_netuid") == 118
            and _int_arg(args, "alpha_amount") == amount
            and await chain.check_extrinsic_success(canonical, index)
        ):
            raise ValueError("receipt does not prove this transfer")
        return f"finney:{canonical.lower()}:{index}"

    async def reconcile(
        self,
        maker: async_sessionmaker[AsyncSession],
        run_id: UUID,
        receipts: dict[str, str],
    ) -> None:
        from ditto.api_server.airdrop import _now

        async with maker() as session:
            rows = (
                await session.scalars(
                    select(AirdropRecipient).where(AirdropRecipient.run_id == run_id)
                )
            ).all()
            by_payee = {row.payee: row for row in rows}
            if receipts.keys() - by_payee.keys():
                raise HTTPException(409, "receipt outside approved run")
            terms = [
                (
                    row.position,
                    row.payee,
                    row.amount,
                    row.attempted_at,
                    row.status,
                    row.receipt,
                )
                for row in rows
                if row.payee in receipts
            ]

        proofs: dict[int, str] = {}
        for position, payee, amount, attempted, status, previous in terms:
            if attempted is None or status not in (
                "dispatching",
                "uncertain",
                "settled",
            ):
                raise HTTPException(409, "no custody intent for this payee")
            try:
                proof = await self.verify(
                    receipts[payee], payee, amount, attempted.timestamp()
                )
            except ValueError as exc:
                raise HTTPException(409, "invalid finalized transfer proof") from exc
            if previous and previous != proof:
                raise HTTPException(409, "different receipt already recorded")
            proofs[position] = proof

        async with maker() as session, session.begin():
            await session.execute(select(func.pg_advisory_xact_lock(490118)))
            for position, receipt in proofs.items():
                current = await session.get(
                    AirdropRecipient, (run_id, position), with_for_update=True
                )
                if current is None:
                    raise HTTPException(409, "missing recipient")
                if current.status == "settled" and current.receipt == receipt:
                    continue
                if (
                    current.status not in ("uncertain", "dispatching")
                    or await session.scalar(
                        select(AirdropRecipient.run_id)
                        .where(AirdropRecipient.receipt == receipt)
                        .limit(1)
                    )
                    is not None
                ):
                    raise HTTPException(
                        409, "receipt already used or recipient changed"
                    )
                current.status = "settled"
                current.receipt = receipt
                current.error = None
                current.settled_at = _now()
                await session.flush()
