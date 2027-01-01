"""Append-only gamma-route settings and decision reads and writes."""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import select

from ditto.db.models import GammaRouteDecision, GammaRouteSettingsRevision

if TYPE_CHECKING:
    from collections.abc import Sequence

    from sqlalchemy.ext.asyncio import AsyncSession


async def latest_gamma_route_settings_revision(
    session: AsyncSession,
) -> GammaRouteSettingsRevision | None:
    return await session.scalar(
        select(GammaRouteSettingsRevision)
        .order_by(GammaRouteSettingsRevision.revision.desc())
        .limit(1)
    )


async def list_gamma_route_settings_revisions(
    session: AsyncSession, *, limit: int = 200
) -> Sequence[GammaRouteSettingsRevision]:
    return list(
        await session.scalars(
            select(GammaRouteSettingsRevision)
            .order_by(GammaRouteSettingsRevision.revision.desc())
            .limit(limit)
        )
    )


async def insert_gamma_route_settings_revision(
    session: AsyncSession,
    *,
    parent_revision: int,
    settings: dict,
    checksum: str,
    reason: str,
    actor: str,
) -> GammaRouteSettingsRevision:
    row = GammaRouteSettingsRevision(
        parent_revision=parent_revision,
        settings=settings,
        checksum=checksum,
        reason=reason,
        actor=actor,
    )
    session.add(row)
    await session.flush()
    return row


async def insert_gamma_route_decision(
    session: AsyncSession, **values: Any
) -> GammaRouteDecision:
    row = GammaRouteDecision(**values)
    session.add(row)
    await session.flush()
    return row


async def list_gamma_route_decisions(
    session: AsyncSession, *, limit: int = 20
) -> Sequence[GammaRouteDecision]:
    return list(
        await session.scalars(
            select(GammaRouteDecision)
            .order_by(GammaRouteDecision.id.desc())
            .limit(limit)
        )
    )


async def gamma_route_usage_since(
    session: AsyncSession,
    since: datetime,
    *,
    target_netuid: int | None = None,
) -> list[tuple[datetime, float]]:
    """``(created_at, used_usd)`` since ``since``, oldest first.

    When ``target_netuid`` is set, only rows whose ``evidence.target_netuid``
    matches are returned (legacy rows without ``target_netuid`` in evidence
    default to SN117 so historical EveryFrame usage stays continuous).
    """
    rows = await session.execute(
        select(
            GammaRouteDecision.created_at,
            GammaRouteDecision.everyframe_used_usd,
            GammaRouteDecision.evidence,
        )
        .where(
            GammaRouteDecision.created_at >= since,
            GammaRouteDecision.everyframe_used_usd.is_not(None),
        )
        .order_by(GammaRouteDecision.created_at)
    )
    out: list[tuple[datetime, float]] = []
    for at, used, evidence in rows.all():
        if target_netuid is not None:
            row_target = (
                evidence.get("target_netuid", 117)
                if isinstance(evidence, dict)
                else 117
            )
            if row_target != target_netuid:
                continue
        out.append((at, float(used)))
    return out
