"""Wire shapes for ``/upload/credits``: the free uploads a miner can use."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal

from pydantic import UUID4, BaseModel, Field

from ditto.api_models.upload import (
    _BLOCK_HASH_PATTERN,
    _SIGNATURE_HEX_PATTERN,
    _SS58_PATTERN,
)


class UploadCreditsRequest(BaseModel):
    """Body of ``POST /upload/credits``, signed by the hotkey.

    The hotkey signs
    ``ditto-upload-credits-v1:{hotkey}:{signature_timestamp}:{signature_nonce}``,
    so nobody can read the credits of a hotkey they do not hold.
    """

    hotkey: Annotated[str, Field(pattern=_SS58_PATTERN)]
    signature: Annotated[str, Field(pattern=_SIGNATURE_HEX_PATTERN)]
    signature_timestamp: Annotated[int, Field(ge=1, le=2**63 - 1)]
    signature_nonce: UUID4


class UploadCreditProof(BaseModel):
    """What the CLI sends with the upload to use the credit. Miners never see it."""

    block_hash: Annotated[str, Field(pattern=_BLOCK_HASH_PATTERN)]
    block_number: Annotated[int, Field(ge=1)]
    extrinsic_index: Annotated[int, Field(ge=0)]


class UploadCreditView(BaseModel):
    """One free upload."""

    original_agent_name: str
    """The earlier upload this credit was given for."""

    original_agent_version: int | None = None
    state: Literal["unspent", "spent", "expired"]
    granted_at: datetime
    expires_at: datetime

    used_by_agent_name: str | None = None
    """The upload the credit paid for, once it is spent."""

    used_by_agent_version: int | None = None

    proof: UploadCreditProof | None = None
    """Set only for an unspent credit in the signed ``/upload/credits`` answer."""


class UploadCreditsResponse(BaseModel):
    """Every credit of the coldkey that owns the hotkey on chain."""

    hotkey_registered: bool
    """A credit needs a registered hotkey when it is used."""

    owner_known: bool
    """``False`` when the chain names no owner for the hotkey, which is so until
    it is registered once. :attr:`credits` is then empty."""

    credits: list[UploadCreditView]
    """Unspent first, the one that expires first at the top."""
