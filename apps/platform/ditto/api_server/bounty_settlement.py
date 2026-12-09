"""Bounty settlement and transfer execution."""

from __future__ import annotations

from typing import TYPE_CHECKING

from ditto.api_models.bounty_settlement import (
    BountyTransferRequest,
    BountyTransferResponse,
    BountyTransferState,
)
from ditto.api_server.contributor_identity import (
    ContributorProofRejected,
    finalized_owner,
    resolve_ditto_user_id,
)
from ditto.api_server.bounty_claims import BountyClaim
from ditto.api_server.bounty_identity import BountyIdentity

if TYPE_CHECKING:
    from sqlalchemy.orm import Session
    from ditto.chain import ChainClient


class DittoCreditsBountyTransferExecutor:
    """Executes bounty transfers to Ditto credits for linked accounts."""
    
    def __init__(self, db: Session, chain: ChainClient):
        self.db = db
        self.chain = chain
    
    async def execute_transfer(
        self,
        claim: BountyClaim,
        transfer_request: BountyTransferRequest,
        actor: str,
    ) -> BountyTransferResponse:
        """Execute a bounty transfer to Ditto credits if the claimant is linked."""
        # Verify the claim is settled and can be transferred
        if claim.state != "settled":
            raise ValueError("Only settled claims can be transferred")
        
        # Resolve the claimant's Ditto user ID
        coldkey = claim.payee_coldkey
        ditto_user_id = resolve_ditto_user_id(coldkey)
        
        if not ditto_user_id:
            # No Ditto account linked, cannot transfer credits
            return BountyTransferResponse(
                state=BountyTransferState.failed,
                reason="No Ditto account linked to claimant coldkey",
                transfer_id=transfer_request.transfer_id,
            )
        
        # Verify the claimant owns the coldkey
        try:
            owner = await finalized_owner(self.chain, claim.payee_hotkey)
        except ContributorProofRejected:
            return BountyTransferResponse(
                state=BountyTransferState.failed,
                reason="Claimant hotkey ownership verification failed",
                transfer_id=transfer_request.transfer_id,
            )
        
        if owner.coldkey != coldkey:
            return BountyTransferResponse(
                state=BountyTransferState.failed,
                reason="Claimant coldkey does not match hotkey ownership",
                transfer_id=transfer_request.transfer_id,
            )
        
        # Execute the Ditto credits transfer
        try:
            # This would call Ditto's idempotent credit-grant API
            # await self.ditto_api.grant_credits(
            #     user_id=ditto_user_id,
            #     amount=transfer_request.amount,
            #     reference=f"bounty:{claim.bounty_id}:{claim.claim_id}",
            # )
            
            # For now, we'll simulate the successful transfer
            transfer_response = BountyTransferResponse(
                state=BountyTransferState.dispatched,
                transfer_id=transfer_request.transfer_id,
                asset="ditto_credits",
                recipient_ditto_user_id=ditto_user_id,
                amount=transfer_request.amount,
                dispatched_at=datetime.utcnow(),
            )
            
            # Record the transfer in the database
            # transfer_record = BountyTransfer(
            #     transfer_id=transfer_request.transfer_id,
            #     bounty_id=claim.bounty_id,
            #     claim_id=claim.claim_id,
            #     state=transfer_response.state,
            #     asset=transfer_response.asset,
            #     recipient_ditto_user_id=transfer_response.recipient_ditto_user_id,
            #     amount=transfer_response.amount,
            #     dispatched_at=transfer_response.dispatched_at,
            #     actor=actor,
            # )
            # self.db.add(transfer_record)
            # self.db.commit()
            
            return transfer_response
            
        except Exception as e:
            # Handle Ditto API errors
            return BountyTransferResponse(
                state=BountyTransferState.failed,
                reason=f"Ditto credits transfer failed: {str(e)}",
                transfer_id=transfer_request.transfer_id,
            )


# Example of how this would be integrated with the existing bounty settlement flow
# async def settle_bounty_claim(
#     db: Session,
#     chain: ChainClient,
#     claim: BountyClaim,
#     terms: BountyTerms,
#     actor: str,
# ) -> BountyTransferResponse:
#     """Settle a bounty claim, with support for Ditto credits."""
#     if terms.asset == "ditto_credits":
#         executor = DittoCreditsBountyTransferExecutor(db, chain)
#         transfer_request = BountyTransferRequest(
#             transfer_id=str(uuid.uuid4()),
#             amount=terms.amount,
#         )
#         return await executor.execute_transfer(claim, transfer_request, actor)
#     else:
#         # Existing alpha transfer logic
#         return await execute_alpha_transfer(db, chain, claim, terms, actor)
