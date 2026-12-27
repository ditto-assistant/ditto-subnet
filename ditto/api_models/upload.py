"""Wire shapes for the ``/upload/*`` endpoints."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import UUID4, BaseModel, Field, model_validator

from ditto.api_models.agent_status import AgentStatus

# SS58 addresses are 47-48 chars from the base58 alphabet (no 0, O, I, l).
_SS58_PATTERN = r"^[1-9A-HJ-NP-Za-km-z]{47,48}$"

# SHA256 hex = 64 lowercase hex chars.
_SHA256_PATTERN = r"^[0-9a-f]{64}$"

# sr25519 signature = 64 bytes = 128 hex chars (case-insensitive accepted).
_SIGNATURE_HEX_PATTERN = r"^[0-9a-fA-F]{128}$"

# Substrate block hash = 0x + 64 hex chars (case-insensitive).
_BLOCK_HASH_PATTERN = r"^0x[0-9a-fA-F]{64}$"


class EvalPricingResponse(BaseModel):
    """Returned by ``GET /upload/eval-pricing``."""

    amount_rao: Annotated[int, Field(ge=1)]
    """TAO amount in rao (1 TAO = 1e9 rao) the miner must pay."""

    send_address: Annotated[str, Field(pattern=_SS58_PATTERN)]
    """Ditto-controlled SS58 receive address for the upload fee."""


class UploadCheckRequest(BaseModel):
    """Body of ``POST /upload/check``.

    The hotkey signs the domain-separated upload v2 payload containing the
    digest, Unix timestamp, and random request nonce.
    """

    hotkey: Annotated[str, Field(pattern=_SS58_PATTERN)]
    """Submitting miner's SS58 hotkey."""

    sha256: Annotated[str, Field(pattern=_SHA256_PATTERN)]
    """Lowercase hex of the tarball SHA-256 digest."""

    name: Annotated[str, Field(min_length=1, max_length=64)] | None = None
    """Optional name hint for accepted-artifact retry checks.

    Older clients may omit it; the multipart endpoint always rechecks the name.
    """

    file_size_bytes: Annotated[int, Field(ge=1)]
    """Tarball size in bytes. Server caps at MAX_TARBALL_SIZE_BYTES."""

    signature: Annotated[str, Field(pattern=_SIGNATURE_HEX_PATTERN)]
    """Hex sr25519 signature over the upload v2 payload."""

    signature_timestamp: Annotated[int, Field(ge=1, le=2**63 - 1)]
    """Unix timestamp in seconds, signed with the hotkey."""

    signature_nonce: UUID4
    """New random nonce for this request, signed with the hotkey."""

    allow_identical_rescore: bool = False
    """Explicitly permit buying another seed for byte-identical source.

    The platform refuses an identical resubmission by default so an accidental
    duplicate cannot spend TAO. Setting this is the only way to deliberately
    purchase a second, independently seeded run of the same bytes -- so a client
    that cannot send it has no way to ask for one.
    """

    reserve_submission_slot: bool = False
    """Ask the platform to reserve eligibility before any payment is sent."""

    pay_without_credit: bool = False
    """The miner chose to pay although the owner may have a free upload credit.

    Without it, a check that would lead to a payment is refused with 1107 while
    the owner has an unspent credit. Older clients never send it, so they are
    told to update instead of being charged.
    """

    payment_block_hash: Annotated[str, Field(pattern=_BLOCK_HASH_PATTERN)] | None = None
    payment_block_number: Annotated[int, Field(ge=1)] | None = None
    payment_extrinsic_index: Annotated[int, Field(ge=0)] | None = None

    @model_validator(mode="after")
    def finalized_payment_proof_is_all_or_none(self) -> UploadCheckRequest:
        """A finalized proof authorizes reuse; partial identity never can."""
        supplied = (
            self.payment_block_hash is not None,
            self.payment_block_number is not None,
            self.payment_extrinsic_index is not None,
        )
        if any(supplied) and not all(supplied):
            raise ValueError("finalized payment proof fields must be supplied together")
        return self


class UploadCheckResponse(BaseModel):
    """Returned by ``POST /upload/check``.

    Parallel ``error_codes`` + ``messages`` arrays let the miner CLI
    branch on numeric codes while still surfacing human-readable
    reasons in logs.
    """

    ok: bool
    """``True`` iff every server-side validation passed."""

    error_codes: list[int]
    """One entry per failed validation. Empty when ``ok``."""

    messages: list[str]
    """Parallel array of human-readable failure reasons. Empty when ``ok``."""

    payment_required: bool = True
    """False when an existing same-owner artifact makes payment unnecessary."""

    identical_agent_id: UUID | None = None
    """Existing same-owner submission when identical bytes were detected."""

    identical_agent_status: AgentStatus | None = None
    """Current lifecycle state of :attr:`identical_agent_id`."""

    readmission_kind: Literal["identical_rescore"] | None = None
    """Set while the SN-485 readmission fee is active and this upload re-runs
    the owner's own unchanged agent (``allow_identical_rescore``): it is a
    readmission at the same fee and cooldown."""

    readmission_of_agent_id: UUID | None = None
    """The owner's existing agent this upload readmits."""

    retry_at: datetime | None = None
    """UTC timestamp when an owner coldkey blocked by cooldown may retry."""

    admission_token: UUID | None = None
    """Opaque pre-payment reservation consumed by the matching upload."""

    admission_expires_at: datetime | None = None
    """UTC expiry of :attr:`admission_token`."""

    cooldown_seconds: Annotated[int, Field(ge=60, le=86400)] | None = None
    """Platform-controlled owner cooldown used for this decision."""

    payment_amount_rao: Annotated[int, Field(ge=1)] | None = None
    """Fee bound to this admission; preferred over a separate live quote."""

    payment_send_address: Annotated[str, Field(pattern=_SS58_PATTERN)] | None = None
    """Payment destination bound to this admission."""

    netuid: Annotated[int, Field(ge=0)] | None = None
    """Netuid this platform deployment is bound to.

    Authoritative target for anything a client does on chain in response to
    :data:`ERROR_CODE_HOTKEY_NOT_REGISTERED`. A client that registers against
    a locally configured netuid instead can recycle TAO on the wrong subnet
    and still fail this check, since being unregistered on both subnets
    hides the disagreement. ``None`` only from a server predating this field;
    clients must refuse to register rather than fall back to a local guess.
    """

    subtensor_network: str | None = None
    """Subtensor network this platform deployment reads registration from.

    Pairs with :attr:`netuid`: the right netuid on the wrong chain is still
    the wrong target. ``None`` only from a server predating this field.
    """


class UploadAgentResponse(BaseModel):
    """Returned by ``POST /upload/agent`` on a successful upload.

    A new artifact returns its server-generated identity. An accidental
    byte-identical upload returns the *existing* identity plus a reusable
    payment credit disposition, so the miner can fund different source without
    paying again. Both cases are HTTP 200, and
    :attr:`payment_disposition` is the only field that tells them apart.
    """

    agent_id: UUID
    """Server-generated UUID identifying the inserted agent row. Use
    this to track screening + evaluation status via the retrieval
    endpoints."""

    version: Annotated[
        int,
        Field(
            ge=1,
            description="1-based submission version for this hotkey and agent name.",
        ),
    ]

    status: AgentStatus
    """Lifecycle state of the returned agent.

    ``uploaded`` immediately after a successful new upload; the
    platform-operated screening service advances it shortly after. When the
    upload was an identical duplicate this is the *existing* agent's state
    instead, which can be any later state.
    """

    payment_disposition: Literal["consumed", "credit_consumed", "reusable_credit"] = (
        "consumed"
    )
    """Whether this proof funded the returned agent or remains reusable.

    ``reusable_credit`` means the upload was byte-identical to an existing
    same-owner submission: no new evaluation was purchased, the returned
    ``agent_id`` is the pre-existing one, and the payment is banked as a credit
    for a future upload of different source. Reporting that as an ordinary
    success is what makes a miner believe they bought a run they did not.
    """

    credit_for_agent_id: UUID | None = None
    """Existing identical submission that caused a reusable credit."""

    readmission_kind: Literal["identical_rescore", "near_duplicate"] | None = None
    """Set when this accepted upload was classified as a readmission of the
    owner's own lineage (SN-485, only while the fee is active)."""

    readmission_of_agent_id: UUID | None = None
    """The owner's existing agent this upload readmits."""
