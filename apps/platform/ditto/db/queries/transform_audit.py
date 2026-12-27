"""Read-only queries over transform-audit entries in ``score_audit_log`` (#453).

Outlier escalation shares ``EVENT_AUDIT`` (``"transform_audit"``) with a
non-null ``payload["audit_kind"]`` (``"anomalous_score"`` /
``"anomalous_score_axis"``). Transform-audit entries written at finalization
carry no ``audit_kind`` key, so filtering ``audit_kind IS NULL`` isolates the
reproduce-under-transform audit trail cleanly without ever colliding with
outlier-escalation entries.

Historical transform-audit entries omitted ``bench_version`` from their JSON
payload even though the sibling ``agent_finalized`` entry appended in the same
transaction at the same ``recorded_at`` timestamp recorded it. We resolve
``bench_version`` via ``COALESCE(payload->>'bench_version', finalized_bv)`` so
both historical and new entries filter and display accurately.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from ditto.db.models import ScoreAuditEntry
from ditto.db.queries.audit import EVENT_AUDIT, EVENT_FINALIZED


@dataclass(frozen=True)
class TransformAuditEntry:
    """One transform-audit record decoded from ``score_audit_log``."""

    seq: int
    agent_id: UUID
    bench_version: int | None
    created_at: datetime
    both_correct: int
    base_only: int
    transform_only: int
    both_wrong: int
    discordant: int
    pvalue: float | None
    failed: bool
    enforced: bool


@dataclass(frozen=True)
class TransformAuditSummary:
    """Bounded transform-audit telemetry and exact scope counts."""

    total_events: int
    failed_count: int
    enforced_count: int
    latest_created_at: datetime | None
    events: list[TransformAuditEntry]
    truncated: bool


def _nonneg_int(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return 0
    return value


def _positive_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value >= 1 else None
    if isinstance(value, str):
        text = value.strip()
        if text.isdigit():
            parsed = int(text)
            return parsed if parsed >= 1 else None
    return None


def _finite_float(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    as_float = float(value)
    return as_float if math.isfinite(as_float) else None


def _decode_entry(
    *,
    seq: int,
    agent_id: UUID,
    recorded_at: datetime,
    payload: Any,
    bench_version_text: Any,
) -> TransformAuditEntry:
    body = payload if isinstance(payload, dict) else {}
    pairs = body.get("audit_pairs")
    pair_map = pairs if isinstance(pairs, dict) else {}
    both_correct = _nonneg_int(pair_map.get("both_correct"))
    base_only = _nonneg_int(pair_map.get("base_only"))
    transform_only = _nonneg_int(pair_map.get("transform_only"))
    both_wrong = _nonneg_int(pair_map.get("both_wrong"))
    return TransformAuditEntry(
        seq=seq,
        agent_id=agent_id,
        bench_version=_positive_int(bench_version_text),
        created_at=recorded_at,
        both_correct=both_correct,
        base_only=base_only,
        transform_only=transform_only,
        both_wrong=both_wrong,
        discordant=base_only + transform_only,
        pvalue=_finite_float(body.get("transform_audit_pvalue")),
        failed=body.get("failed") is True,
        enforced=body.get("enforced") is True,
    )


async def load_transform_audit_summary(
    session: AsyncSession,
    *,
    limit: int,
    failed_only: bool = False,
    bench_version: int | None = None,
) -> TransformAuditSummary:
    """Query transform-audit counts and bounded newest-first events."""
    finalized = aliased(ScoreAuditEntry)
    finalized_bv = (
        select(finalized.payload["bench_version"].as_string())
        .where(
            finalized.event == EVENT_FINALIZED,
            finalized.agent_id == ScoreAuditEntry.agent_id,
            finalized.recorded_at == ScoreAuditEntry.recorded_at,
        )
        .order_by(finalized.seq.asc())
        .limit(1)
        .scalar_subquery()
    )
    effective_bv_text = func.coalesce(
        ScoreAuditEntry.payload["bench_version"].as_string(),
        finalized_bv,
    )

    # Exclude outlier-escalation entries that share EVENT_AUDIT via audit_kind.
    base_filters: list[Any] = [
        ScoreAuditEntry.event == EVENT_AUDIT,
        ScoreAuditEntry.payload["audit_kind"].as_string().is_(None),
    ]
    if bench_version is not None:
        base_filters.append(effective_bv_text == str(bench_version))

    # Text comparison, not a boolean cast: safe against null or unexpected JSON.
    is_failed = ScoreAuditEntry.payload["failed"].as_string() == "true"
    is_enforced = ScoreAuditEntry.payload["enforced"].as_string() == "true"

    counts = (
        await session.execute(
            select(
                func.count(),
                func.count().filter(is_failed),
                func.count().filter(is_enforced),
                func.max(ScoreAuditEntry.recorded_at),
            ).where(*base_filters)
        )
    ).one()

    event_filters = [*base_filters, is_failed] if failed_only else base_filters
    rows = list(
        (
            await session.execute(
                select(
                    ScoreAuditEntry.seq,
                    ScoreAuditEntry.agent_id,
                    ScoreAuditEntry.recorded_at,
                    ScoreAuditEntry.payload,
                    effective_bv_text.label("effective_bench_version"),
                )
                .where(*event_filters)
                .order_by(ScoreAuditEntry.seq.desc())
                .limit(limit + 1)
            )
        ).all()
    )

    return TransformAuditSummary(
        total_events=int(counts[0]),
        failed_count=int(counts[1]),
        enforced_count=int(counts[2]),
        latest_created_at=counts[3],
        events=[
            _decode_entry(
                seq=row.seq,
                agent_id=row.agent_id,
                recorded_at=row.recorded_at,
                payload=row.payload,
                bench_version_text=row.effective_bench_version,
            )
            for row in rows[:limit]
        ],
        truncated=len(rows) > limit,
    )
