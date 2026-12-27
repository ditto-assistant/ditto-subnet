"""Wire models for hotkey/coldkey Ditto account links (Sign in with Ditto)."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

DittoLinkClient = Literal["dashboard", "cli"]
DittoLinkSubjectKind = Literal["hotkey", "coldkey"]
DittoLinkAttemptStatus = Literal[
    "pending", "identity_verified", "authenticated", "linked", "failed", "expired"
]

COLDKEY_DITTO_LINK_START_DOMAIN = "ditto-coldkey-ditto-link-start:v1"
COLDKEY_DITTO_LINK_CONFIRM_DOMAIN = "ditto-coldkey-ditto-link-confirm:v1"
COLDKEY_DITTO_LINK_UNLINK_DOMAIN = "ditto-coldkey-ditto-link-unlink:v1"
COLDKEY_DITTO_LINK_STATUS_DOMAIN = "ditto-coldkey-ditto-link-status:v1"

_SS58_PATTERN = r"^[1-9A-HJ-NP-Za-km-z]{47,48}$"
_SIG_PATTERN = r"^(0x)?[0-9a-fA-F]{128}$"

Ss58Address = Annotated[str, Field(pattern=_SS58_PATTERN)]
HexSignature = Annotated[str, Field(pattern=_SIG_PATTERN)]


def _issued_stamp(issued_at: datetime) -> str:
    return issued_at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def coldkey_ditto_link_start_message(
    *,
    netuid: int,
    miner_coldkey: str,
    client: DittoLinkClient,
    enable_payments: bool,
    nonce: UUID,
    issued_at: datetime,
) -> bytes:
    """Canonical bytes a coldkey signs to start a Ditto OAuth link attempt."""
    issued = _issued_stamp(issued_at)
    flag = "1" if enable_payments else "0"
    return (
        f"{COLDKEY_DITTO_LINK_START_DOMAIN}:{netuid}:{miner_coldkey}:"
        f"{client}:{flag}:{nonce}:{issued}"
    ).encode()


def coldkey_ditto_link_confirm_message(
    *,
    netuid: int,
    attempt_id: UUID,
    miner_coldkey: str,
    nonce: UUID,
    issued_at: datetime,
) -> bytes:
    """Canonical bytes a coldkey signs to confirm a Ditto OAuth link attempt."""
    issued = _issued_stamp(issued_at)
    return (
        f"{COLDKEY_DITTO_LINK_CONFIRM_DOMAIN}:{netuid}:{attempt_id}:"
        f"{miner_coldkey}:{nonce}:{issued}"
    ).encode()


def coldkey_ditto_link_unlink_message(
    *,
    netuid: int,
    miner_coldkey: str,
    nonce: UUID,
    issued_at: datetime,
) -> bytes:
    """Canonical bytes a coldkey signs to revoke its Ditto account link."""
    issued = _issued_stamp(issued_at)
    return (
        f"{COLDKEY_DITTO_LINK_UNLINK_DOMAIN}:{netuid}:{miner_coldkey}:{nonce}:{issued}"
    ).encode()


def coldkey_ditto_link_status_message(
    *,
    netuid: int,
    miner_coldkey: str,
    nonce: UUID,
    issued_at: datetime,
) -> bytes:
    """Canonical bytes a coldkey signs to read its Ditto account link."""
    issued = _issued_stamp(issued_at)
    return (
        f"{COLDKEY_DITTO_LINK_STATUS_DOMAIN}:{netuid}:{miner_coldkey}:{nonce}:{issued}"
    ).encode()


class ColdkeyDittoLinkView(BaseModel):
    """One coldkey's Ditto account link, proved by coldkey signature + OIDC."""

    model_config = ConfigDict(extra="ignore")

    miner_coldkey: str
    ditto_user_id: str
    ditto_email: str | None = None
    granted_scopes: list[str] = Field(default_factory=list)
    credits_spend_enabled: bool = False
    linked_via: DittoLinkClient
    created_at: datetime
    updated_at: datetime


class MinerDittoLinkView(BaseModel):
    """One hotkey's Ditto account link as the miner sees it.

    ``ditto_user_id`` is the verified OIDC subject; nothing here was supplied
    by the caller.
    """

    model_config = ConfigDict(extra="ignore")

    miner_hotkey: str
    ditto_user_id: str
    ditto_email: str | None = None
    miner_coldkey: str | None = None
    granted_scopes: list[str] = Field(default_factory=list)
    credits_spend_enabled: bool = False
    linked_via: DittoLinkClient
    created_at: datetime
    updated_at: datetime


class MinerDittoLinkResponse(BaseModel):
    model_config = ConfigDict(extra="ignore")

    enabled: bool
    allow_spend_scope: bool = False
    link: MinerDittoLinkView | None = None
    coldkey_link: ColdkeyDittoLinkView | None = None


class MinerDittoLinkStartRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    client: DittoLinkClient = "dashboard"
    return_to: str | None = Field(default=None, max_length=500)
    enable_payments: bool = False


class MinerDittoLinkStartResponse(BaseModel):
    model_config = ConfigDict(extra="ignore")

    attempt_id: UUID
    authorize_url: str
    expires_in: int
    requested_scopes: list[str] = Field(default_factory=list)


class MinerDittoLinkAttemptResponse(BaseModel):
    """One attempt. ``identity_verified`` means Ditto signed someone in but
    that person has not yet accepted the hotkey; ``authenticated`` carries who
    accepted, so the miner can confirm the pairing before anything is written.
    Identity fields are only present once the Ditto side has accepted."""

    model_config = ConfigDict(extra="ignore")

    attempt_id: UUID
    subject_kind: DittoLinkSubjectKind = "hotkey"
    status: DittoLinkAttemptStatus
    error: str | None = None
    ditto_user_id: str | None = None
    ditto_email: str | None = None
    miner_hotkey: str | None = None
    miner_coldkey: str | None = None
    requested_scopes: list[str] = Field(default_factory=list)
    granted_scopes: list[str] = Field(default_factory=list)
    credits_spend_enabled: bool = False
    link: MinerDittoLinkView | None = None
    github_proof_attempt_id: UUID | None = None
    coldkey_link: ColdkeyDittoLinkView | None = None


class ColdkeyDittoLinkStartRequest(BaseModel):
    """Coldkey-signed request to begin a direct coldkey ↔ Ditto OAuth link."""

    model_config = ConfigDict(extra="ignore")

    miner_coldkey: Ss58Address
    client: DittoLinkClient = "cli"
    return_to: str | None = Field(default=None, max_length=500)
    enable_payments: bool = False
    nonce: UUID
    issued_at: AwareDatetime
    signature: HexSignature


class ColdkeyDittoLinkStartResponse(BaseModel):
    model_config = ConfigDict(extra="ignore")

    attempt_id: UUID
    authorize_url: str
    expires_in: int
    requested_scopes: list[str] = Field(default_factory=list)
    # Bearer token bound to this attempt so the caller that signed /start can
    # poll attempt status without re-signing on every poll interval.
    poll_token: str


class ColdkeyDittoLinkConfirmRequest(BaseModel):
    """Coldkey-signed confirmation finalizing a coldkey ↔ Ditto link."""

    model_config = ConfigDict(extra="ignore")

    miner_coldkey: Ss58Address
    nonce: UUID
    issued_at: AwareDatetime
    signature: HexSignature


class ColdkeyDittoLinkSignedRequest(BaseModel):
    """Coldkey-signed status or unlink request."""

    model_config = ConfigDict(extra="ignore")

    miner_coldkey: Ss58Address
    nonce: UUID
    issued_at: AwareDatetime
    signature: HexSignature


class ColdkeyDittoLinkResponse(BaseModel):
    model_config = ConfigDict(extra="ignore")

    enabled: bool
    allow_spend_scope: bool = False
    link: ColdkeyDittoLinkView | None = None
