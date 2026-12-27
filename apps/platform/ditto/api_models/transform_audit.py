"""Operator read of the reproduce-under-transform audit (issue #453).

Platform finalization appends an observational ``transform_audit`` entry on the
score audit chain whenever a finalized quorum carried audit pair counts. For
``bench_version >= 7``, the Go scorer unconditionally enforces the transform
audit penalty in ``compositeGateV7`` (up to 40% composite reduction); Platform
itself opens no automatic ATH hold. This module defines the read-only wire
shapes that expose that posture and bounded audit-chain telemetry to Backroom.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class TransformAuditPostureView(BaseModel):
    """Effective transform-audit posture across Platform and the Go scorer."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    audit_bps: Annotated[
        int,
        Field(
            ge=0,
            le=10000,
            description=(
                "Per-case transform-audit selection rate in basis points, "
                "matching datagen persona.AuditBps and validator AUDIT_BPS."
            ),
        ),
    ]
    audit_alpha: Annotated[
        float,
        Field(
            gt=0,
            le=1,
            description=(
                "One-sided exact binomial significance threshold used by "
                "Platform's observational brittleness verdict."
            ),
        ),
    ]
    min_discordant: Annotated[
        int,
        Field(
            ge=1,
            description=(
                "Minimum discordant audit pairs (base_only + transform_only) "
                "required before Platform computes a p-value."
            ),
        ),
    ]
    platform_hold_enforced: Annotated[
        bool,
        Field(
            description=(
                "Whether Platform finalization opens an automatic ATH hold on "
                "a failed transform audit. Always false (observational only)."
            ),
        ),
    ]
    scorer_enforced_min_bench_version: Annotated[
        int,
        Field(
            ge=1,
            description=(
                "Minimum bench_version where the Go scorer unconditionally "
                "enforces the transform-audit penalty inside compositeGateV7."
            ),
        ),
    ]
    scorer_max_penalty: Annotated[
        float,
        Field(
            ge=0,
            le=1,
            description=(
                "Maximum multiplicative composite penalty applied by the Go "
                "scorer for v7+ runs (0.40 = up to 40% reduction)."
            ),
        ),
    ]


class TransformAuditEntryView(BaseModel):
    """One transform-audit event from the append-only score audit log."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    seq: Annotated[int, Field(ge=1, description="score_audit_log append order.")]
    agent_id: UUID
    bench_version: int | None = None
    created_at: Annotated[
        datetime,
        Field(description="When Platform appended the entry to score_audit_log (UTC)."),
    ]
    both_correct: Annotated[int, Field(ge=0)] = 0
    base_only: Annotated[int, Field(ge=0)] = 0
    transform_only: Annotated[int, Field(ge=0)] = 0
    both_wrong: Annotated[int, Field(ge=0)] = 0
    discordant: Annotated[
        int,
        Field(
            ge=0,
            description="Discordant audit pairs (base_only + transform_only).",
        ),
    ]
    pvalue: Annotated[
        float | None,
        Field(
            default=None,
            description=(
                "One-sided exact binomial p-value for base_only vs discordant; "
                "null when discordant < min_discordant."
            ),
        ),
    ]
    failed: Annotated[
        bool,
        Field(
            description="True when discordant >= min_discordant and pvalue <= alpha."
        ),
    ]
    enforced: Annotated[
        bool,
        Field(
            description=(
                "Whether Platform finalization acted on this verdict to hold "
                "the agent (false for observational entries)."
            ),
        ),
    ]


class AdminTransformAuditResponse(BaseModel):
    """Read-only summary counts, posture metadata, and bounded audit events."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    generated_at: datetime
    posture: TransformAuditPostureView
    total_events: Annotated[
        int,
        Field(
            ge=0,
            description="Total transform_audit entries matching bench_version.",
        ),
    ]
    failed_count: Annotated[
        int,
        Field(
            ge=0,
            description=(
                "Transform-audit entries with failed=true matching bench_version."
            ),
        ),
    ]
    enforced_count: Annotated[
        int,
        Field(
            ge=0,
            description=(
                "Transform-audit entries with enforced=true matching bench_version."
            ),
        ),
    ]
    latest_created_at: datetime | None = None
    bench_version: int | None = None
    failed_only: bool = False
    limit: Annotated[int, Field(ge=1)]
    events: list[TransformAuditEntryView]
    truncated: Annotated[
        bool,
        Field(description="More matching events exist beyond limit."),
    ]
