"""Operator wire models for the dueling slice archive and database disk."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

SliceArchiveMode = Literal["off", "dry_run", "copy", "archive"]
DiskLevel = Literal["ok", "warning", "critical", "unknown"]

SLICE_ARCHIVE_CONFIRMATION = "APPLY DUELING SLICE ARCHIVE SETTINGS"

_Reason = Annotated[str, StringConstraints(strip_whitespace=True, min_length=8)]
_Actor = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)
]


def restore_slice_confirmation(preparation_id: UUID) -> str:
    return f"RESTORE DUELING SLICE {preparation_id}"


class _Model(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)


class SliceArchiveSettings(_Model):
    mode: SliceArchiveMode = "off"
    """``off`` does nothing. ``dry_run`` compresses one batch per revision in
    memory and writes no object and no slice row. ``copy`` uploads and verifies
    but keeps the database bytes. ``archive`` also clears them, only after
    reading the stored copy back."""
    max_slices_per_tick: Annotated[int, Field(ge=1, le=200)] = 10


class SliceArchiveSettingsRevisionView(SliceArchiveSettings):
    revision: int
    parent_revision: int
    reason: str
    actor: str
    created_at: datetime


class SliceArchiveTick(_Model):
    last_tick_at: datetime
    settings_revision: int
    mode: SliceArchiveMode
    selected: int
    copied: int
    cleared: int
    skipped: int
    failed: int
    raw_bytes: int
    stored_bytes: int
    last_error: str | None


class SliceArchiveFailure(_Model):
    preparation_id: UUID
    season_id: UUID
    attempts: int
    error: str | None
    retry_at: datetime | None


class SliceArchiveVerification(_Model):
    preparation_id: UUID
    slice_sha256: str
    location: Literal["archive", "none"]
    verified: bool
    raw_bytes: int | None
    detail: str | None
    """Why it did not verify. Never the bytes."""


class DatabaseDiskStatus(_Model):
    level: DiskLevel
    detail: str
    observed_at: datetime | None
    total_bytes: int | None
    available_bytes: int | None
    used_percent: float | None
    wal_bytes: int | None
    log_bytes: int | None
    """PostgreSQL text logs. They share the disk with the data."""
    growth_bytes_per_day: int | None
    days_until_full: float | None


class SliceArchiveStatusResponse(_Model):
    observed_at: datetime
    settings: SliceArchiveSettings
    settings_revision: int
    history: list[SliceArchiveSettingsRevisionView]
    hold_days_after_reveal: int
    rows_in_database: int
    bytes_in_database: int
    """Compressed bytes the slices take in Postgres."""
    eligible_rows: int
    eligible_bytes: int
    """What ``archive`` would clear now."""
    copied_rows: int
    """Verified copies whose database bytes are still kept."""
    archived_rows: int
    archived_raw_bytes: int
    archived_stored_bytes: int
    failed_rows: int
    failures: list[SliceArchiveFailure]
    slice_growth_bytes_per_day: int
    table_bytes: int
    reusable_bytes: int
    """Estimated free space inside the table's TOAST file. New slices reuse
    it; clearing a column adds here and does not shrink the file."""
    database_bytes: int
    last_tick: SliceArchiveTick | None
    disk: DatabaseDiskStatus
    verification: SliceArchiveVerification | None = None


class SliceArchiveSettingsRequest(BaseModel):
    model_config = ConfigDict(extra="ignore", strict=True)

    expected_revision: Annotated[int, Field(ge=0)]
    settings: SliceArchiveSettings
    reason: _Reason
    actor: _Actor = "admin_api"
    confirmation: str


class SliceRestoreRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    reason: _Reason
    actor: _Actor = "admin_api"
    confirmation: str


class SliceRestoreResponse(_Model):
    preparation_id: UUID
    slice_sha256: str
    raw_bytes: int
    restored_at: datetime
    keep_until: datetime
    """The archiver leaves the restored bytes in Postgres until then."""
