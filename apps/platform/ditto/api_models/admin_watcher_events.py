"""Wire models for the append-only subnet-watcher event log.

A watcher is an automated agent (a Ditto workflow or Ditto Code job) that
reads SN118 through the Backroom MCP and acts outside the subnet: it replies to
miners, files GitHub issues, dispatches coding jobs and requests PR reviews.
These events are its self-reported record of what it saw, decided and did, so
an operator can audit it. Recording one changes no subnet state.
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

WatcherEventKind = Literal[
    "observation",
    "decision",
    "miner_reply",
    "issue_filed",
    "job_dispatched",
    "review_requested",
    "skipped",
    "error",
]

# Serialized JSON bound for ``details``: room for structured evidence pointers
# (ids, counts, URLs), not for transcripts, source or logs.
WATCHER_EVENT_DETAILS_MAX_BYTES = 16 * 1024
WATCHER_EVENT_SUMMARY_MAX_CHARS = 4000
WATCHER_EVENT_MAX_PER_ACTOR_PER_DAY = 2000

_Text200 = Annotated[str, Field(min_length=1, max_length=200)]


class AdminWatcherEventRecordRequest(BaseModel):
    """One event a watcher reports. ``event_id`` is the idempotency key."""

    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    event_id: UUID
    run_id: _Text200
    kind: WatcherEventKind
    summary: Annotated[
        str, Field(min_length=1, max_length=WATCHER_EVENT_SUMMARY_MAX_CHARS)
    ]
    agent_id: UUID | None = None
    hotkey: Annotated[str, Field(min_length=1, max_length=128)] | None = None
    github_repo: (
        Annotated[
            str,
            Field(
                min_length=3,
                max_length=200,
                pattern=r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$",
            ),
        ]
        | None
    ) = None
    pr_number: Annotated[int, Field(gt=0, le=2_147_483_647)] | None = None
    issue_number: Annotated[int, Field(gt=0, le=2_147_483_647)] | None = None
    job_id: _Text200 | None = None
    external_url: (
        Annotated[str, Field(min_length=9, max_length=2048, pattern=r"^https://\S+$")]
        | None
    ) = None
    dedupe_key: _Text200 | None = None
    details: dict[str, Any] = Field(default_factory=dict)
    occurred_at: datetime | None = None
    client_name: _Text200 | None = None

    @field_validator("details")
    @classmethod
    def _bounded_details(cls, value: dict[str, Any]) -> dict[str, Any]:
        encoded = json.dumps(
            value, sort_keys=True, separators=(",", ":"), allow_nan=False
        )
        if len(encoded.encode("utf-8")) > WATCHER_EVENT_DETAILS_MAX_BYTES:
            limit = WATCHER_EVENT_DETAILS_MAX_BYTES
            raise ValueError(f"details must serialize to at most {limit} bytes")
        return value


class AdminWatcherEvent(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    seq: int
    event_id: UUID
    run_id: str
    kind: WatcherEventKind
    summary: str | None
    agent_id: UUID | None
    hotkey: str | None
    github_repo: str | None
    pr_number: int | None
    issue_number: int | None
    job_id: str | None
    external_url: str | None
    dedupe_key: str | None
    details: dict[str, Any] | None
    actor: str
    client_name: str | None
    occurred_at: datetime | None
    recorded_at: datetime
    redacted_at: datetime | None = None


class AdminWatcherEventRecordResponse(BaseModel):
    """``created`` is false when ``event_id`` was already recorded identically."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    created: bool
    event: AdminWatcherEvent


class AdminWatcherEventPage(BaseModel):
    """Newest-first page. ``counts_by_kind`` covers every filter except ``kind``."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    total: int
    limit: int
    offset: int
    has_more: bool
    counts_by_kind: dict[str, int]
    events: list[AdminWatcherEvent]
    self_reported: Literal[True] = True
