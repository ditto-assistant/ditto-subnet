"""Public totals of the submission fees miners have paid."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Annotated, Any, Final

from fastapi import APIRouter, Depends, Response
from sqlalchemy import ColumnElement, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ditto.api_models.public_submission_fees import (
    PublicSubmissionFees,
    PublicSubmissionFeeTotals,
)
from ditto.api_server.dependencies import get_session
from ditto.db.models import (
    EvaluationPayment,
    GeneratorSubmissionPayment,
    ReadmissionPayment,
)
from ditto.db.queries.payments import FEE_PAID

router = APIRouter(prefix="/public/submission-fees", tags=["public"])

# Rao times USD per TAO, divided by this, is millionths of a dollar.
_RAO_PER_MICRO_TAO: Final = Decimal(1000)

# Every table that holds a fee, and the rows in it that are fees. These match
# the fee revenue in the operator's economics report.
_FEE_TABLES: Final[tuple[tuple[Any, tuple[ColumnElement[bool], ...]], ...]] = (
    (EvaluationPayment, (FEE_PAID,)),
    (GeneratorSubmissionPayment, ()),
    (
        ReadmissionPayment,
        (
            ReadmissionPayment.outcome == "admitted",
            ReadmissionPayment.funding == "fresh",
        ),
    ),
)


async def _fee_totals(
    session: AsyncSession, *, since: datetime | None = None
) -> PublicSubmissionFeeTotals:
    count = amount = priced = 0
    value = Decimal(0)
    for table, conditions in _FEE_TABLES:
        statement = select(
            func.count(),
            func.coalesce(func.sum(table.amount_rao), 0),
            func.count(table.tao_usd_rate),
            func.coalesce(func.sum(table.amount_rao * table.tao_usd_rate), 0),
        ).where(*conditions)
        if since is not None:
            statement = statement.where(table.timestamp >= since)
        row = (await session.execute(statement.select_from(table))).one()
        count += int(row[0])
        amount += int(row[1])
        priced += int(row[2])
        value += Decimal(row[3])
    return PublicSubmissionFeeTotals(
        amount_rao=amount,
        paid_uploads=count,
        value_at_payment_usd_micros=round(value / _RAO_PER_MICRO_TAO),
        unpriced_uploads=count - priced,
    )


@router.get("", response_model=PublicSubmissionFees)
async def get_public_submission_fees(
    response: Response,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> PublicSubmissionFees:
    """Fees miners have paid, in TAO and in USD at the time of each payment."""
    response.headers["Cache-Control"] = "public, max-age=300"
    now = datetime.now(UTC)
    return PublicSubmissionFees(
        generated_at=now,
        all_time=await _fee_totals(session),
        last_30_days=await _fee_totals(session, since=now - timedelta(days=30)),
    )
