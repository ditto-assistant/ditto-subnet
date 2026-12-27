"""Wire models for merged-contribution PoPI tasks and pull requests."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)

from ditto.api_models.popi import (
    SLUG_PATTERN,
    TARGET_REPO_PATTERN,
    PopiCouncilVote,
    PopiImpactTier,
)

PopiContributionStatus = Literal["blocked", "waiting", "ready"]
PopiContributionDecisionKind = Literal["propose_tier", "approve", "reject"]

PREVIEW_LABEL = "Preview, not paid"
PREVIEW_NOTICE = (
    "This bucket pays nothing. The numbers show what each contribution would have "
    "received if the bucket had the pretend share below. They are not a promise and "
    "nobody is owed them."
)
REGISTRATION_NOTICE = (
    "PoPI pays only hotkeys registered on SN118. While a hotkey is not registered, "
    "its share goes to the other registered PoPI miners, in every bucket. It is not "
    "held back and is not paid later."
)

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


def contribution_mint_confirmation(slug: str) -> str:
    """Exact phrase required to mint a contribution receipt."""
    return f"MINT CONTRIBUTION RECEIPT {slug}"


class PopiContributionDecisionRequest(BaseModel):
    """Propose a tier, approve it, or reject the contribution.

    ``check_id`` names the check the operator read, so a decision can never apply
    to evidence that changed in the meantime.
    """

    model_config = ConfigDict(extra="forbid")

    kind: PopiContributionDecisionKind
    check_id: UUID
    tier: PopiImpactTier | None = None
    reason: _Reason
    # Proposals only. The tier must then be the one these votes agree on.
    council_votes: Annotated[
        list[PopiCouncilVote] | None, Field(min_length=2, max_length=9)
    ] = None

    @model_validator(mode="after")
    def _consistent(self) -> PopiContributionDecisionRequest:
        if (self.kind == "reject") != (self.tier is None):
            raise ValueError("a tier goes with a proposal or approval only")
        if self.council_votes is not None:
            if self.kind != "propose_tier":
                raise ValueError("council votes go with a tier proposal")
            families = {vote.model_family.lower() for vote in self.council_votes}
            if len(families) != len(self.council_votes):
                raise ValueError("each council vote needs its own model family")
        return self


class PopiContributionMintRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tier: PopiImpactTier
    confirmation: Annotated[str, Field(min_length=1, max_length=160)]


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


class PopiContributionDecisionView(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    decision_id: UUID
    check_id: UUID
    kind: PopiContributionDecisionKind
    source: Literal["operator", "council"]
    tier: PopiImpactTier | None = None
    actor: str
    reason: str
    council_votes: list[PopiCouncilVote] | None = None
    created_at: datetime


class PopiContributionApprovalView(BaseModel):
    """Where the contribution stands against the approver rule."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    rejected: bool = False
    proposed_tier: PopiImpactTier | None = None
    ditto_review_counts: bool = False
    human_approvals: int = 0
    human_approvals_required: int
    rule: str
    approved: bool = False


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
    approval: PopiContributionApprovalView
    decisions: list[PopiContributionDecisionView] = Field(default_factory=list)
    receipt_id: UUID | None = None
    receipt_revoked: bool = False
    # A receipt that a later check no longer supports.
    receipt_needs_review: bool = False
    # Reverts and lost links or agreements that a person has to judge.
    attention: list[PopiContributionNote] = Field(default_factory=list)


class PopiContributionPage(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    items: list[PopiContributionView]
    count: int
    limit: int
    offset: int


class PopiContributionHealth(BaseModel):
    """Public counts for an alert. They never say which contribution or whose."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    as_of: datetime
    # Contributions that can still get a receipt or have an active one.
    watched: int
    needs_attention: int
    # Not read for 36 hours, though each is due every 24.
    overdue_checks: int
    # Changes when the set of problems does. ``None`` when there are none.
    digest: str | None = None


class PopiContributionPreviewEntry(BaseModel):
    """What one merged pull request would have received. Nothing is owed."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    pr_url: str
    pr_number: int
    github_login: str
    task_slug: str
    task_title: str
    tier: PopiImpactTier
    tier_basis: Literal["proposed", "approved", "receipt"]
    status: PopiContributionStatus
    blockers: list[PopiContributionNote]
    checked_at: datetime
    merged_at: datetime
    hold_ends_at: datetime | None = None
    hotkey: str | None = None
    # ``None`` when there is no linked hotkey or registration could not be read.
    hotkey_registered: bool | None = None
    active_credit: float
    # After the per-person cap.
    counted_credit: float
    would_have_received_share: Annotated[
        float,
        Field(ge=0.0, le=1.0, description="Pretend fraction of the PoPI pool."),
    ]


class PopiContributionPreview(BaseModel):
    """Public preview of the merged-contribution bucket."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    as_of: datetime
    label: str = PREVIEW_LABEL
    notice: str = PREVIEW_NOTICE
    registration_notice: str = REGISTRATION_NOTICE
    # The live share, 0 unless the owner funds the bucket.
    paid_share_bps: int
    preview_share_bps: int
    policy_owner_confirmed: bool
    agreement_published: bool
    target_repos: list[str]
    hold_days: int
    max_active_credits_per_person: float
    target_active_credits: float
    tier_credits: dict[PopiImpactTier, float]
    open_tasks: int
    # Merged pull requests that no tier has been proposed for yet.
    awaiting_tier: int
    entries: list[PopiContributionPreviewEntry]
