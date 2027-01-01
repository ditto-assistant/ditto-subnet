"""Public wire models for the submission fees miners have paid."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict


class PublicSubmissionFeeTotals(BaseModel):
    """Totals only: no payer, address or transaction."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    amount_rao: int
    paid_uploads: int
    value_at_payment_usd_micros: int
    """Each fee at the TAO price recorded when it was paid."""
    unpriced_uploads: int
    """Fees with no recorded price. Their value is missing from the USD total."""


class PublicSubmissionFees(BaseModel):
    """Fees from agent uploads, generator uploads and paid readmissions."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    generated_at: datetime
    all_time: PublicSubmissionFeeTotals
    last_30_days: PublicSubmissionFeeTotals
