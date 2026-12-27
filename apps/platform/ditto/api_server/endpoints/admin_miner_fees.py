"""Read-only admin accounting for miner upload fees."""

from __future__ import annotations

import csv
import io
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response
from sqlalchemy import (
    Uuid,
    and_,
    case,
    distinct,
    func,
    literal,
    null,
    select,
    union_all,
)
from sqlalchemy.ext.asyncio import AsyncSession

from ditto.api_models.admin_miner_fees import (
    AdminMinerFeeSummary,
    MinerFeeAddress,
    MinerFeeDay,
)
from ditto.api_models.admin_readmissions import MinerFeeReadmissionLane
from ditto.api_server.dependencies import get_session
from ditto.api_server.endpoints.admin_quarantine import require_admin
from ditto.db.models import (
    EvaluationPayment,
    ReadmissionPayment,
    SubmissionDepositAddressRevision,
)
from ditto.db.queries.payments import FEE_PAID
from ditto.db.queries.readmission import readmission_fee_totals
from ditto.db.queries.submission_deposit_address import (
    effective_submission_deposit_address,
)

router = APIRouter(prefix="/admin/miner-fees", tags=["admin"])
SessionDep = Annotated[AsyncSession, Depends(get_session)]
AdminDep = Annotated[None, Depends(require_admin)]
_RAO_PER_TAO = Decimal("1000000000")


# A readmission refused after payment is also banked as an upload credit, so its
# proof is in both tables. Only the upload row counts then.
_READMISSION_ONLY = and_(
    ReadmissionPayment.outcome == "admitted",
    ~select(EvaluationPayment.block_hash)
    .where(
        EvaluationPayment.block_hash == ReadmissionPayment.block_hash,
        EvaluationPayment.extrinsic_index == ReadmissionPayment.extrinsic_index,
    )
    .exists(),
)


def _usd_value() -> object:
    return EvaluationPayment.amount_rao * EvaluationPayment.tao_usd_rate / _RAO_PER_TAO


async def _address_history(
    session: AsyncSession, *, current: str, default: str
) -> list[MinerFeeAddress]:
    """Fees per collection address, plus configured addresses never paid."""
    lanes: list[dict[str, tuple[int, int, datetime, datetime]]] = []
    for table, only in (
        (EvaluationPayment, FEE_PAID),
        (ReadmissionPayment, _READMISSION_ONLY),
    ):
        statement = select(
            table.dest_address,
            func.count(),
            func.sum(table.amount_rao),
            func.min(table.timestamp),
            func.max(table.timestamp),
        )
        statement = statement.where(only).group_by(table.dest_address)
        lanes.append(
            {
                address: (int(count), int(amount), first, last)
                for address, count, amount, first, last in (
                    await session.execute(statement)
                ).tuples()
            }
        )
    uploads, readmissions = lanes
    configured = await session.scalars(
        select(SubmissionDepositAddressRevision.payment_address).distinct()
    )
    history = []
    for address in {current, default, *configured, *uploads, *readmissions}:
        seen = [lane[address] for lane in lanes if address in lane]
        history.append(
            MinerFeeAddress(
                payment_address=address,
                is_current=address == current,
                paid_submissions=uploads[address][0] if address in uploads else 0,
                gross_amount_rao=uploads[address][1] if address in uploads else 0,
                readmissions=readmissions[address][0] if address in readmissions else 0,
                readmission_amount_rao=(
                    readmissions[address][1] if address in readmissions else 0
                ),
                first_payment_at=min((row[2] for row in seen), default=None),
                last_payment_at=max((row[3] for row in seen), default=None),
            )
        )
    return sorted(history, key=lambda row: (not row.is_current, row.payment_address))


@router.get("", response_model=AdminMinerFeeSummary)
async def get_miner_fee_summary(
    request: Request,
    _: AdminDep,
    session: SessionDep,
) -> AdminMinerFeeSummary:
    """Return gross revenue recorded by replay-protected payment proofs."""
    generated_at = datetime.now(UTC)
    priced_count = func.sum(
        case((EvaluationPayment.tao_usd_rate.is_not(None), 1), else_=0)
    )
    totals = (
        await session.execute(
            select(
                func.count(EvaluationPayment.block_hash),
                func.coalesce(func.sum(EvaluationPayment.amount_rao), 0),
                func.coalesce(priced_count, 0),
                func.coalesce(func.sum(_usd_value()), 0),
                func.count(distinct(EvaluationPayment.miner_coldkey)),
                func.min(EvaluationPayment.timestamp),
                func.max(EvaluationPayment.timestamp),
            ).where(FEE_PAID)
        )
    ).one()

    day = func.date(EvaluationPayment.timestamp).label("day")
    recent = (
        await session.execute(
            select(
                day,
                func.count(EvaluationPayment.block_hash),
                func.sum(EvaluationPayment.amount_rao),
                priced_count,
                func.coalesce(func.sum(_usd_value()), 0),
            )
            .where(
                EvaluationPayment.timestamp >= generated_at - timedelta(days=30),
                FEE_PAID,
            )
            .group_by(day)
            .order_by(day)
        )
    ).all()

    paid_submissions = int(totals[0])
    priced_submissions = int(totals[2])
    payment_address = await effective_submission_deposit_address(
        session, default_address=request.app.state.config.upload_payment_address
    )
    address_history = await _address_history(
        session,
        current=payment_address,
        default=request.app.state.config.upload_payment_address,
    )
    lane = await readmission_fee_totals(session)
    return AdminMinerFeeSummary(
        readmission=MinerFeeReadmissionLane(
            admitted=lane.admitted,
            admitted_amount_rao=lane.admitted_amount_rao,
            credit_funded=lane.credit_funded,
            credited=lane.credited,
            credited_amount_rao=lane.credited_amount_rao,
            upload_readmissions=lane.upload_readmissions,
            upload_readmission_amount_rao=lane.upload_readmission_amount_rao,
        ),
        generated_at=generated_at,
        payment_address=payment_address,
        paid_submissions=paid_submissions,
        gross_amount_rao=int(totals[1]),
        priced_submissions=priced_submissions,
        unpriced_submissions=paid_submissions - priced_submissions,
        gross_value_usd=Decimal(totals[3]),
        unique_paying_coldkeys=int(totals[4]),
        first_payment_at=totals[5],
        last_payment_at=totals[6],
        address_history=address_history,
        recent_days=[
            MinerFeeDay(
                date=row[0],
                paid_submissions=int(row[1]),
                gross_amount_rao=int(row[2]),
                priced_submissions=int(row[3]),
                gross_value_usd=Decimal(row[4]),
            )
            for row in recent
        ],
    )


_CSV_COLUMNS = (
    "timestamp_utc",
    "lane",
    "block_hash",
    "extrinsic_index",
    "destination_address",
    "miner_coldkey",
    "miner_hotkey",
    "agent_id",
    "credit_for_agent_id",
    "amount_rao",
    "amount_tao",
    "tao_usd_rate",
    "historical_value_usd",
    "accepted_under_legacy_fee_amnesty",
)


def _csv_cell(value: object) -> str:
    text = "" if value is None else str(value)
    # Quoting alone does not stop a spreadsheet from running a formula.
    return "'" + text if text.lstrip().startswith(("=", "+", "-", "@")) else text


@router.get("/export.csv", response_class=Response)
async def export_miner_fees(_: AdminDep, session: SessionDep) -> Response:
    """Every upload and readmission payment proof once, oldest first."""
    ledger = union_all(
        select(
            literal("upload").label("lane"),
            EvaluationPayment.timestamp,
            EvaluationPayment.block_hash,
            EvaluationPayment.extrinsic_index,
            EvaluationPayment.dest_address,
            EvaluationPayment.miner_coldkey,
            EvaluationPayment.miner_hotkey,
            EvaluationPayment.agent_id,
            EvaluationPayment.credit_for_agent_id,
            EvaluationPayment.amount_rao,
            EvaluationPayment.tao_usd_rate,
            EvaluationPayment.accepted_under_legacy_fee_amnesty.label("amnesty"),
        ).where(FEE_PAID),
        select(
            literal("readmission"),
            ReadmissionPayment.timestamp,
            ReadmissionPayment.block_hash,
            ReadmissionPayment.extrinsic_index,
            ReadmissionPayment.dest_address,
            ReadmissionPayment.miner_coldkey,
            ReadmissionPayment.miner_hotkey,
            ReadmissionPayment.agent_id,
            null().cast(Uuid),
            ReadmissionPayment.amount_rao,
            ReadmissionPayment.tao_usd_rate,
            literal(False),
        ).where(_READMISSION_ONLY),
    ).subquery()
    rows = await session.execute(
        select(ledger).order_by(
            ledger.c.timestamp, ledger.c.block_hash, ledger.c.extrinsic_index
        )
    )
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(_CSV_COLUMNS)
    for row in rows:
        amount_tao = Decimal(row.amount_rao) / _RAO_PER_TAO
        rate = row.tao_usd_rate
        cells = (
            row.timestamp.astimezone(UTC).isoformat(),
            row.lane,
            row.block_hash,
            row.extrinsic_index,
            row.dest_address,
            row.miner_coldkey,
            row.miner_hotkey,
            row.agent_id,
            row.credit_for_agent_id,
            row.amount_rao,
            format(amount_tao, ".9f"),
            rate,
            None if rate is None else format(amount_tao * rate, "f"),
            row.amnesty,
        )
        writer.writerow([_csv_cell(cell) for cell in cells])
    return Response(
        output.getvalue(),
        media_type="text/csv",
        headers={
            "Content-Disposition": 'attachment; filename="miner-submission-fees.csv"',
            "Cache-Control": "no-store",
            "Vary": "Authorization",
        },
    )
