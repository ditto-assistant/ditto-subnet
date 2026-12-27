"""Versioned build-bounty wire contracts and the public spec digest.

A bounty is a GitHub issue whose terms Platform fixes in signed, append-only
revisions. Contributors sign over a revision's ``spec_digest``, so the digest
is computed here, once, from an explicit versioned field list: adding a field
to ``BountyTerms`` later must not change the digest of a published revision.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import AfterValidator, AwareDatetime, Field, model_validator

from ditto_screening_protocol.contributor_identity import (
    Address,
    ContributorProof,
    Digest,
    GithubLogin,
    KeyKind,
    Netuid,
    WireModel,
    _issued_stamp,
)

# owner/name in its one canonical spelling: GitHub matches repository names
# case-insensitively, so only lowercase is accepted and one issue can never be
# signed or published under two spellings. ':' and '#' never appear, so signed
# and displayed references stay unambiguous.
_REPO = r"[a-z0-9][a-z0-9-]{0,38}/[a-z0-9._-]{1,100}"
REPO_PATTERN = rf"^{_REPO}$"
Repo = Annotated[str, Field(pattern=REPO_PATTERN)]
MAX_ISSUE_NUMBER = 2147483647
IssueNumber = Annotated[int, Field(strict=True, ge=1, le=MAX_ISSUE_NUMBER)]


def _issue_in_range(reference: str) -> str:
    # The pattern bounds the digits; the number is bounded like IssueNumber.
    if int(reference.rpartition("#")[2]) > MAX_ISSUE_NUMBER:
        raise ValueError(f"issue numbers are at most {MAX_ISSUE_NUMBER}")
    return reference


IssueRef = Annotated[
    str,
    Field(pattern=rf"^{_REPO}#[1-9][0-9]{{0,9}}$"),
    AfterValidator(_issue_in_range),
]
# 1 alpha = 10^9 rao. Amounts are exact integers, never floats, and at most
# 2^53 - 1 (over nine million alpha) so every JSON client, the dashboard and
# Backroom included, reads them exactly. Ditto credits use the same exact
# integer unit convention as Platform's airdrop lane (base unit: credit).
MAX_ALPHA_RAO = 2**53 - 1
MAX_CREDITS = MAX_ALPHA_RAO
AlphaRao = Annotated[int, Field(strict=True, ge=0, le=MAX_ALPHA_RAO)]
Credits = Annotated[int, Field(strict=True, ge=0, le=MAX_CREDITS)]
BountyPayoutAsset = Literal["alpha", "ditto_credits"]
BOUNTY_PAYOUT_ASSETS: tuple[BountyPayoutAsset, ...] = ("alpha", "ditto_credits")
BountyDittoLinkSource = Literal["coldkey", "hotkey"]
PAYOUT_HOLD_DITTO_UNLINKED = "payee_ditto_account_unlinked"
FundingMode = Literal["rehearsal", "live"]
BountySlotStatus = Literal[
    "open",
    "held",
    "claimed",
    "submitted",
    "rework",
    "accepted",
    "rejected",
    "expired",
    "withdrawn",
    "cancelled",
]
CLOSED_SLOT_STATUSES: tuple[BountySlotStatus, ...] = (
    "accepted",
    "rejected",
    "expired",
    "withdrawn",
    "cancelled",
)
BountyEventKind = Literal[
    "revision_published",
    "round_opened",
    "slot_held",
    "hold_expired",
    "hold_released",
    "slot_claimed",
    "fee_refund_owed",
    "claims_paused",
    "claims_resumed",
    "submitted",
    "withdrawn",
    "deadline_missed",
    "review_overdue",
    "rework_requested",
    "accepted",
    "rejected",
    "reviewer_reassigned",
    "appeal_filed",
    "appeal_upheld",
    "appeal_denied",
    "slot_cancelled",
    "slot_reopened",
    "fee_retained",
    "award_recorded",
    "obligation_approved",
    "transfer_dispatched",
    "transfer_confirmed",
    "transfer_failed",
    "transfer_uncertain",
    "fact_recorded",
]
# A claim's own outcome. Once claimed, the slot's status carries the work.
BountyClaimState = Literal["held", "hold_expired", "claimed", "refund_owed"]
BountyRefundReason = Literal[
    "hold_expired",
    "slot_lost",
    "identity_changed",
    "duplicate_payment",
    "cancelled",
    "system_fault",
    "accepted",
]
# Every obligation Platform records, and why. Recording one never moves funds.
BountyObligationKind = Literal["fee_refund", "fee_retained", "award"]
BountyObligationReason = Literal[
    "hold_expired",
    "slot_lost",
    "identity_changed",
    "duplicate_payment",
    "cancelled",
    "system_fault",
    "accepted",
    "rejected",
    "expired",
    "withdrawn",
    "accepted_work",
]
BountyObligationState = Literal[
    "retained",
    "awaiting_approval",
    # Above the payout policy's dual-approver limit: nobody can approve it
    # until a new policy revision raises the limit.
    "over_policy_limit",
    "approved",
    "dispatched",
    "uncertain",
    "confirmed",
    "failed",
]
BountyTransferState = Literal[
    "dispatched", "confirmed", "failed", "expired", "uncertain"
]
BountyFactKind = Literal["merged", "deployed", "adopted"]
# How far accepted work has been integrated: its furthest delivery fact.
BountyClaimIntegration = Literal["pending", "merged", "deployed", "adopted"]
# Rehearsal only: what the simulated executor reports. Live transfers have none.
BountyRehearsalOutcome = Literal["confirmed", "failed", "unknown"]
BountyReconcileOutcome = Literal["confirmed", "failed", "expired", "unknown"]
# Live custody/manual reconciliation without a confirmed chain receipt: mark
# an unsent or abandoned transfer failed/expired so a new approval round can open.
BountyManualReconcileOutcome = Literal["failed", "expired"]
BountyReviewDecision = Literal["accept", "changes_requested", "reject"]
# The public events a claimant can appeal: a rejection or a missed deadline.
BountyAppealSubjectKind = Literal["rejected", "deadline_missed"]
# A bounty's evaluation (#2944): what its build was estimated to cost, what it
# cost, and the operators' decision on the pilot. Hours, or days of turnaround.
BountyEvaluationKind = Literal["estimate", "actual"]
BountyEvaluationMetric = Literal[
    "build_hours",
    "reviewer_hours",
    "integration_hours",
    "operator_hours",
    "turnaround_days",
]
BountyEvaluationDecisionKind = Literal["expand", "revise", "stop"]
BountyEvaluationIntegration = Literal[
    "not_integrated", "integrating", "integrated", "adopted", "not_adopted"
]
MAX_EVALUATION_VALUE = 1_000_000
EvaluationValue = Annotated[
    float, Field(strict=True, ge=0, le=MAX_EVALUATION_VALUE, allow_inf_nan=False)
]
# An evaluation record's id; 0 names none, before the first.
EvaluationId = Annotated[int, Field(strict=True, ge=0, le=2**63 - 1)]
BountyCancelKind = Literal["team", "system_fault"]
GitSha = Annotated[str, Field(pattern=r"^[0-9a-f]{40}$")]
BlockHash = Annotated[str, Field(pattern=r"^0x[0-9a-f]{64}$")]

SPEC_DOMAIN = "ditto-bounty-spec:v1"
SPEC_DOMAIN_V2 = "ditto-bounty-spec:v2"
# The digest covers exactly these terms, in this domain version. A new field
# needs a new domain version, never a silent change to this tuple.
SPEC_V1_FIELDS = (
    "title",
    "scope",
    "public_interfaces",
    "acceptance_evidence",
    "dependencies",
    "reviewer_login",
    "entry_fee_alpha_rao",
    "reward_pool_alpha_rao",
    "attempts_per_round",
    "delivery_days",
    "review_days",
    "hold_minutes",
    "funding_mode",
    "fee_escrow_coldkey",
    "fee_escrow_hotkey",
)
# v2 adds asset-aware award payouts (alpha or ditto_credits). Existing v1
# alpha terms keep SPEC_DOMAIN and SPEC_V1_FIELDS unchanged so every published
# v1 spec_digest remains bit-for-bit identical.
SPEC_V2_FIELDS = (
    *SPEC_V1_FIELDS,
    "payout_asset",
    "reward_pool_credits",
)
LongText = Annotated[str, Field(min_length=1, max_length=20000)]


class BountyTerms(WireModel):
    """The public, signed terms of one bounty revision."""

    title: Annotated[str, Field(min_length=1, max_length=200)]
    scope: LongText
    public_interfaces: LongText
    acceptance_evidence: LongText
    dependencies: Annotated[list[IssueRef], Field(max_length=20)] = []
    reviewer_login: GithubLogin
    entry_fee_alpha_rao: AlphaRao
    reward_pool_alpha_rao: AlphaRao = 0
    payout_asset: BountyPayoutAsset = "alpha"
    reward_pool_credits: Credits | None = None
    attempts_per_round: Annotated[int, Field(strict=True, ge=1, le=10)] = 3
    delivery_days: Annotated[int, Field(strict=True, ge=1, le=60)] = 5
    review_days: Annotated[int, Field(strict=True, ge=1, le=60)] = 7
    hold_minutes: Annotated[int, Field(strict=True, ge=1, le=1440)] = 30
    funding_mode: FundingMode
    fee_escrow_coldkey: Address
    fee_escrow_hotkey: Address

    @model_validator(mode="after")
    def _single_asset_pool(self) -> BountyTerms:
        if self.payout_asset == "alpha" and self.reward_pool_credits is not None:
            raise ValueError("reward_pool_credits must be omitted for alpha payouts")
        if self.payout_asset == "ditto_credits" and (
            self.reward_pool_alpha_rao != 0 or self.reward_pool_credits is None
        ):
            raise ValueError(
                "ditto_credits payouts require a credits pool and no alpha pool"
            )
        return self


def bounty_spec_domain(
    terms: BountyTerms, *, spec_version: Literal[1, 2] | None = None
) -> str:
    """Return the canonical spec domain for ``terms`` (v1 for alpha, v2 for credits)."""
    if spec_version == 1:
        return SPEC_DOMAIN
    if spec_version == 2:
        return SPEC_DOMAIN_V2
    if terms.payout_asset != "alpha" or terms.reward_pool_credits is not None:
        return SPEC_DOMAIN_V2
    return SPEC_DOMAIN


def bounty_spec_digest(
    *,
    repo: str,
    issue: int,
    revision: int,
    terms: BountyTerms,
    spec_version: Literal[1, 2] | None = None,
) -> str:
    """SHA-256 of the canonical JSON of one revision's public terms."""
    values = terms.model_dump(mode="json")
    domain = bounty_spec_domain(terms, spec_version=spec_version)
    fields = SPEC_V2_FIELDS if domain == SPEC_DOMAIN_V2 else SPEC_V1_FIELDS
    document = {
        "domain": domain,
        "repo": repo,
        "issue": issue,
        "revision": revision,
        "terms": {name: values[name] for name in fields},
    }
    payload = json.dumps(
        document, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


CLAIM_DOMAIN = "ditto-bounty-claim:v1"
SIMULATED_FEE_DOMAIN = "ditto-bounty-simulated-fee:v1"


def bounty_team_digest(*, payee_coldkey: str, members: list[tuple[str, str]]) -> str:
    """SHA-256 of the canonical team: its payee and (hotkey, login) members.

    v1 claims are solo, a one-member team, so every claim has the shape a
    later team claim will use without a new signature domain.
    """
    document = {
        "payee_coldkey": payee_coldkey,
        "members": [
            {"hotkey": hotkey, "github_login": login}
            for hotkey, login in sorted(members)
        ],
    }
    payload = json.dumps(
        document, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def bounty_claim_message(
    *,
    netuid: int,
    repo: str,
    issue: int,
    revision: int,
    spec_digest: str,
    hotkey: str,
    payee_coldkey: str,
    github_login: str,
    team_digest: str,
    nonce: UUID,
    issued_at: datetime,
    key_kind: KeyKind,
    signer: str,
) -> bytes:
    """The exact bytes a contributor signs to claim a paid slot.

    The delivery deadline is not signed: it starts when the fee is
    confirmed, and its length (``delivery_days``) is in ``spec_digest``.
    """
    issued = _issued_stamp(issued_at)
    return (
        f"{CLAIM_DOMAIN}:{netuid}:{repo}:{issue}:{revision}:{spec_digest}:{hotkey}:"
        f"{payee_coldkey}:{github_login}:{team_digest}:{nonce}:{issued}:{key_kind}:"
        f"{signer}"
    ).encode()


SUBMIT_DOMAIN = "ditto-bounty-submit:v1"
WITHDRAW_DOMAIN = "ditto-bounty-withdraw:v1"
APPEAL_DOMAIN = "ditto-bounty-appeal:v1"


def bounty_submit_message(
    *,
    netuid: int,
    claim_id: UUID,
    hotkey: str,
    repo: str,
    pr_number: int,
    head_sha: str,
    nonce: UUID,
    issued_at: datetime,
    key_kind: KeyKind,
    signer: str,
) -> bytes:
    """Submit the exact commit of a pull request for review."""
    issued = _issued_stamp(issued_at)
    return (
        f"{SUBMIT_DOMAIN}:{netuid}:{claim_id}:{hotkey}:{repo}:{pr_number}:{head_sha}:"
        f"{nonce}:{issued}:{key_kind}:{signer}"
    ).encode()


def bounty_withdraw_message(
    *,
    netuid: int,
    claim_id: UUID,
    hotkey: str,
    nonce: UUID,
    issued_at: datetime,
    key_kind: KeyKind,
    signer: str,
) -> bytes:
    issued = _issued_stamp(issued_at)
    return (
        f"{WITHDRAW_DOMAIN}:{netuid}:{claim_id}:{hotkey}:{nonce}:{issued}:"
        f"{key_kind}:{signer}"
    ).encode()


def bounty_reason_digest(reason: str) -> str:
    return hashlib.sha256(reason.encode("utf-8")).hexdigest()


def bounty_appeal_message(
    *,
    netuid: int,
    claim_id: UUID,
    hotkey: str,
    subject_event_id: int,
    reason_digest: str,
    nonce: UUID,
    issued_at: datetime,
    key_kind: KeyKind,
    signer: str,
) -> bytes:
    """Appeal one public decision (a rejection or a missed deadline).

    The text stays private unless the appellant publishes it; the signature
    binds its digest.
    """
    issued = _issued_stamp(issued_at)
    return (
        f"{APPEAL_DOMAIN}:{netuid}:{claim_id}:{hotkey}:{subject_event_id}:"
        f"{reason_digest}:{nonce}:{issued}:{key_kind}:{signer}"
    ).encode()


def bounty_review_confirmation(
    *, repo: str, issue: int, claim_id: UUID, decision: str
) -> str:
    verb = {
        "accept": "ACCEPT",
        "changes_requested": "REQUEST CHANGES ON",
        "reject": "REJECT",
    }[decision]
    return f"{verb} BOUNTY CLAIM {repo}#{issue} {claim_id}"


def bounty_slot_confirmation(
    *, action: str, repo: str, issue: int, round_number: int, position: int
) -> str:
    return (
        f"{action.upper()} BOUNTY SLOT {repo}#{issue} ROUND {round_number} "
        f"SLOT {position}"
    )


def bounty_reassign_confirmation(*, repo: str, issue: int) -> str:
    return f"REASSIGN BOUNTY REVIEWER {repo}#{issue}"


def bounty_appeal_decision_confirmation(*, appeal_id: UUID, upheld: bool) -> str:
    return f"{'UPHOLD' if upheld else 'DENY'} BOUNTY APPEAL {appeal_id}"


def bounty_award_confirmation(
    *,
    claim_id: UUID,
    amount_alpha_rao: int | None = None,
    amount_credits: int | None = None,
) -> str:
    if (amount_alpha_rao is None) == (amount_credits is None):
        raise ValueError("provide exactly one of amount_alpha_rao or amount_credits")
    if amount_credits is not None:
        return f"AWARD BOUNTY CLAIM {claim_id} {amount_credits} DITTO CREDITS"
    return f"AWARD BOUNTY CLAIM {claim_id} {amount_alpha_rao} ALPHA RAO"


def bounty_payout_policy_confirmation(*, revision: int) -> str:
    return f"SET BOUNTY PAYOUT POLICY {revision}"


def bounty_approval_confirmation(
    *,
    obligation_id: UUID,
    round_number: int,
    payee: str,
    amount_alpha_rao: int | None = None,
    amount_credits: int | None = None,
) -> str:
    if (amount_alpha_rao is None) == (amount_credits is None):
        raise ValueError("provide exactly one of amount_alpha_rao or amount_credits")
    if amount_credits is not None:
        return (
            f"APPROVE BOUNTY OBLIGATION {obligation_id} ROUND {round_number} "
            f"{amount_credits} DITTO CREDITS TO {payee}"
        )
    return (
        f"APPROVE BOUNTY OBLIGATION {obligation_id} ROUND {round_number} "
        f"{amount_alpha_rao} ALPHA RAO TO {payee}"
    )


def bounty_dispatch_confirmation(*, obligation_id: UUID, round_number: int) -> str:
    return f"DISPATCH BOUNTY OBLIGATION {obligation_id} ROUND {round_number}"


def bounty_reconcile_confirmation(*, transfer_id: UUID) -> str:
    return f"RECONCILE BOUNTY TRANSFER {transfer_id}"


def bounty_abandon_transfer_confirmation(*, transfer_id: UUID) -> str:
    return f"ABANDON BOUNTY TRANSFER {transfer_id} NOT SENT"


def bounty_fact_confirmation(*, claim_id: UUID, kind: str) -> str:
    return f"RECORD BOUNTY {kind.upper()} {claim_id}"


def bounty_evaluation_entry_confirmation(
    *, repo: str, issue: int, kind: str, metric: str
) -> str:
    return f"RECORD BOUNTY {kind.upper()} {metric.upper()} {repo}#{issue}"


def bounty_evaluation_decision_confirmation(
    *, repo: str, issue: int, decision: str
) -> str:
    return f"DECIDE BOUNTY EVALUATION {repo}#{issue} {decision.upper()}"


SIMULATED_TRANSFER_DOMAIN = "ditto-bounty-simulated-transfer:v1"
SIMULATED_CREDIT_TRANSFER_DOMAIN = "ditto-bounty-simulated-credit-transfer:v1"


def bounty_credit_idempotency_key(obligation_id: UUID, round_number: int) -> str:
    """Deterministic idempotency key for one Ditto credits payout attempt."""
    if round_number < 1:
        raise ValueError("round_number must be positive")
    return f"bounty-credit:{obligation_id}:r{round_number}"


def simulated_transfer_block_hash(transfer_id: UUID) -> str:
    """The rehearsal receipt of one simulated transfer; no funds move."""
    digest = hashlib.sha256(
        f"{SIMULATED_TRANSFER_DOMAIN}:{transfer_id}".encode()
    ).hexdigest()
    return f"0x{digest}"


def simulated_credit_receipt(transfer_id: UUID) -> str:
    """The rehearsal receipt of one simulated Ditto credits transfer; no credits move."""
    digest = hashlib.sha256(
        f"{SIMULATED_CREDIT_TRANSFER_DOMAIN}:{transfer_id}".encode()
    ).hexdigest()
    return f"rehearsal:credits:{digest[:32]}"


def simulated_fee_block_hash(claim_id: UUID, signature: str) -> str:
    """The one rehearsal receipt that pays a claim's fee; no funds move.

    It derives from the claim's own signature, which only the claimant and
    Platform hold and no view shows. So nobody else can confirm the claim,
    just as only the payee can pay a live fee.
    """
    digest = hashlib.sha256(
        f"{SIMULATED_FEE_DOMAIN}:{claim_id}:{signature.lower()}".encode()
    ).hexdigest()
    return f"0x{digest}"


def bounty_publish_confirmation(
    *, repo: str, issue: int, revision: int, spec_digest: str
) -> str:
    return f"PUBLISH BOUNTY {repo}#{issue} REVISION {revision} {spec_digest}"


class BountyPublishPreviewRequest(WireModel):
    repo: Repo
    issue: IssueNumber
    expected_revision: Annotated[int, Field(strict=True, ge=0, le=2147483646)]
    terms: BountyTerms


class BountyPublishRequest(BountyPublishPreviewRequest):
    # The operator who records decisions; private, never part of the terms.
    reviewer_actor: Annotated[str, Field(min_length=1, max_length=120)]
    # Audit evidence: unbounded, like every operator reason.
    reason: Annotated[str, Field(min_length=8)]
    confirmation: Annotated[str, Field(min_length=1, max_length=400)]


class BountyPublishPreview(WireModel):
    revision: int
    spec_digest: Digest
    confirmation: str
    # Empty when the revision can be published as given.
    refusals: list[str]


class BountyRevisionView(WireModel):
    revision: int
    spec_digest: Digest
    terms: BountyTerms
    published_at: datetime


class BountyRoundView(WireModel):
    round: int
    opened_revision: int
    opened_at: datetime


class BountyClaimRequest(WireModel):
    netuid: Netuid
    repo: Repo
    issue: IssueNumber
    revision: Annotated[int, Field(strict=True, ge=1, le=2147483647)]
    spec_digest: Digest
    hotkey: Address
    payee_coldkey: Address
    github_login: GithubLogin
    team_digest: Digest
    nonce: UUID
    issued_at: AwareDatetime
    proof: ContributorProof


class BountyFeeReceipt(WireModel):
    """A finalized fee transfer: its block and extrinsic index."""

    block_hash: BlockHash
    block_number: Annotated[int, Field(strict=True, ge=0, le=4294967295)]
    extrinsic_index: Annotated[int, Field(strict=True, ge=0, le=65535)]


class BountyConfirmRequest(WireModel):
    receipt: BountyFeeReceipt


class BountyClaimsPauseRequest(WireModel):
    paused: bool
    reason: Annotated[str, Field(min_length=8)]
    confirmation: Annotated[str, Field(min_length=1, max_length=400)]


def bounty_pause_confirmation(*, repo: str, issue: int, paused: bool) -> str:
    verb = "PAUSE" if paused else "RESUME"
    return f"{verb} BOUNTY CLAIMS {repo}#{issue}"


class BountySubmitRequest(WireModel):
    netuid: Netuid
    claim_id: UUID
    hotkey: Address
    repo: Repo
    pr_number: IssueNumber
    head_sha: GitSha
    nonce: UUID
    issued_at: AwareDatetime
    proof: ContributorProof


class BountyWithdrawRequest(WireModel):
    netuid: Netuid
    claim_id: UUID
    hotkey: Address
    nonce: UUID
    issued_at: AwareDatetime
    proof: ContributorProof


class BountyAppealRequest(WireModel):
    netuid: Netuid
    claim_id: UUID
    hotkey: Address
    subject_event_id: Annotated[int, Field(strict=True, ge=1)]
    # Evidence, unbounded like every reason; the signature binds its digest.
    reason: Annotated[str, Field(min_length=1)]
    nonce: UUID
    issued_at: AwareDatetime
    proof: ContributorProof


class BountyReviewRequest(WireModel):
    claim_id: UUID
    # The exact submission decided, so a newer commit is never decided blind.
    submission_id: UUID
    decision: BountyReviewDecision
    reason: Annotated[str, Field(min_length=8)]
    # Required for changes_requested: the recorded rework deadline.
    rework_days: Annotated[int, Field(strict=True, ge=1, le=60)] | None = None
    # Public credit for accepted work, including derived ideas.
    attribution: Annotated[str, Field(max_length=2000)] | None = None
    confirmation: Annotated[str, Field(min_length=1, max_length=400)]


class BountyReassignRequest(WireModel):
    reviewer_actor: Annotated[str, Field(min_length=1, max_length=120)]
    reason: Annotated[str, Field(min_length=8)]
    confirmation: Annotated[str, Field(min_length=1, max_length=400)]


class BountyCancelRequest(WireModel):
    kind: BountyCancelKind
    reason: Annotated[str, Field(min_length=8)]
    confirmation: Annotated[str, Field(min_length=1, max_length=400)]


class BountyReopenRequest(WireModel):
    reason: Annotated[str, Field(min_length=8)]
    confirmation: Annotated[str, Field(min_length=1, max_length=400)]


class BountyAppealDecisionRequest(WireModel):
    upheld: bool
    reason: Annotated[str, Field(min_length=8)]
    # Required to uphold a missed deadline: the restored delivery window.
    restore_days: Annotated[int, Field(strict=True, ge=1, le=60)] | None = None
    confirmation: Annotated[str, Field(min_length=1, max_length=400)]


class BountySubmissionView(WireModel):
    submission_id: UUID
    pr_number: int
    head_sha: str
    submitted_at: datetime
    review_due_at: datetime
    decision: BountyReviewDecision | None
    # Public: why, and who is credited. The deciding operator stays private.
    decision_reason: str | None
    attribution: str | None
    rework_deadline_at: datetime | None
    decided_at: datetime | None


class BountyAppealView(WireModel):
    appeal_id: UUID
    subject_event_id: int
    reason_digest: Digest
    filed_at: datetime
    upheld: bool | None
    decided_at: datetime | None


class BountyAwardRequest(WireModel):
    amount_alpha_rao: (
        Annotated[int, Field(strict=True, ge=1, le=MAX_ALPHA_RAO)] | None
    ) = None
    amount_credits: Annotated[int, Field(strict=True, ge=1, le=MAX_CREDITS)] | None = (
        None
    )
    # Public credit, including derived ideas.
    attribution: Annotated[str, Field(min_length=1, max_length=2000)]
    reason: Annotated[str, Field(min_length=8)]
    confirmation: Annotated[str, Field(min_length=1, max_length=400)]

    @model_validator(mode="after")
    def _exactly_one_amount(self) -> BountyAwardRequest:
        if (self.amount_alpha_rao is None) == (self.amount_credits is None):
            raise ValueError(
                "provide exactly one of amount_alpha_rao or amount_credits"
            )
        return self


class BountyPayoutPolicyRequest(WireModel):
    expected_revision: Annotated[int, Field(strict=True, ge=0, le=2147483646)]
    # One approver up to this amount; two distinct approvers up to the next.
    single_approver_max_alpha_rao: AlphaRao
    dual_approver_max_alpha_rao: AlphaRao
    # Optional Ditto credits thresholds; omitted/null blocks credit approvals
    # fail-closed until explicitly authorized.
    single_approver_max_credits: Credits | None = None
    dual_approver_max_credits: Credits | None = None
    reason: Annotated[str, Field(min_length=8)]
    confirmation: Annotated[str, Field(min_length=1, max_length=400)]

    @model_validator(mode="after")
    def _paired_credit_limits(self) -> BountyPayoutPolicyRequest:
        if (self.single_approver_max_credits is None) != (
            self.dual_approver_max_credits is None
        ):
            raise ValueError(
                "single_approver_max_credits and dual_approver_max_credits must "
                "both be set or both be omitted"
            )
        if (
            self.single_approver_max_credits is not None
            and self.dual_approver_max_credits is not None
            and self.single_approver_max_credits > self.dual_approver_max_credits
        ):
            raise ValueError(
                "single_approver_max_credits must not exceed dual_approver_max_credits"
            )
        return self


class BountyPayoutPolicyView(WireModel):
    revision: int
    single_approver_max_alpha_rao: int
    dual_approver_max_alpha_rao: int
    single_approver_max_credits: int | None = None
    dual_approver_max_credits: int | None = None
    actor: str
    reason: str
    created_at: datetime


class BountyApprovalRequest(WireModel):
    """An approval binds the exact obligation, payee, amount and policy."""

    round: Annotated[int, Field(strict=True, ge=1, le=1000)]
    payee_coldkey: Address
    amount_alpha_rao: AlphaRao | None = None
    amount_credits: Annotated[int, Field(strict=True, ge=1, le=MAX_CREDITS)] | None = (
        None
    )
    policy_revision: Annotated[int, Field(strict=True, ge=1, le=2147483647)]
    confirmation: Annotated[str, Field(min_length=1, max_length=400)]

    @model_validator(mode="after")
    def _exactly_one_amount(self) -> BountyApprovalRequest:
        if (self.amount_alpha_rao is None) == (self.amount_credits is None):
            raise ValueError(
                "provide exactly one of amount_alpha_rao or amount_credits"
            )
        return self


class BountyDispatchRequest(WireModel):
    round: Annotated[int, Field(strict=True, ge=1, le=1000)]
    confirmation: Annotated[str, Field(min_length=1, max_length=400)]
    # A rehearsal executor needs the outcome to rehearse, never a default; a
    # live executor reports its own and refuses any, "confirmed" included.
    rehearsal_outcome: BountyRehearsalOutcome | None = None


class BountyReconcileRequest(WireModel):
    confirmation: Annotated[str, Field(min_length=1, max_length=400)]
    rehearsal_outcome: BountyReconcileOutcome | None = None
    # Live manual-chain reconciliation: either a finalized chain receipt
    # proving the exact payout transfer, or an explicit failed/expired outcome
    # when the transfer was never sent / abandoned so a fresh approval round
    # can open. Never set alongside rehearsal_outcome.
    receipt: BountyFeeReceipt | None = None
    manual_outcome: BountyManualReconcileOutcome | None = None
    # Required when setting manual_outcome; recorded on the reconciliation audit.
    reason: Annotated[str, Field(min_length=8)] | None = None


class BountyFactRequest(WireModel):
    kind: BountyFactKind
    # A commit, release or adoption reference anyone can check.
    reference: Annotated[str, Field(min_length=1, max_length=500)]
    confirmation: Annotated[str, Field(min_length=1, max_length=400)]


class BountyEvaluationEntryRequest(WireModel):
    kind: BountyEvaluationKind
    metric: BountyEvaluationMetric
    value: EvaluationValue
    # The current entry of this kind and metric, which this one supersedes;
    # 0 when there is none yet.
    expected_entry_id: EvaluationId
    # Context for the value, such as how it was measured.
    note: Annotated[str, Field(min_length=1, max_length=2000)] | None = None
    reason: Annotated[str, Field(min_length=8)]
    confirmation: Annotated[str, Field(min_length=1, max_length=400)]


class BountyEvaluationDecisionRequest(WireModel):
    decision: BountyEvaluationDecisionKind
    integration_status: BountyEvaluationIntegration
    # The current decision, which this one supersedes; 0 when there is none.
    expected_decision_id: EvaluationId
    reasons: Annotated[str, Field(min_length=8)]
    confirmation: Annotated[str, Field(min_length=1, max_length=400)]


class BountyTransferView(WireModel):
    transfer_id: UUID
    round: int
    asset: BountyPayoutAsset = "alpha"
    state: BountyTransferState
    receipt: BountyFeeReceipt | None
    external_receipt: str | None = None
    idempotency_key: str | None = None
    # Admin/Backroom-only: verified Ditto user id & link source credited; omitted on public views.
    payee_ditto_user_id: str | None = None
    ditto_link_source: BountyDittoLinkSource | None = None
    error_detail: str | None = None
    simulated: bool
    dispatched_at: datetime
    settled_at: datetime | None


class BountyObligationView(WireModel):
    obligation_id: UUID
    kind: BountyObligationKind
    reason: BountyObligationReason
    asset: BountyPayoutAsset = "alpha"
    payee_coldkey: str
    amount_alpha_rao: int
    amount_credits: int | None = None
    # Admin/Backroom-only: resolved Ditto user id & link source when linked.
    payee_ditto_user_id: str | None = None
    ditto_link_source: BountyDittoLinkSource | None = None
    # Operator- and miner-visible hold reason (e.g. payee_ditto_account_unlinked).
    payout_hold_reason: str | None = None
    state: BountyObligationState
    # The approval round in force and its approvals; retained fees need none.
    round: int
    approvals: int
    # None while no payout policy is configured or the amount is over its limit.
    approvals_required: int | None
    attribution: str | None
    simulated: bool
    created_at: datetime
    transfers: list[BountyTransferView]


class BountyFactView(WireModel):
    kind: BountyFactKind
    reference: str
    recorded_at: datetime


class BountyRefundView(WireModel):
    obligation_id: UUID
    reason: BountyRefundReason
    payee_coldkey: str
    amount_alpha_rao: int
    receipt: BountyFeeReceipt
    simulated: bool
    created_at: datetime


class BountyClaimView(WireModel):
    claim_id: UUID
    bounty_id: UUID
    repo: str
    issue: int
    revision: int
    spec_digest: Digest
    slot_id: UUID
    round: int
    position: int
    state: BountyClaimState
    slot_status: BountySlotStatus
    hotkey: str
    payee_coldkey: str
    github_login: str
    funding_mode: FundingMode
    fee_alpha_rao: int
    fee_escrow_coldkey: str
    fee_escrow_hotkey: str
    held_at: datetime
    hold_expires_at: datetime
    claimed_at: datetime | None
    deadline_at: datetime | None
    # Rehearsal only, and only in the hold's response to its signer: the
    # receipt that pays this claim's fee without funds.
    simulated_receipt: BountyFeeReceipt | None
    receipts: list[BountyFeeReceipt]
    refunds: list[BountyRefundView]
    submissions: list[BountySubmissionView]
    appeals: list[BountyAppealView]
    obligations: list[BountyObligationView]
    facts: list[BountyFactView]


class BountySlotClaimant(WireModel):
    """The public reservation view of a slot's current claim."""

    claim_id: UUID
    hotkey: str
    payee_coldkey: str
    github_login: str
    revision: int


class BountySlotView(WireModel):
    slot_id: UUID
    round: int
    position: int
    # The effective status: a lapsed hold reads as open before any write.
    status: BountySlotStatus
    status_changed_at: datetime
    hold_expires_at: datetime | None
    # Delivery or rework deadline for a claimed or rework slot.
    deadline_at: datetime | None
    review_due_at: datetime | None
    review_overdue: bool
    claimant: BountySlotClaimant | None


class BountyEventView(WireModel):
    event_id: int
    kind: BountyEventKind
    revision: int | None
    round: int | None
    slot_id: UUID | None
    claim_id: UUID | None
    recorded_at: datetime


class BountySlotCounts(WireModel):
    open: int
    held: int
    claimed: int
    submitted: int
    rework: int
    closed: int


class BountySummary(WireModel):
    bounty_id: UUID
    repo: str
    issue: int
    title: str
    current_revision: int
    spec_digest: Digest
    entry_fee_alpha_rao: int
    reward_pool_alpha_rao: int
    payout_asset: BountyPayoutAsset = "alpha"
    reward_pool_credits: int | None = None
    delivery_days: int
    review_days: int
    reviewer_login: str
    funding_mode: FundingMode
    current_round: int
    claims_paused: bool
    slots: BountySlotCounts
    reviews_overdue: int
    # Awards recorded against the reward pool. Each stays within the pool of
    # the revision its claim signed, which a later revision never changes.
    awarded_alpha_rao: int
    awarded_credits: int = 0
    published_at: datetime
    updated_at: datetime


class BountyBoardPage(WireModel):
    items: list[BountySummary]
    total: int
    limit: int
    offset: int


class BountyDetail(WireModel):
    summary: BountySummary
    revisions: list[BountyRevisionView]
    rounds: list[BountyRoundView]
    slots: list[BountySlotView]
    events: list[BountyEventView]


# Operator views: private actors, reasons and appeal statements. Admin only.
BountyAuditKind = Literal[
    "revision_published",
    "claims_paused",
    "claims_resumed",
    "reviewer_assigned",
    "review_decided",
    "appeal_decided",
    "slot_cancelled",
    "slot_reopened",
    "award_recorded",
    "obligation_approved",
    "transfer_dispatched",
    "transfer_reconciled",
    "fact_recorded",
    "evaluation_recorded",
    "evaluation_decided",
]


class BountyAuditEntry(WireModel):
    """One private operator record: who did what, when, and why."""

    kind: BountyAuditKind
    actor: str
    reason: str | None
    detail: str
    recorded_at: datetime
    claim_id: UUID | None
    slot_id: UUID | None
    obligation_id: UUID | None


class BountyAdminRevisionView(WireModel):
    revision: int
    spec_digest: Digest
    reviewer_actor: str
    actor: str
    reason: str
    published_at: datetime


class BountyAdminAppealView(WireModel):
    appeal_id: UUID
    claim_id: UUID
    subject_event_id: int
    # The appellant's statement; public views show only its digest.
    statement: str
    reason_digest: Digest
    filed_at: datetime
    upheld: bool | None
    decided_by: str | None
    decision_reason: str | None
    decided_at: datetime | None
    # The delivery deadline an upheld appeal restored; null otherwise.
    restored_deadline_at: datetime | None


class BountyEvaluationEntryView(WireModel):
    entry_id: int
    kind: BountyEvaluationKind
    metric: BountyEvaluationMetric
    value: float
    note: str | None
    reason: str
    actor: str
    recorded_at: datetime


class BountyEvaluationDecisionView(WireModel):
    decision_id: int
    decision: BountyEvaluationDecisionKind
    integration_status: BountyEvaluationIntegration
    reasons: str
    actor: str
    recorded_at: datetime


class BountyEvaluationView(WireModel):
    """Every evaluation record, oldest first. The latest entry of each kind
    and metric, and the latest decision, are current."""

    entries: list[BountyEvaluationEntryView]
    decisions: list[BountyEvaluationDecisionView]


class BountyReportAmount(WireModel):
    count: int
    alpha_rao: int


class BountyReportCheck(WireModel):
    """One settlement invariant, checked against the recorded history."""

    name: str
    ok: bool
    detail: str


# What became of a claim's entry fee.
BountyReportFee = Literal["unpaid", "undecided", "refund_owed", "refunded", "retained"]


class BountyReportReceipt(WireModel):
    """A confirmed transfer of one of a claim's obligations, with its receipt."""

    obligation_id: UUID
    kind: BountyObligationKind
    asset: BountyPayoutAsset = "alpha"
    amount_alpha_rao: int
    amount_credits: int | None = None
    round: int
    receipt: BountyFeeReceipt | None = None
    external_receipt: str | None = None
    simulated: bool
    settled_at: datetime | None


class BountyReportAccepted(WireModel):
    """What an accepted claim delivered, how far it was integrated, and what
    it was paid."""

    pr_number: int
    head_sha: str
    accepted_at: datetime
    # From the fee's confirmation to the acceptance, rounded to the second.
    claim_to_accept_seconds: int
    # The furthest delivery fact recorded: merged, deployed or adopted.
    integration_status: BountyClaimIntegration
    facts: list[BountyFactView]
    receipts: list[BountyReportReceipt]


class BountyReportClaim(WireModel):
    claim_id: UUID
    github_login: str
    round: int
    position: int
    # The claim's own slot status once its fee is paid; its hold outcome before.
    outcome: str
    fee: BountyReportFee
    award_alpha_rao: int
    award_credits: int = 0
    award_state: BountyObligationState | None
    attribution: str | None
    submissions: int
    claimed_at: datetime | None
    decided_at: datetime | None
    # Accepted claims only; null for every other outcome.
    accepted: BountyReportAccepted | None


class BountyReportMetrics(WireModel):
    """The current value of each evaluation metric; null when none is recorded."""

    build_hours: float | None
    reviewer_hours: float | None
    integration_hours: float | None
    operator_hours: float | None
    turnaround_days: float | None


class BountyReportEvaluation(WireModel):
    """The pilot's evaluation. Estimates and actuals are kept apart, and no
    operator is named; an absent record reads null."""

    estimates: BountyReportMetrics
    actuals: BountyReportMetrics
    decision: BountyEvaluationDecisionKind | None
    integration_status: BountyEvaluationIntegration | None
    reasons: str | None
    decided_at: datetime | None


class BountyReport(WireModel):
    """A source-safe account of one bounty for its evaluation (#2944).

    Beyond what public views show, it adds only the current evaluation
    values and decision with its reasons, and it counts operator actions
    without naming operators, so it can be published as it is.
    """

    # The bounty: its issue, the current revision's title and digest, and
    # when its first revision was published.
    repo: str
    issue: int
    title: str
    revision: int
    spec_digest: Digest
    published_at: datetime
    # From that first publication to the first acceptance, rounded to the
    # second; null until work is accepted.
    publish_to_first_accept_seconds: int | None
    funding_mode: FundingMode
    slots: BountySlotCounts
    claims: list[BountyReportClaim]
    # Paid entry fees and what became of them.
    fees_paid: BountyReportAmount
    fees_refunded: BountyReportAmount
    fees_refund_owed: BountyReportAmount
    fees_retained: BountyReportAmount
    fees_undecided: BountyReportAmount
    # Payments that never won a slot: late, lost, changed identity, duplicate.
    payments_returned: BountyReportAmount
    payments_return_owed: BountyReportAmount
    reward_pool_alpha_rao: int
    payout_asset: BountyPayoutAsset = "alpha"
    reward_pool_credits: int | None = None
    awarded: BountyReportAmount
    awards_paid: BountyReportAmount
    awarded_credits: int = 0
    awards_paid_credits: int = 0
    transfers: dict[BountyTransferState, int]
    decisions: dict[BountyReviewDecision, int]
    median_review_seconds: int | None
    reviews_overdue: int
    appeals_filed: int
    appeals_upheld: int
    appeals_denied: int
    facts: dict[BountyFactKind, int]
    operator_actions: int
    checks: list[BountyReportCheck]
    evaluation: BountyReportEvaluation


class BountyOperatorView(WireModel):
    detail: BountyDetail
    reviewer_actor: str
    revisions: list[BountyAdminRevisionView]
    claims: list[BountyClaimView]
    appeals: list[BountyAdminAppealView]
    audit: list[BountyAuditEntry]
    evaluation: BountyEvaluationView
    report: BountyReport


class BountyReviewQueueItem(WireModel):
    bounty_id: UUID
    repo: str
    issue: int
    title: str
    claim_id: UUID
    slot_id: UUID
    round: int
    position: int
    hotkey: str
    github_login: str
    submission: BountySubmissionView
    overdue: bool
    reviewer_actor: str


class BountyReviewQueue(WireModel):
    items: list[BountyReviewQueueItem]
    total: int


class BountySettlementItem(WireModel):
    bounty_id: UUID
    repo: str
    issue: int
    claim_id: UUID
    obligation: BountyObligationView
    # Operators who approved the obligation's current round.
    approvers: list[str]


class BountySettlementQueue(WireModel):
    items: list[BountySettlementItem]
    total: int


class BountyAppealQueueItem(WireModel):
    """One appeal awaiting a decision, with what an operator decides it on."""

    appeal_id: UUID
    claim_id: UUID
    bounty_id: UUID
    repo: str
    issue: int
    title: str
    slot_id: UUID
    round: int
    position: int
    hotkey: str
    github_login: str
    # The appealed public event: a rejection or a missed deadline.
    subject_event_id: int
    subject_kind: BountyAppealSubjectKind
    subject_recorded_at: datetime
    # The appellant's statement; public views show only its digest.
    statement: str
    reason_digest: Digest
    filed_at: datetime


class BountyAppealQueue(WireModel):
    items: list[BountyAppealQueueItem]
    total: int
