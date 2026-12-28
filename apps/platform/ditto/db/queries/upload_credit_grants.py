"""Operator-granted upload credits: preview, grant, list.

A grant gives the owner of one earlier upload one free upload. It writes two rows
in one transaction: the append-only :class:`UploadCreditGrant` record and the
``evaluation_payments`` credit the miner spends through the normal upload path.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Literal
from uuid import UUID

from asyncpg.exceptions import UniqueViolationError
from sqlalchemy import and_, func, select
from sqlalchemy.exc import IntegrityError as SAIntegrityError
from sqlalchemy.orm import aliased

from ditto.db.models import Agent, EvaluationPayment, Score, UploadCreditGrant
from ditto.db.queries.bans import is_hotkey_banned
from ditto.db.queries.payments import CREDIT_ORIGIN_OPERATOR_GRANT, credit_expires_at

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

GRANT_EXTRINSIC_INDEX = 0
_ONE_GRANT_CONSTRAINTS = frozenset(
    {"upload_credit_grants_pkey", "upload_credit_grants_proof_key"}
)
"""Both keys come from the original upload, so either one means a second grant."""
GRANT_BLOCK_NUMBER = 1
"""A credit has no block. The upload form needs a number, and Platform finds the
credit by reference and index without reading it."""
GRANT_DEST_ADDRESS = "operator-credit"
"""Stored where a payment has its receiving address. No TAO went anywhere."""

GrantRefusal = Literal[
    "unknown_upload", "no_recorded_payment", "already_granted", "hotkey_banned"
]
GrantState = Literal["unspent", "spent", "expired"]


class UploadCreditRefusedError(Exception):
    def __init__(self, refusal: GrantRefusal) -> None:
        super().__init__(refusal)
        self.refusal: GrantRefusal = refusal


@dataclass(frozen=True)
class UploadCreditTarget:
    """The original upload and whether a credit may be granted for it."""

    agent: Agent
    payment: EvaluationPayment | None
    grant: UploadCreditGrant | None
    score_count: int
    refusal: GrantRefusal | None


@dataclass(frozen=True)
class UploadCreditGrantRow:
    grant: UploadCreditGrant
    agent_name: str
    state: GrantState
    expires_at: datetime
    spent_agent_id: UUID | None
    agent_version: int | None
    spent_agent_name: str | None
    spent_agent_version: int | None


def grant_reference(agent_id: UUID) -> str:
    """The credit's reference. The same upload always gives the same one."""
    digest = hashlib.sha256(f"ditto-upload-credit:{agent_id}".encode()).hexdigest()
    return f"0x{digest}"


async def upload_credit_target(
    session: AsyncSession, *, agent_id: UUID
) -> UploadCreditTarget | None:
    agent = await session.get(Agent, agent_id)
    if agent is None:
        return None
    payment = await session.scalar(
        select(EvaluationPayment).where(EvaluationPayment.agent_id == agent_id)
    )
    grant = await session.get(UploadCreditGrant, agent_id)
    refusal: GrantRefusal | None = None
    if grant is not None:
        refusal = "already_granted"
    elif payment is None:
        refusal = "no_recorded_payment"
    elif await is_hotkey_banned(session, hotkey=agent.miner_hotkey):
        refusal = "hotkey_banned"
    return UploadCreditTarget(
        agent=agent,
        payment=payment,
        grant=grant,
        score_count=int(
            await session.scalar(
                select(func.count(Score.agent_id)).where(Score.agent_id == agent_id)
            )
            or 0
        ),
        refusal=refusal,
    )


async def grant_upload_credit(
    session: AsyncSession,
    *,
    agent_id: UUID,
    reason: str,
    granted_by: str,
    operator_proof: str,
    now: datetime,
) -> UploadCreditGrant:
    """Store one grant and its credit, in the caller's transaction.

    The credit goes to the payment-time owner of the original upload. Any
    registered hotkey that owner has on chain can spend it.

    Raises:
        UploadCreditRefusedError: the upload cannot get a credit. A concurrent
            second grant loses on the primary key and gets ``already_granted``.
    """
    target = await upload_credit_target(session, agent_id=agent_id)
    if target is None:
        raise UploadCreditRefusedError("unknown_upload")
    if target.refusal is not None:
        raise UploadCreditRefusedError(target.refusal)
    assert target.payment is not None
    grant = UploadCreditGrant(
        original_agent_id=agent_id,
        block_hash=grant_reference(agent_id),
        extrinsic_index=GRANT_EXTRINSIC_INDEX,
        miner_hotkey=target.payment.miner_hotkey,
        miner_coldkey=target.payment.miner_coldkey,
        original_amount_rao=target.payment.amount_rao,
        reason=reason,
        granted_by=granted_by,
        operator_proof=operator_proof,
        granted_at=now,
    )
    session.add(grant)
    try:
        await session.flush()
    except SAIntegrityError as error:
        cause = error.orig.__cause__ if error.orig is not None else None
        # The flush can also write other pending rows; only these keys
        # mean a second grant.
        if (
            isinstance(cause, UniqueViolationError)
            and getattr(cause, "constraint_name", None) in _ONE_GRANT_CONSTRAINTS
        ):
            raise UploadCreditRefusedError("already_granted") from error
        raise
    session.add(
        EvaluationPayment(
            block_hash=grant.block_hash,
            extrinsic_index=grant.extrinsic_index,
            credit_for_agent_id=agent_id,
            credit_origin=CREDIT_ORIGIN_OPERATOR_GRANT,
            miner_hotkey=grant.miner_hotkey,
            miner_coldkey=grant.miner_coldkey,
            amount_rao=0,
            dest_address=GRANT_DEST_ADDRESS,
            timestamp=now,
        )
    )
    await session.flush()
    return grant


async def list_upload_credit_grants(
    session: AsyncSession,
    *,
    now: datetime,
    limit: int | None,
    offset: int = 0,
    agent_id: UUID | None = None,
    miner_coldkey: str | None = None,
) -> list[UploadCreditGrantRow]:
    """Grants, newest first, with what became of each credit."""
    spent_by = aliased(Agent)
    statement = (
        select(
            UploadCreditGrant,
            Agent.name,
            Agent.version,
            EvaluationPayment,
            spent_by.name,
            spent_by.version,
        )
        .join(Agent, Agent.agent_id == UploadCreditGrant.original_agent_id)
        .join(
            EvaluationPayment,
            and_(
                EvaluationPayment.block_hash == UploadCreditGrant.block_hash,
                EvaluationPayment.extrinsic_index == UploadCreditGrant.extrinsic_index,
            ),
        )
        .outerjoin(spent_by, spent_by.agent_id == EvaluationPayment.agent_id)
        .order_by(
            UploadCreditGrant.granted_at.desc(), UploadCreditGrant.original_agent_id
        )
        .limit(limit)
        .offset(offset)
    )
    if agent_id is not None:
        statement = statement.where(UploadCreditGrant.original_agent_id == agent_id)
    if miner_coldkey is not None:
        statement = statement.where(UploadCreditGrant.miner_coldkey == miner_coldkey)
    rows = []
    for (
        grant,
        name,
        version,
        credit,
        spent_name,
        spent_version,
    ) in (await session.execute(statement)).tuples():
        expires_at = credit_expires_at(credit)
        state: GrantState = "unspent"
        if credit.agent_id is not None:
            state = "spent"
        elif expires_at <= now:
            state = "expired"
        rows.append(
            UploadCreditGrantRow(
                grant=grant,
                agent_name=name,
                state=state,
                expires_at=expires_at,
                spent_agent_id=credit.agent_id,
                agent_version=version,
                spent_agent_name=spent_name,
                spent_agent_version=spent_version,
            )
        )
    return rows


async def list_owner_upload_credits(
    session: AsyncSession, *, miner_coldkey: str, now: datetime
) -> list[UploadCreditGrantRow]:
    """All credits of one owner: unspent first, soonest expiry at the top."""
    rows = await list_upload_credit_grants(
        session, now=now, limit=None, miner_coldkey=miner_coldkey
    )
    return sorted(rows, key=lambda row: (row.state != "unspent", row.expires_at))
