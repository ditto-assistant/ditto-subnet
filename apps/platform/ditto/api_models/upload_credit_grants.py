"""Admin contract for operator-granted upload credits."""

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, StringConstraints


class UploadCreditGrantRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: Annotated[str, StringConstraints(strip_whitespace=True, min_length=8)]
    actor: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=320)
    ]
    #: Must equal the original upload's artifact SHA-256.
    expected_sha256: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
    #: Must equal ``CREDIT <agent_id>``.
    confirmation: Annotated[str, StringConstraints(max_length=80)]


class UploadCreditGrantView(BaseModel):
    """One grant and what became of its credit."""

    original_agent_id: UUID
    original_agent_name: str
    #: The hotkey of the original upload.
    miner_hotkey: str
    #: The owner of the credit. Any registered hotkey this coldkey owns on chain
    #: can spend it.
    miner_coldkey: str
    original_amount_rao: int
    reason: str
    granted_by: str
    #: ``verified``: Backroom proved that ``granted_by`` made the request.
    #: ``automated_sla_policy``: issued by the automated >SLA wait sweep. Any
    #: other value: the name is only what the request said.
    operator_proof: Literal[
        "verified", "missing", "invalid", "unavailable", "automated_sla_policy"
    ]
    granted_at: datetime
    state: Literal["unspent", "spent", "expired"]
    expires_at: datetime
    #: The upload that spent the credit.
    spent_agent_id: UUID | None = None
    #: Only for a CLI too old to find the credit by itself. A current
    #: ``ditto upload`` needs no flags.
    upload_flags: str


class UploadCreditGrantList(BaseModel):
    grants: list[UploadCreditGrantView]
    generated_at: datetime


class UploadCreditPreview(BaseModel):
    """What a grant would do for one upload. Reading this changes nothing."""

    original_agent_id: UUID
    original_agent_name: str
    agent_status: str
    #: Scores stored for the upload, in every bench version.
    score_count: int
    submitted_at: datetime
    artifact_sha256: str
    miner_hotkey: str
    miner_coldkey: str | None
    original_amount_rao: int | None
    can_grant: bool
    refusal: Literal["no_recorded_payment", "already_granted", "hotkey_banned"] | None
    confirmation: str
    expires_after_days: int
    #: The earlier grant when ``refusal`` is ``already_granted``.
    grant: UploadCreditGrantView | None = None
    generated_at: datetime
