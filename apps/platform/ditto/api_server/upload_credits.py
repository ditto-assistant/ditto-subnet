"""The free upload credits of the coldkey that owns a hotkey on chain."""

from __future__ import annotations

import asyncio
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
    "CLI: in your ditto-subnet folder, run `git pull && uv sync`. Then run "
    "`uv run ditto upload` again with the same options: it finds the credit and "
    "uses it. To pay instead and keep the credit, update and add --no-credit."
)


# Every lookup reads the chain, and anyone can sign with a new hotkey. These bound
# the reads in flight; the page has its own, so it cannot slow the CLI down.
_CLI_READS = asyncio.Semaphore(8)
_PAGE_READS = asyncio.Semaphore(2)
_READ_SLOT_WAIT_S = 10.0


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


async def _finalized_coldkey(chain: ChainClient, hotkey: str) -> str | None:
    try:
        return (await finalized_owner(chain, hotkey)).coldkey
    except ContributorProofRejected:
        return None


async def has_unspent_credit(
    session: AsyncSession, chain: ChainClient, *, hotkey: str
) -> bool:
    """Whether the finalized owner of ``hotkey`` can still upload for free."""
    try:
        owner = await _finalized_coldkey(chain, hotkey)
    except ChainError as error:
        raise HTTPException(503, "chain unavailable; retry shortly") from error
    if owner is None:
        return False
    rows = await list_owner_upload_credits(
        session, miner_coldkey=owner, now=datetime.now(UTC)
    )
    return any(row.state == "unspent" for row in rows)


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
    slots = _CLI_READS if with_proof else _PAGE_READS
    try:
        await asyncio.wait_for(slots.acquire(), _READ_SLOT_WAIT_S)
    except TimeoutError as error:
        raise HTTPException(503, "too many lookups; retry shortly") from error
    try:
        registration = await chain.get_hotkey_registration(hotkey, netuid=netuid)
        owner = await _finalized_coldkey(chain, hotkey)
    except ChainError as error:
        raise HTTPException(503, "chain unavailable; retry shortly") from error
    finally:
        slots.release()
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
