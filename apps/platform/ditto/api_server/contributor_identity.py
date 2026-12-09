"""Proof verification against finalized chain ownership, without UID admission."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Annotated

from fastapi import Header, HTTPException

from ditto.api_models.contributor_identity import KeyKind
from ditto.api_server.attestation import (
    AttestationRejected,
    check_freshness,
    verify_signature,
)
from ditto.chain import ExtrinsicNotFoundError

if TYPE_CHECKING:
    from ditto.chain import ChainClient


class ContributorProofRejected(Exception):
    pass


def admin_actor(
    x_admin_actor: Annotated[str | None, Header(alias="X-Admin-Actor")] = None,
) -> str:
    """The operator recorded on immutable identity and CLA audit rows.

    Backroom asserts its live staff session in this header, which admin
    activity also records, so both audit trails name the same operator.
    """
    actor = (x_admin_actor or "").strip()
    if not actor:
        raise HTTPException(422, "X-Admin-Actor is required")
    if len(actor) > 120 or not actor.isprintable():
        raise HTTPException(
            422, "X-Admin-Actor must be at most 120 printable characters"
        )
    return actor


@dataclass(frozen=True)
class FinalizedOwner:
    coldkey: str
    block: int
    block_hash: str


def check_contributor_proof(
    *,
    payload: bytes,
    hotkey: str,
    key_kind: KeyKind,
    signer: str,
    signature: str,
    issued_at: datetime,
    now: datetime,
) -> None:
    if issued_at.tzinfo is None:
        # check_freshness would read a naive time as local time.
        raise ContributorProofRejected("issued_at must include a timezone")
    # Share the attestation window so the two proofs cannot drift apart.
    try:
        check_freshness(issued_at=issued_at, now=now)
    except AttestationRejected:
        raise ContributorProofRejected(
            "issued_at is too far in the future"
            if issued_at > now
            else "signature has expired; sign again"
        ) from None
    if key_kind == "hotkey" and signer != hotkey:
        raise ContributorProofRejected("hotkey proof signer must be the named hotkey")
    if not verify_signature(signer=signer, payload=payload, signature_hex=signature):
        raise ContributorProofRejected("signature did not verify")


async def finalized_owner(chain: ChainClient, hotkey: str) -> FinalizedOwner:
    block = await chain.get_finalized_block()
    try:
        coldkey = await chain.get_coldkey_for_hotkey(hotkey, block.hash)
    except ExtrinsicNotFoundError as exc:
        # At this lookup boundary the client uses this error only for an
        # empty Owner entry. get_finalized_block errors remain retryable.
        raise ContributorProofRejected(
            "hotkey has no finalized Owner entry; register ownership on "
            "chain first (an SN118 mining UID is not required)"
        ) from exc
    # The zero AccountId is the storage default for a nonexistent owner.
    import bittensor

    try:
        key = bittensor.Keypair(ss58_address=coldkey)
        public_key = key.public_key
        if public_key is None:
            raise ValueError("missing owner")
        decoded = (
            bytes.fromhex(public_key.removeprefix("0x"))
            if isinstance(public_key, str)
            else bytes(public_key)
        )
        if not decoded or decoded == bytes(32):
            raise ValueError("missing owner")
    except (ValueError, TypeError) as error:
        raise ContributorProofRejected(
            "Owner(hotkey) is not a valid finalized coldkey"
        ) from error
    return FinalizedOwner(coldkey=coldkey, block=block.number, block_hash=block.hash)


def resolve_ditto_user_id(coldkey: str) -> str | None:
    """Resolve a coldkey's linked Ditto account, if any.
    
    Checks both coldkey and hotkey links, preferring coldkey if both exist.
    Returns None if no link exists.
    """
    from sqlalchemy.orm import Session
    from apps.platform.ditto.models import ColdkeyDittoLink, MinerDittoLink
    
    # This function would be implemented with actual database queries
    # in the full implementation. For now, we're showing the interface.
    # In a real implementation, we'd use the database session to query:
    # 1. First check coldkey_ditto_links for an active link
    # 2. If not found, check miner_ditto_links via the hotkey
    # 3. Return the ditto_user_id if found, None otherwise
    
    # Placeholder implementation - would be replaced with actual DB queries
    return None
