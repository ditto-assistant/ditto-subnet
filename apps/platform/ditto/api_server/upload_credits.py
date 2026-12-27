"""The free upload credits of the coldkey that owns a hotkey on chain."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING

from fastapi import HTTPException

from ditto.api_models.upload_credits import (
    UploadCreditProof,
    UploadCreditsResponse,
    UploadCreditView,
)
from ditto.api_server.contributor_identity import (
    ContributorProofRejected,
    finalized_owner,
)
from ditto.chain import ChainError
from ditto.db.queries.upload_credit_grants import (
    GRANT_BLOCK_NUMBER,
    UploadCreditGrantRow,
    list_owner_upload_credits,
)

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from ditto.chain import ChainClient

CREDIT_EXISTS_MESSAGE = (
    "You have a free upload credit, so no payment was asked for. Update the Ditto "
    "CLI and run `ditto upload` again: it finds the credit and uses it. To pay "
    "instead and keep the credit, update and add --no-credit."
)


def upload_credits_payload(
    *, hotkey: str, signature_timestamp: int, signature_nonce: object
) -> bytes:
    """The exact bytes the hotkey signs. Its own domain: an upload signature
    cannot list credits, and this one cannot upload."""
    return (
        f"ditto-upload-credits-v1:{hotkey}:{signature_timestamp}:{signature_nonce}"
    ).encode("ascii")


def _printable(name: str) -> str:
    """Agent names are miner input that ends up in a terminal."""
    return "".join(char for char in name if char.isprintable())


def _view(row: UploadCreditGrantRow, *, with_proof: bool) -> UploadCreditView:
    return UploadCreditView(
        original_agent_name=_printable(row.agent_name),
        original_agent_version=row.agent_version,
        state=row.state,
        granted_at=row.grant.granted_at,
        expires_at=row.expires_at,
        used_by_agent_name=(
            _printable(row.spent_agent_name) if row.spent_agent_name else None
        ),
        used_by_agent_version=row.spent_agent_version,
        proof=(
            UploadCreditProof(
                block_hash=row.grant.block_hash,
                block_number=GRANT_BLOCK_NUMBER,
                extrinsic_index=row.grant.extrinsic_index,
            )
            if with_proof and row.state == "unspent"
            else None
        ),
    )


async def load_upload_credits(
    session: AsyncSession,
    chain: ChainClient,
    *,
    hotkey: str,
    netuid: int,
    with_proof: bool,
) -> UploadCreditsResponse:
    """List the credits ``hotkey`` can use. The caller has authenticated it.

    The chain is read first, before the session takes a pooled connection.

    Raises:
        HTTPException: 503 when the chain cannot be read. An outage must never
            look like "no credits", because the miner would then pay.
    """
    try:
        registration = await chain.get_hotkey_registration(hotkey, netuid=netuid)
        try:
            owner = (await finalized_owner(chain, hotkey)).coldkey
        except ContributorProofRejected:
            owner = None
    except ChainError as error:
        raise HTTPException(503, "chain unavailable; retry shortly") from error
    rows = (
        await list_owner_upload_credits(
            session, miner_coldkey=owner, now=datetime.now(UTC)
        )
        if owner is not None
        else []
    )
    return UploadCreditsResponse(
        hotkey_registered=registration.registered,
        owner_known=owner is not None,
        credits=[_view(row, with_proof=with_proof) for row in rows],
    )
