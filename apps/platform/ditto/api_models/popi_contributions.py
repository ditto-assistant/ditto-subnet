"""Wire models for merged-contribution PoPI tasks and pull requests."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator

from ditto.api_models.popi import SLUG_PATTERN, TARGET_REPO_PATTERN, PopiImpactTier

PopiContributionStatus = Literal["blocked", "waiting", "ready"]

_Reason = Annotated[str, StringConstraints(strip_whitespace=True, min_length=8)]
_Terms = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)
]
_Number = Annotated[int, Field(ge=1, le=2_147_483_647)]


def contribution_task_confirmation(slug: str) -> str:
    """Exact phrase required to publish a task."""
    return f"PUBLISH CONTRIBUTION TASK {slug}"


class PopiContributionTaskRequest(BaseModel):
    """Publish one task. Its terms can never be edited afterwards."""

    model_config = ConfigDict(extra="forbid")

    repo: Annotated[str, Field(pattern=TARGET_REPO_PATTERN, max_length=200)]
    issue_number: _Number
    slug: Annotated[str, Field(pattern=SLUG_PATTERN)]
    title: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)
    ]
    scope: _Terms
    acceptance_evidence: _Terms
    max_tier: PopiImpactTier
    reason: _Reason
    confirmation: Annotated[str, Field(min_length=1, max_length=160)]

    @field_validator("repo")
    @classmethod
    def _canonical_repo(cls, value: str) -> str:
        return value.lower()


class PopiContributionTaskCloseRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: _Reason


class PopiContributionRegisterRequest(BaseModel):
    """Name a pull request for a task. Everything else is read from GitHub."""

    model_config = ConfigDict(extra="forbid")

    task_id: UUID
    pr_number: _Number


class PopiContributionTaskView(BaseModel):
    """The public terms of a published task."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    task_id: UUID
    repo: str
    issue_number: int
    issue_url: str
    slug: str
    title: str
    scope: str
    acceptance_evidence: str
    max_tier: PopiImpactTier
    task_digest: str
    published_at: datetime
    closed_at: datetime | None = None


class PopiContributionTaskPage(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    items: list[PopiContributionTaskView]
    count: int
    limit: int
    offset: int


class PopiContributionNote(BaseModel):
    """One reason a contribution is blocked, waiting or needs a closer look."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    code: str
    message: str


class PopiContributionCheckView(BaseModel):
    """One reading of GitHub, the identity link and the contributor agreement."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    check_id: UUID
    checked_at: datetime
    status: PopiContributionStatus
    blockers: list[PopiContributionNote]
    flags: list[PopiContributionNote]
    merged_at: datetime | None = None
    hold_ends_at: datetime | None = None
    merge_commit_sha: str | None = None
    merged_head_sha: str | None = None
    ditto_approved: bool
    reverted: bool
    hotkey: str | None = None
    coldkey: str | None = None
    evidence: dict
    evidence_sha256: str


class PopiContributionView(BaseModel):
    """Operator view of one pull request offered for one task."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    contribution_id: UUID
    task: PopiContributionTaskView
    repo: str
    pr_number: int
    pr_url: str
    github_user_id: int
    github_login: str
    pr_created_at: datetime
    registered_by: str
    registered_at: datetime
    latest_check: PopiContributionCheckView | None = None


class PopiContributionPage(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    items: list[PopiContributionView]
    count: int
    limit: int
    offset: int
