"""Authenticated operator accounting for miner submission fees."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field

from ditto.api_models.admin_readmissions import MinerFeeReadmissionLane


class MinerFeeDay(BaseModel):
    model_config = ConfigDict(extra="ignore")

    date: date
    paid_submissions: int = Field(ge=0)
    gross_amount_rao: int = Field(ge=0)
    priced_submissions: int = Field(ge=0)
    gross_value_usd: Decimal = Field(ge=0)


class MinerFeeAddress(BaseModel):
    """One collection address with its all-time recorded fees."""

    model_config = ConfigDict(extra="ignore")

    payment_address: str
    is_current: bool
    paid_submissions: int = Field(ge=0)
    gross_amount_rao: int = Field(ge=0)
    """Upload lane: these sum to the summary's ``gross_amount_rao``."""
    readmissions: int = Field(ge=0)
    readmission_amount_rao: int = Field(ge=0)
    """Admitted readmissions whose proof is not in the upload lane, so adding
    this to ``gross_amount_rao`` counts every proof once."""
    first_payment_at: datetime | None
    last_payment_at: datetime | None


class AdminMinerFeeSummary(BaseModel):
    """Ledger-derived gross revenue; wallet holdings are intentionally separate."""

    model_config = ConfigDict(extra="ignore")

    generated_at: datetime
    payment_address: str
    paid_submissions: int = Field(ge=0)
    gross_amount_rao: int = Field(ge=0)
    priced_submissions: int = Field(ge=0)
    unpriced_submissions: int = Field(ge=0)
    gross_value_usd: Decimal = Field(ge=0)
    unique_paying_coldkeys: int = Field(ge=0)
    first_payment_at: datetime | None
    last_payment_at: datetime | None
    recent_days: list[MinerFeeDay]
    readmission: MinerFeeReadmissionLane | None = None
    """The SN-485 readmission lane. The totals above are the upload lane
    (``evaluation_payments``); add ``readmission.admitted_amount_rao`` for the
    whole. Credited readmissions and classified uploads are already above."""
    address_history: list[MinerFeeAddress] = Field(default_factory=list)
    """Every address in the payment records or the saved configuration."""
