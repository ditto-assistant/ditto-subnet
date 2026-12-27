"""Backroom-controllable submission-fee buyback-and-burn policy & ledger models.

Inspired by SN116's fee buyback-and-burn mechanism: a configurable percentage
(``buyback_burn_bps``, 0..10000 = 0.00%..100.00%) of verified miner submission
fees is earmarked to buy back SN118 Alpha on Subtensor and permanently burn or
recycle it (``burn_alpha`` / ``recycle_alpha``).

Platform owns the audited policy revisions, obligation accounting, dry-run
sweep preview, and immutable on-chain receipt ledger. Custody signing remains
strictly separate from the API process (fail-closed by default: ``mode="off"``,
``buyback_burn_bps=0``).
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    computed_field,
    model_validator,
)
from scalecodec.utils.ss58 import ss58_decode

BuybackMode = Literal["off", "shadow", "enforce"]
BurnAction = Literal["burn_alpha", "recycle_alpha"]

BASIS_POINTS_DENOMINATOR = 10_000
DEFAULT_MIN_SWEEP_RAO = 100_000_000  # 0.1 TAO
DEFAULT_MAX_SWEEP_RAO = 10_000_000_000  # 10 TAO
DEFAULT_MAX_SLIPPAGE_BPS = 200  # 2.00%
DEFAULT_SWEEP_CADENCE_HOURS = 24
DEFAULT_TARGET_NETUID = 118

_HEX_HASH_PATTERN = r"^0x[0-9a-fA-F]{64}$"
_SS58_PATTERN = r"^[1-9A-HJ-NP-Za-km-z]{32,64}$"


def _valid_ss58(address: str) -> str:
    try:
        ss58_decode(address, valid_ss58_format=42)
    except (TypeError, ValueError) as error:
        raise ValueError("must be a valid Bittensor SS58 address") from error
    return address


ExecutorColdkey = Annotated[
    str,
    Field(pattern=_SS58_PATTERN),
    AfterValidator(_valid_ss58),
]


def submission_fee_buyback_confirmation(
    *,
    mode: BuybackMode,
    buyback_burn_bps: int,
    burn_action: BurnAction,
    include_readmissions: bool = True,
) -> str:
    readmissions = "ON" if include_readmissions else "OFF"
    return (
        f"SET SUBMISSION FEE BUYBACK {mode.upper()} "
        f"{buyback_burn_bps}BPS {burn_action.upper()} "
        f"READMISSIONS:{readmissions}"
    )


def record_buyback_receipt_confirmation(
    *, tao_spent_rao: int, alpha_burned_rao: int, block_number: int
) -> str:
    return (
        f"RECORD SUBMISSION FEE BUYBACK RECEIPT "
        f"{tao_spent_rao} {alpha_burned_rao} {block_number}"
    )


class SubmissionFeeBuybackPolicy(BaseModel):
    """Operator-controlled buyback-and-burn policy for miner submission fees."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    mode: BuybackMode = "off"
    buyback_burn_bps: Annotated[int, Field(ge=0, le=BASIS_POINTS_DENOMINATOR)] = 0
    """Basis points (0..10000) of eligible submission fees earmarked for
    buyback-and-burn (e.g. 5000 = 50.00%, 10000 = 100.00%)."""
    burn_action: BurnAction = "burn_alpha"
    include_readmissions: bool = True
    min_sweep_rao: Annotated[int, Field(ge=1, le=1_000_000_000_000)] = (
        DEFAULT_MIN_SWEEP_RAO
    )
    max_sweep_rao: Annotated[int, Field(ge=1, le=10_000_000_000_000)] = (
        DEFAULT_MAX_SWEEP_RAO
    )
    max_slippage_bps: Annotated[int, Field(ge=10, le=1500)] = DEFAULT_MAX_SLIPPAGE_BPS
    sweep_cadence_hours: Annotated[int, Field(ge=1, le=720)] = (
        DEFAULT_SWEEP_CADENCE_HOURS
    )
    target_netuid: Annotated[int, Field(ge=1, le=65535)] = DEFAULT_TARGET_NETUID

    @computed_field  # type: ignore[prop-decorator]
    @property
    def buyback_burn_pct(self) -> float:
        return round(self.buyback_burn_bps / 100.0, 2)

    @model_validator(mode="after")
    def _validate_bounds(self) -> SubmissionFeeBuybackPolicy:
        if self.max_sweep_rao < self.min_sweep_rao:
            raise ValueError("max_sweep_rao must be >= min_sweep_rao")
        return self


DEFAULT_BUYBACK_POLICY = SubmissionFeeBuybackPolicy()


class SubmissionFeeBuybackRevisionView(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    revision: int
    parent_revision: int
    policy: SubmissionFeeBuybackPolicy
    reason: str
    actor: str
    created_at: datetime | None


class SubmissionFeeBuybackReceiptView(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    execution_id: UUID
    policy_revision: int
    burn_action: BurnAction
    target_netuid: int
    tao_spent_rao: int
    alpha_burned_rao: int
    block_number: int
    block_hash: str
    extrinsic_index: int
    extrinsic_hash: str
    executor_coldkey: str
    note: str
    actor: str
    created_at: datetime


class SubmissionFeeBuybackAccounting(BaseModel):
    """Forward-only piecewise obligation vs verified on-chain executions.

    Fees verified strictly before ``accrual_start_at`` (the timestamp of
    revision 1) are reported in ``historical_excluded_fees_rao`` and never
    create retroactive buyback liability.
    """

    model_config = ConfigDict(extra="ignore", frozen=True)

    generated_at: datetime
    deposit_address: str
    accrual_start_at: datetime | None = None
    historical_excluded_fees_rao: int = Field(default=0, ge=0)
    upload_fees_rao: int = Field(ge=0)
    readmission_fees_rao: int = Field(ge=0)
    gross_eligible_fees_rao: int = Field(ge=0)
    buyback_burn_bps: int = Field(ge=0, le=BASIS_POINTS_DENOMINATOR)
    buyback_burn_pct: float = Field(ge=0.0, le=100.0)
    target_buyback_rao: int = Field(ge=0)
    executed_tao_rao: int = Field(ge=0)
    pending_obligation_rao: int = Field(ge=0)
    total_alpha_burned_rao: int = Field(ge=0)
    receipt_count: int = Field(ge=0)
    last_execution_at: datetime | None = None


class AdminSubmissionFeeBuybackResponse(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    current: SubmissionFeeBuybackRevisionView
    history: list[SubmissionFeeBuybackRevisionView]
    accounting: SubmissionFeeBuybackAccounting
    recent_receipts: list[SubmissionFeeBuybackReceiptView]


class AdminSubmissionFeeBuybackRequest(BaseModel):
    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    expected_revision: Annotated[int, Field(ge=0)]
    policy: SubmissionFeeBuybackPolicy
    reason: Annotated[str, Field(min_length=8)]
    actor: Annotated[str, Field(min_length=1, max_length=120)] = "admin_api"
    confirmation: Annotated[str, Field(min_length=1, max_length=200)]


class SubmissionFeeBuybackSweepPreview(BaseModel):
    """Dry-run next sweep calculation (moves zero funds)."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    generated_at: datetime
    policy_revision: int
    mode: BuybackMode
    buyback_burn_bps: int
    buyback_burn_pct: float
    burn_action: BurnAction
    target_netuid: int
    deposit_address: str
    max_slippage_bps: int
    pending_obligation_rao: int
    sweep_amount_rao: int
    remaining_obligation_rao: int
    capped_by_max_sweep: bool
    eligible_to_execute: bool
    blocked_reason: str | None = None


class AdminRecordBuybackReceiptRequest(BaseModel):
    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    burn_action: BurnAction = "burn_alpha"
    target_netuid: Annotated[int, Field(ge=1, le=65535)] = DEFAULT_TARGET_NETUID
    tao_spent_rao: Annotated[int, Field(ge=1, le=100_000_000_000_000)]
    alpha_burned_rao: Annotated[int, Field(ge=1, le=1_000_000_000_000_000)]
    block_number: Annotated[int, Field(ge=1)]
    block_hash: Annotated[str, Field(pattern=_HEX_HASH_PATTERN)]
    extrinsic_index: Annotated[int, Field(ge=0, le=100_000)]
    extrinsic_hash: Annotated[str, Field(pattern=_HEX_HASH_PATTERN)]
    executor_coldkey: ExecutorColdkey
    note: Annotated[str, Field(min_length=4)]
    actor: Annotated[str, Field(min_length=1, max_length=120)] = "admin_api"
    confirmation: Annotated[str, Field(min_length=1, max_length=200)]
    verify_on_chain: bool = False
    """When True, independently verify the finalized burn/recycle extrinsic on Finney
    before appending the immutable receipt."""


class PublicSubmissionFeeBuybackReceiptView(BaseModel):
    """Public-safe receipt projection omitting internal operator notes and actor."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    execution_id: UUID
    policy_revision: int
    burn_action: BurnAction
    target_netuid: int
    tao_spent_rao: int
    alpha_burned_rao: int
    block_number: int
    block_hash: str
    extrinsic_index: int
    extrinsic_hash: str
    executor_coldkey: str
    created_at: datetime


class PublicSubmissionFeeBuybackResponse(BaseModel):
    """Public transparency view of SN118 submission-fee buyback-and-burn."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    policy_revision: int
    mode: BuybackMode
    buyback_burn_bps: int
    buyback_burn_pct: float
    burn_action: BurnAction
    include_readmissions: bool
    target_netuid: int
    accounting: SubmissionFeeBuybackAccounting
    recent_receipts: list[PublicSubmissionFeeBuybackReceiptView]
