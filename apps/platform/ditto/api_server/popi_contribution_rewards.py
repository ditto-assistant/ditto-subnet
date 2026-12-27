"""Approvals, receipts and the unpaid preview for merged contributions.

The approver rule, pending owner confirmation: Ditto's review of the exact merged
commit is one approval and one person without a conflict is the other. Two people
are needed when Ditto did not clear that commit, for any T3, and for a tier above
the one the task was published with.
"""

from __future__ import annotations

import hashlib
from collections.abc import Collection, Sequence
from datetime import UTC, datetime
from typing import Any, Final
from uuid import UUID, uuid4

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ditto.api_models.popi import (
    BASIS_POINT_SCALE,
    MERGED_CONTRIBUTION_TRACK,
    PopiContributionPolicy,
    PopiImpactTier,
)
from ditto.api_models.popi_contributions import (
    PopiContributionApprovalView,
    PopiContributionDecisionRequest,
    PopiContributionDecisionView,
    PopiContributionMintRequest,
    PopiContributionPage,
    PopiContributionPreview,
    PopiContributionPreviewEntry,
    PopiContributionView,
    contribution_mint_confirmation,
)
from ditto.api_server import popi as lane
from ditto.api_server import popi_contributions as contributions
from ditto.api_server.github_link import GithubLinkClient
from ditto.chain import ChainClient
from ditto.db.models import (
    PopiContribution,
    PopiContributionCheck,
    PopiContributionDecision,
    PopiContributionTask,
    PopiReceipt,
)
from ditto.db.queries.contributor_identity import current_cla_version

# Facts an approval was given for. A new check with any of these different needs
# new approvals; one that only moved the clock or the branch head does not.
_BOUND_EVIDENCE: Final = ("author_id", "co_author_ids", "ditto_review", "task_digest")


def _binding(check: PopiContributionCheck) -> tuple[Any, ...]:
    return (
        check.merge_commit_sha,
        check.merged_head_sha,
        check.hotkey,
        check.coldkey,
        check.ditto_approved,
        sorted(check.flags),
        *(check.evidence.get(key) for key in _BOUND_EVIDENCE),
    )


def _required_people(
    tier: str | None, *, max_tier: str, ditto_approved: bool
) -> tuple[int, str]:
    """How many people must approve, and the reason to show."""
    if not ditto_approved:
        return 2, "Two people: Ditto's review did not clear the merged commit."
    if tier == "T3":
        return 2, "Two people: every T3 needs a second person."
    if tier is not None and lane.TIER_ORDER.index(tier) > lane.TIER_ORDER.index(  # type: ignore[arg-type]
        max_tier  # type: ignore[arg-type]
    ):
        return 2, "Two people: the tier is above the task's published maximum."
    return 1, "Ditto's review and one person without a conflict."


def approval_state(
    task: PopiContributionTask,
    check: PopiContributionCheck | None,
    decisions: Sequence[PopiContributionDecision],
    checks: dict[UUID, PopiContributionCheck],
) -> PopiContributionApprovalView:
    """Fold the decisions, oldest first, against the latest check.

    A new proposal or a rejection voids every approval before it.
    """
    proposed: PopiImpactTier | None = None
    rejected = False
    people: set[int] = set()
    for decision in decisions:
        if decision.kind == "propose_tier":
            proposed, rejected, people = decision.tier, False, set()  # type: ignore[assignment]
        elif decision.kind == "reject":
            rejected, people = True, set()
        elif (
            not rejected
            and check is not None
            and decision.tier == proposed
            and decision.actor_github_user_id is not None
            and _binding(checks[decision.check_id]) == _binding(check)
        ):
            people.add(decision.actor_github_user_id)
    ditto = check is not None and check.ditto_approved
    required, rule = _required_people(
        proposed, max_tier=task.max_tier, ditto_approved=ditto
    )
    return PopiContributionApprovalView(
        rejected=rejected,
        proposed_tier=proposed,
        ditto_review_counts=ditto,
        human_approvals=len(people),
        human_approvals_required=required,
        rule=rule,
        approved=proposed is not None and not rejected and len(people) >= required,
    )


async def _decisions(
    session: AsyncSession, contribution_ids: Sequence[UUID]
) -> tuple[
    dict[UUID, list[PopiContributionDecision]], dict[UUID, PopiContributionCheck]
]:
    """Decisions oldest first, and every check any of them was made on."""
    grouped: dict[UUID, list[PopiContributionDecision]] = {
        key: [] for key in contribution_ids
    }
    if not contribution_ids:
        return grouped, {}
    rows = await session.execute(
        select(PopiContributionDecision, PopiContributionCheck)
        .join(
            PopiContributionCheck,
            PopiContributionCheck.check_id == PopiContributionDecision.check_id,
        )
        .where(PopiContributionDecision.contribution_id.in_(contribution_ids))
        .order_by(
            PopiContributionDecision.created_at, PopiContributionDecision.decision_id
        )
    )
    checks: dict[UUID, PopiContributionCheck] = {}
    for decision, check in rows:
        grouped[decision.contribution_id].append(decision)
        checks[check.check_id] = check
    return grouped, checks


async def _receipts(
    session: AsyncSession, contribution_ids: Sequence[UUID]
) -> dict[UUID, PopiReceipt]:
    if not contribution_ids:
        return {}
    rows = await session.scalars(
        select(PopiReceipt).where(PopiReceipt.contribution_id.in_(contribution_ids))
    )
    return {row.contribution_id: row for row in rows if row.contribution_id is not None}


def attention_codes(
    check: PopiContributionCheck | None,
    receipt: PopiReceipt | None,
    *,
    was_linked: bool,
    was_signed: bool,
) -> list[str]:
    """Why a person should look again. It never blocks or changes anything.

    An active receipt needs everything that made it eligible. Work without one
    is only news when it was reverted or lost a link or agreement it once had;
    what it never had is an ordinary blocker.
    """
    if check is None or (receipt is not None and receipt.revoked_at is not None):
        return []
    found = [code for code in check.blockers if code in contributions.LOST_CODES]
    if receipt is None:
        lost_link = {"no_github_link", "hotkey_owner_changed", "hotkey_has_no_owner"}
        lost_agreement = {"cla_not_signed", "cla_not_published"}
        return [
            code
            for code in found
            if code in ("reverted", "merge_not_on_default_branch")
            or (was_linked and code in lost_link)
            or (was_signed and code in lost_agreement)
        ]
    if check.hotkey is not None and (check.hotkey, check.coldkey) != (
        receipt.miner_hotkey,
        receipt.miner_coldkey,
    ):
        found.append("link_moved")
    if "later_commits_undid_part" in check.flags:
        found.append("later_commits_undid_part")
    return found


async def check_history(
    session: AsyncSession, contribution_ids: Sequence[UUID]
) -> dict[UUID, tuple[bool, bool]]:
    """Whether any check ever found a link, and ever found a signed agreement."""
    if not contribution_ids:
        return {}
    rows = await session.execute(
        select(
            PopiContributionCheck.contribution_id,
            func.bool_or(PopiContributionCheck.github_link_id.is_not(None)),
            func.bool_or(PopiContributionCheck.cla_signature_id.is_not(None)),
        )
        .where(PopiContributionCheck.contribution_id.in_(contribution_ids))
        .group_by(PopiContributionCheck.contribution_id)
    )
    return {key: (linked, signed) for key, linked, signed in rows}


async def views(
    session: AsyncSession,
    rows: Sequence[tuple[PopiContribution, PopiContributionTask]],
) -> list[PopiContributionView]:
    ids = [contribution.contribution_id for contribution, _ in rows]
    latest = await contributions.latest_checks(session, ids)
    decisions, checks = await _decisions(session, ids)
    receipts = await _receipts(session, ids)
    history = await check_history(session, ids)
    result = []
    for contribution, task in rows:
        key = contribution.contribution_id
        check, receipt = latest.get(key), receipts.get(key)
        revoked = receipt is not None and receipt.revoked_at is not None
        was_linked, was_signed = history.get(key, (False, False))
        attention = attention_codes(
            check, receipt, was_linked=was_linked, was_signed=was_signed
        )
        if approval_state(task, check, decisions[key], checks).rejected and not receipt:
            attention = []
        result.append(
            PopiContributionView(
                contribution_id=key,
                task=contributions.task_view(task),
                repo=contribution.repo,
                pr_number=contribution.pr_number,
                pr_url=contributions.pr_url(contribution),
                github_user_id=contribution.github_user_id,
                github_login=contribution.github_login,
                pr_created_at=contribution.pr_created_at,
                registered_by=contribution.registered_by,
                registered_at=contribution.registered_at,
                latest_check=contributions.check_view(check) if check else None,
                approval=approval_state(task, check, decisions[key], checks),
                decisions=[
                    PopiContributionDecisionView.model_validate(
                        decision, from_attributes=True
                    )
                    for decision in decisions[key]
                ],
                receipt_id=receipt.receipt_id if receipt else None,
                receipt_revoked=revoked,
                receipt_needs_review=receipt is not None and bool(attention),
                attention=contributions.notes(attention),
            )
        )
    return result


async def _load(
    session: AsyncSession, contribution_id: UUID, *, lock: bool = False
) -> tuple[PopiContribution, PopiContributionTask]:
    contribution = await session.get(
        PopiContribution, contribution_id, with_for_update=lock
    )
    if contribution is None:
        raise HTTPException(404, "contribution not found")
    task = await session.get(PopiContributionTask, contribution.task_id)
    assert task is not None
    return contribution, task


async def view(session: AsyncSession, contribution_id: UUID) -> PopiContributionView:
    return (await views(session, [await _load(session, contribution_id)]))[0]


async def list_contributions(
    session: AsyncSession, *, limit: int, offset: int
) -> PopiContributionPage:
    rows = await session.execute(
        select(PopiContribution, PopiContributionTask)
        .join(
            PopiContributionTask,
            PopiContributionTask.task_id == PopiContribution.task_id,
        )
        .order_by(
            PopiContribution.registered_at.desc(), PopiContribution.contribution_id
        )
        .limit(limit)
        .offset(offset)
    )
    count = await session.scalar(select(func.count()).select_from(PopiContribution))
    return PopiContributionPage(
        items=await views(session, [(c, t) for c, t in rows]),
        count=count or 0,
        limit=limit,
        offset=offset,
    )


async def _unconflicted_operator(
    session: AsyncSession,
    *,
    policy: PopiContributionPolicy,
    actor: str,
    contribution: PopiContribution,
    check: PopiContributionCheck,
) -> int:
    """The operator's GitHub account, refused if this is their own work."""
    account = next(
        (o.github_user_id for o in policy.operators if o.actor == actor.lower()), None
    )
    if account is None:
        raise HTTPException(
            403,
            "your Backroom login has no GitHub account in "
            "contribution_policy.operators, so conflicts cannot be checked",
        )
    people = lane.ContributorPeople(await lane.contributor_links(session))
    mine = people.of_account(account)
    involved = {
        people.of_account(contribution.github_user_id),
        *(people.of_account(i) for i in check.evidence["co_author_ids"]),
    }
    if check.coldkey is not None:
        involved.add(people.of_coldkey(check.coldkey))
    if mine in involved:
        raise HTTPException(
            403, "you wrote, co-wrote or would be paid for this contribution"
        )
    return account


async def record_decision(
    session: AsyncSession,
    *,
    contribution_id: UUID,
    body: PopiContributionDecisionRequest,
    actor: str,
) -> PopiContributionView:
    # The lock orders decisions, so an approval always names the proposal it saw.
    contribution, task = await _load(session, contribution_id, lock=True)
    check = (await contributions.latest_checks(session, [contribution_id])).get(
        contribution_id
    )
    if check is None or check.check_id != body.check_id:
        raise HTTPException(409, "check_id is not the latest check; read it again")
    values, _ = await lane.load_settings(session)
    account = await _unconflicted_operator(
        session,
        policy=values.contribution_policy,
        actor=actor,
        contribution=contribution,
        check=check,
    )
    if contribution_id in await _receipts(session, [contribution_id]):
        raise HTTPException(409, "this contribution already has a receipt")
    if body.kind == "propose_tier" and check.merged_at is None:
        raise HTTPException(409, "a tier can be proposed once the work is merged")
    if body.council_votes is not None:
        status, tier = lane.resolve_council_consensus(
            stage1_gate_passed=True, votes=body.council_votes
        )
        if status != "accepted" or tier != body.tier:
            raise HTTPException(
                422, f"the council votes resolve to {status} {tier or ''}".rstrip()
            )
    if body.kind == "approve":
        if check.blockers:
            raise HTTPException(
                409, "a blocked or waiting contribution cannot be approved"
            )
        decisions, checks = await _decisions(session, [contribution_id])
        state = approval_state(task, check, decisions[contribution_id], checks)
        if state.rejected or state.proposed_tier != body.tier:
            raise HTTPException(409, "approve the tier that is currently proposed")
    session.add(
        PopiContributionDecision(
            decision_id=uuid4(),
            contribution_id=contribution_id,
            check_id=check.check_id,
            kind=body.kind,
            source="council" if body.council_votes is not None else "operator",
            tier=body.tier,
            actor=actor,
            actor_github_user_id=account,
            reason=body.reason,
            council_votes=(
                [vote.model_dump(mode="json") for vote in body.council_votes]
                if body.council_votes is not None
                else None
            ),
            created_at=datetime.now(UTC),
        )
    )
    await session.flush()
    return await view(session, contribution_id)


async def mint_contribution_receipt(
    maker: async_sessionmaker[AsyncSession],
    *,
    github: GithubLinkClient,
    chain: ChainClient,
    netuid: int,
    contribution_id: UUID,
    body: PopiContributionMintRequest,
    actor: str,
) -> PopiContributionView:
    """Check everything again, then mint from that check alone."""
    async with maker() as session:
        _, task = await _load(session, contribution_id)
        values, _ = await lane.load_settings(session)
    expected = contribution_mint_confirmation(task.slug)
    if body.confirmation != expected:
        raise HTTPException(400, f"confirmation must match exact phrase: {expected!r}")
    if not values.contribution_policy.owner_confirmed:
        raise HTTPException(
            409, "no receipt can be minted until the owner confirms the policy"
        )
    fresh = await contributions.check_contribution(
        maker,
        github=github,
        chain=chain,
        netuid=netuid,
        contribution_id=contribution_id,
    )
    try:
        async with maker() as session, session.begin():
            contribution, task = await _load(session, contribution_id, lock=True)
            check = (await contributions.latest_checks(session, [contribution_id]))[
                contribution_id
            ]
            if check.check_id != fresh:
                raise HTTPException(409, "another check ran at the same time; retry")
            if check.blockers:
                raise HTTPException(
                    409,
                    "not eligible: "
                    + " ".join(n.message for n in contributions.notes(check.blockers)),
                )
            values, _ = await lane.load_settings(session)
            await _unconflicted_operator(
                session,
                policy=values.contribution_policy,
                actor=actor,
                contribution=contribution,
                check=check,
            )
            decisions, checks = await _decisions(session, [contribution_id])
            state = approval_state(task, check, decisions[contribution_id], checks)
            if not state.approved or state.proposed_tier != body.tier:
                raise HTTPException(409, f"tier {body.tier} is not approved")
            proposal = [
                d for d in decisions[contribution_id] if d.kind == "propose_tier"
            ][-1]
            # A check without blockers always has a merge and a linked payee.
            assert check.hotkey and check.coldkey and check.merged_at
            now = datetime.now(UTC)
            receipt = PopiReceipt(
                receipt_id=uuid4(),
                track=MERGED_CONTRIBUTION_TRACK,
                miner_coldkey=check.coldkey,
                miner_hotkey=check.hotkey,
                submission_id=f"pr-{contribution_id}",
                source_sha256=hashlib.sha256(
                    f"{contribution.repo}@{check.merged_head_sha}".encode()
                ).hexdigest(),
                feature_slug=task.slug,
                feature_title=task.title,
                feature_summary=(
                    f"Merged pull request {contribution.repo}"
                    f"#{contribution.pr_number} by {contribution.github_login}."
                ),
                impact_tier=body.tier,
                blog_post_url=contributions.pr_url(contribution),
                # The digest of the public evidence, not of a private merge.
                private_merge_attestation_sha=check.evidence_sha256,
                council_verdict_json={
                    "consensus": "unanimous_accept"
                    if proposal.source == "council"
                    and all(
                        vote["verdict"] == "accept"
                        for vote in proposal.council_votes or []
                    )
                    else "tiebreaker_accept"
                    if proposal.source == "council"
                    else "human_override",
                    "votes": proposal.council_votes or [],
                    "notes": state.rule,
                },
                # Merged is not live, so the shipped date stays empty.
                shipped_at=None,
                taper_started_at=now,
                version=1,
                target_repo=contribution.repo,
                contribution_id=contribution_id,
                contribution_task_id=task.task_id,
                contributor_github_user_id=contribution.github_user_id,
                minted_by=actor,
                created_at=now,
            )
            session.add(receipt)
            await session.flush()
            # Public, so it states the rule and never an operator's own words.
            await lane.append_receipt_audit(
                session,
                receipt,
                action="mint",
                changes=lane.mint_changes(receipt),
                reason=f"Merged contribution, tier {body.tier}. {state.rule}",
                actor=actor,
                now=now,
                operator_proof="verified",
            )
            return await view(session, contribution_id)
    except IntegrityError as exc:
        raise HTTPException(
            409, "this contribution or its task already has a receipt"
        ) from exc


async def build_preview(
    session: AsyncSession, *, registered_hotkeys: Collection[str] | None
) -> PopiContributionPreview:
    """What merged work would have received at the pretend share.

    It includes work that is still blocked or waiting, with the reason, so the
    preview is useful before an agreement is published. Reverted and staff work
    is left out.
    """
    now = datetime.now(UTC)
    values, _ = await lane.load_settings(session)
    policy = values.contribution_policy
    rows = [
        (c, t)
        for c, t in await session.execute(
            select(PopiContribution, PopiContributionTask)
            .join(
                PopiContributionTask,
                PopiContributionTask.task_id == PopiContribution.task_id,
            )
            .order_by(PopiContribution.registered_at, PopiContribution.contribution_id)
        )
    ]
    ids = [contribution.contribution_id for contribution, _ in rows]
    latest = await contributions.latest_checks(session, ids)
    decisions, checks = await _decisions(session, ids)
    receipts = await _receipts(session, ids)
    people = lane.ContributorPeople(await lane.contributor_links(session))
    excluded = {
        "author_is_staff",
        "payee_is_subnet_owner",
        "reverted",
        "merge_not_on_default_branch",
        "repo_not_allowed",
        "wrong_base",
    }
    awaiting_tier = 0
    held: list[tuple[tuple[str, str], float]] = []
    counted: list[dict[str, Any]] = []
    # A task can have one receipt, so only its first qualifying work counts.
    taken: set[UUID] = set()
    for contribution, task in rows:
        key = contribution.contribution_id
        check, receipt = latest.get(key), receipts.get(key)
        if check is None or check.merged_at is None or excluded & set(check.blockers):
            continue
        if receipt is not None and receipt.revoked_at is not None:
            continue
        state = approval_state(task, check, decisions[key], checks)
        if state.rejected or task.task_id in taken:
            continue
        tier: PopiImpactTier | None = (
            receipt.impact_tier if receipt is not None else state.proposed_tier  # type: ignore[assignment]
        )
        if tier is None:
            awaiting_tier += 1
            continue
        taken.add(task.task_id)
        if check.coldkey is not None:
            people.join(check.coldkey, contribution.github_user_id)
        view_ = contributions.check_view(check)
        # The clock starts at the receipt. Without one, assume it was minted as
        # early as the rules allow, when the hold ended.
        started = (
            lane.receipt_clock_start(receipt)
            if receipt is not None
            else view_.hold_ends_at or check.merged_at
        )
        credit = lane.tapered_credit(tier, started, settings=values, as_of=now)
        held.append((("", str(contribution.github_user_id)), credit))
        counted.append(
            {
                "pr_url": contributions.pr_url(contribution),
                "pr_number": contribution.pr_number,
                "github_login": contribution.github_login,
                "task_slug": task.slug,
                "task_title": task.title,
                "tier": tier,
                "tier_basis": "receipt"
                if receipt is not None
                else "approved"
                if state.approved
                else "proposed",
                "status": view_.status,
                "blockers": view_.blockers,
                "checked_at": check.checked_at,
                "merged_at": check.merged_at,
                "hold_ends_at": view_.hold_ends_at,
                "hotkey": check.hotkey,
                "hotkey_registered": check.hotkey in registered_hotkeys
                if check.hotkey is not None and registered_hotkeys is not None
                else None,
                "active_credit": credit,
            }
        )
    capped = lane.cap_credits(
        [(people.of_account(int(account)), credit) for (_, account), credit in held],
        cap=policy.max_active_credits_per_person,
    )
    total = sum(capped)
    unlocked = (
        policy.preview_share_bps
        / BASIS_POINT_SCALE
        * min(1.0, total / policy.target_active_credits)
    )
    open_tasks = await session.scalar(
        select(func.count())
        .select_from(PopiContributionTask)
        .where(PopiContributionTask.closed_at.is_(None))
    )
    entries = [
        PopiContributionPreviewEntry(
            **fields,
            counted_credit=credit,
            would_have_received_share=unlocked * credit / total if total else 0.0,
        )
        for fields, credit in zip(counted, capped, strict=True)
    ]
    entries.sort(key=lambda e: (-e.would_have_received_share, e.pr_number))
    return PopiContributionPreview(
        as_of=now,
        paid_share_bps=values.contribution_popi_share_bps,
        preview_share_bps=policy.preview_share_bps,
        policy_owner_confirmed=policy.owner_confirmed,
        agreement_published=await current_cla_version(session) is not None,
        target_repos=policy.target_repos,
        hold_days=policy.hold_days,
        max_active_credits_per_person=policy.max_active_credits_per_person,
        target_active_credits=policy.target_active_credits,
        tier_credits=values.tier_credits,
        open_tasks=open_tasks or 0,
        awaiting_tier=awaiting_tier,
        entries=entries,
    )
