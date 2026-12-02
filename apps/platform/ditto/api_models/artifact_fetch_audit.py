"""Operator view of who was handed an artifact's source or screened image."""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class ArtifactFetchAuditRow(BaseModel):
    model_config = ConfigDict(extra="ignore")

    fetched_at: datetime
    agent_id: UUID
    artifact_sha256: str | None
    endpoint: str
    requester_kind: str
    requester_id: str | None
    requester_instance_id: str | None
    lease_id: UUID | None
    bench_version: int | None
    # Rows written before the route recorded it served source on every
    # source-bearing route, so a missing flag reads as ``True`` there.
    served_source: bool
    served_screened_image: bool | None
    # Truncated hash for correlating rows; the peer address is never returned.
    source_ip_hash: str | None
    forwarded_claim_present: bool


class ArtifactFetchRequesterSummary(BaseModel):
    model_config = ConfigDict(extra="ignore")

    requester_kind: str
    requester_id: str | None
    fetch_count: int = Field(ge=0)
    source_fetch_count: int = Field(ge=0)
    first_fetched_at: datetime
    last_fetched_at: datetime


class ArtifactFetchAudit(BaseModel):
    model_config = ConfigDict(extra="ignore")

    agent_ids: list[UUID]
    artifact_sha256: str | None
    before: datetime
    total: int = Field(ge=0)
    truncated: bool
    requesters: list[ArtifactFetchRequesterSummary]
    rows: list[ArtifactFetchAuditRow]
    absence_proves_no_fetch: Literal[False] = False
    limitations: str = (
        "The fetch audit is fail-open: a dropped audit write leaves no row "
        "(counted by ditto_artifact_fetch_audit_drops_total and logged under "
        "'artifact fetch audit write failed'), so absence never proves an "
        "artifact was not served. A row records a served presigned URL or "
        "inline source payload, not a completed download. Screener node jobs "
        "share fleet identities; requester_id names the node or provider."
    )


class ValidatorArtifactFetchEndpointCount(BaseModel):
    """Validator fetch counts grouped by route and served-artifact flags."""

    model_config = ConfigDict(extra="ignore")

    endpoint: str
    served_source: bool
    served_screened_image: bool | None
    fetch_count: int = Field(ge=0)


class ValidatorArtifactFetchValidatorCount(BaseModel):
    """Per-validator fetch counts identified only by truncated prefix and hash."""

    model_config = ConfigDict(extra="ignore")

    validator_hotkey_prefix: str
    validator_hotkey_hash: str
    total_fetches: int = Field(ge=0)
    served_source_true_count: int = Field(ge=0)
    served_source_false_count: int = Field(ge=0)
    served_screened_image_true_count: int = Field(ge=0)
    served_screened_image_false_count: int = Field(ge=0)
    served_screened_image_unknown_count: int = Field(ge=0)
    first_fetched_at: datetime
    last_fetched_at: datetime


class ValidatorArtifactFetchSummary(BaseModel):
    """Fleet-wide validator artifact fetch counts for a bounded time window."""

    model_config = ConfigDict(extra="ignore")

    requester_kind: Literal["validator"] = "validator"
    window_days: int = Field(ge=1, le=90)
    window_start: datetime
    window_end: datetime
    total_fetches: int = Field(ge=0)
    served_source_true_count: int = Field(ge=0)
    served_source_false_count: int = Field(ge=0)
    served_screened_image_true_count: int = Field(ge=0)
    served_screened_image_false_count: int = Field(ge=0)
    served_screened_image_unknown_count: int = Field(ge=0)
    distinct_validator_count: int = Field(ge=0)
    validators_truncated: bool = False
    by_endpoint: list[ValidatorArtifactFetchEndpointCount]
    by_validator: list[ValidatorArtifactFetchValidatorCount]
    absence_proves_no_fetch: Literal[False] = False
    limitations: str = (
        "The fetch audit is fail-open: a dropped audit write leaves no row, so "
        "absence never proves an artifact was not served. A row records a "
        "served presigned URL, not a completed download. Validator hotkeys are "
        "truncated to a short prefix and keyed hash rather than returned in full."
    )
