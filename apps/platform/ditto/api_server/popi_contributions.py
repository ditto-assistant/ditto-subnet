"""Published tasks and verified pull requests for merged-contribution PoPI.

An operator publishes a task and names a pull request for it. Platform reads
the author, merge, review and later history from GitHub, and the paid keys from
the author's verified link, so no request can state any of them. Nothing here
creates a receipt.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Final
from uuid import UUID, uuid4

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ditto.api_models.popi import PopiContributionPolicy
from ditto.api_models.popi_contributions import (
    PopiContributionCheckView,
    PopiContributionNote,
    PopiContributionPage,
    PopiContributionRegisterRequest,
    PopiContributionStatus,
    PopiContributionTaskCloseRequest,
    PopiContributionTaskPage,
    PopiContributionTaskRequest,
    PopiContributionTaskView,
    PopiContributionView,
    contribution_task_confirmation,
)
from ditto.api_server import popi as lane
from ditto.api_server.contributor_identity import (
    ContributorProofRejected,
    finalized_owner,
)
from ditto.api_server.github_link import (
    GithubLinkClient,
    GithubProviderUnavailable,
    GithubResourceMissing,
)
from ditto.api_server.popi_contribution_github import (
    MergeEvidence,
    PullRequest,
    issue_is_open,
    read_merge_evidence,
    read_pull_request,
)
from ditto.chain import ChainClient, ChainError
from ditto.db.models import (
    PopiContribution,
    PopiContributionCheck,
    PopiContributionTask,
)
from ditto.db.queries.contributor_identity import (
    active_github_link,
    current_cla_signature,
    current_cla_version,
)

NOTES: Final[dict[str, str]] = {
    # Time will settle these.
    "not_merged": "The pull request is not merged yet.",
    "hold_open": "The hold after the merge has not ended yet.",
    # These block a receipt until something changes.
    "repo_not_allowed": "The repository is not on the allowlist.",
    "wrong_base": "The pull request was not merged into the default branch.",
    "author_is_staff": "The author is Ditto staff or a listed operator.",
    "no_github_link": (
        "The author has not linked this GitHub account to a hotkey. Run "
        "`ditto link-github`."
    ),
    "hotkey_owner_changed": (
        "The linked hotkey's owner on chain is not the coldkey in the link. Link again."
    ),
    "hotkey_has_no_owner": (
        "The linked hotkey has no owner on chain. Register it on chain first; "
        "linking again does not help."
    ),
    "payee_is_subnet_owner": "The linked hotkey belongs to the subnet owner.",
    "cla_not_published": (
        "No contributor agreement is published yet, so no contribution can "
        "qualify. Ditto has to publish one first."
    ),
    "cla_not_signed": (
        "The current contributor agreement is not signed. Run `ditto cla sign`."
    ),
    "reverted": "A later commit reverted the pull request.",
    "merge_not_on_default_branch": (
        "The merge commit is no longer on the default branch."
    ),
    "history_not_readable": (
        "The history since the merge is too long to check for reverts."
    ),
    # These ask a person to look.
    "no_ditto_review": (
        "Ditto's review did not clear the merged commit, so two people must approve."
    ),
    "later_commits_undid_part": (
        "Later commits undid at least a fifth of the change without saying they "
        "revert it."
    ),
    "later_changes_not_fully_compared": (
        "Some later changes to the same files could not be compared."
    ),
    "co_authors_not_all_identified": (
        "Some co-authors have no GitHub account in the commit record."
    ),
}
WAITING_CODES: Final = frozenset({"not_merged", "hold_open"})


def _now() -> datetime:
    return datetime.now(UTC)


def _canonical(value: Any) -> tuple[Any, str]:
    """The value as stored in JSONB, and the digest of its canonical form."""
    text = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return json.loads(text), hashlib.sha256(text.encode()).hexdigest()


def notes(codes: Sequence[str]) -> list[PopiContributionNote]:
    return [
        PopiContributionNote(code=code, message=NOTES.get(code, code)) for code in codes
    ]


def check_status(blockers: Sequence[str]) -> PopiContributionStatus:
    if not blockers:
        return "ready"
    return "waiting" if WAITING_CODES.issuperset(blockers) else "blocked"


def task_view(task: PopiContributionTask) -> PopiContributionTaskView:
    return PopiContributionTaskView(
        task_id=task.task_id,
        repo=task.repo,
        issue_number=task.issue_number,
        issue_url=f"https://github.com/{task.repo}/issues/{task.issue_number}",
        slug=task.slug,
        title=task.title,
        scope=task.scope,
        acceptance_evidence=task.acceptance_evidence,
        max_tier=task.max_tier,  # type: ignore[arg-type]
        task_digest=task.task_digest,
        published_at=task.published_at,
        closed_at=task.closed_at,
    )


def check_view(check: PopiContributionCheck) -> PopiContributionCheckView:
    hold_ends = check.evidence.get("hold_ends_at")
    return PopiContributionCheckView(
        check_id=check.check_id,
        checked_at=check.checked_at,
        status=check_status(check.blockers),
        blockers=notes(check.blockers),
        flags=notes(check.flags),
        merged_at=check.merged_at,
        hold_ends_at=datetime.fromisoformat(hold_ends) if hold_ends else None,
        merge_commit_sha=check.merge_commit_sha,
        merged_head_sha=check.merged_head_sha,
        ditto_approved=check.ditto_approved,
        reverted=check.reverted,
        hotkey=check.hotkey,
        coldkey=check.coldkey,
        evidence=check.evidence,
        evidence_sha256=check.evidence_sha256,
    )


def contribution_view(
    contribution: PopiContribution,
    task: PopiContributionTask,
    check: PopiContributionCheck | None,
) -> PopiContributionView:
    return PopiContributionView(
        contribution_id=contribution.contribution_id,
        task=task_view(task),
        repo=contribution.repo,
        pr_number=contribution.pr_number,
        pr_url=f"https://github.com/{contribution.repo}/pull/{contribution.pr_number}",
        github_user_id=contribution.github_user_id,
        github_login=contribution.github_login,
        pr_created_at=contribution.pr_created_at,
        registered_by=contribution.registered_by,
        registered_at=contribution.registered_at,
        latest_check=check_view(check) if check is not None else None,
    )


async def latest_checks(
    session: AsyncSession, contribution_ids: Sequence[UUID]
) -> dict[UUID, PopiContributionCheck]:
    if not contribution_ids:
        return {}
    rows = await session.scalars(
        select(PopiContributionCheck)
        .where(PopiContributionCheck.contribution_id.in_(contribution_ids))
        .distinct(PopiContributionCheck.contribution_id)
        .order_by(
            PopiContributionCheck.contribution_id,
            PopiContributionCheck.checked_at.desc(),
            PopiContributionCheck.check_id.desc(),
        )
    )
    return {row.contribution_id: row for row in rows}


async def list_tasks(
    session: AsyncSession, *, include_closed: bool, limit: int, offset: int
) -> PopiContributionTaskPage:
    where = [] if include_closed else [PopiContributionTask.closed_at.is_(None)]
    rows = await session.scalars(
        select(PopiContributionTask)
        .where(*where)
        .order_by(
            PopiContributionTask.published_at.desc(), PopiContributionTask.task_id
        )
        .limit(limit)
        .offset(offset)
    )
    count = await session.scalar(
        select(func.count()).select_from(PopiContributionTask).where(*where)
    )
    return PopiContributionTaskPage(
        items=[task_view(row) for row in rows],
        count=count or 0,
        limit=limit,
        offset=offset,
    )


async def list_contributions(
    session: AsyncSession, *, limit: int, offset: int
) -> PopiContributionPage:
    rows = (
        await session.execute(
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
    ).all()
    checks = await latest_checks(session, [c.contribution_id for c, _ in rows])
    count = await session.scalar(select(func.count()).select_from(PopiContribution))
    return PopiContributionPage(
        items=[contribution_view(c, t, checks.get(c.contribution_id)) for c, t in rows],
        count=count or 0,
        limit=limit,
        offset=offset,
    )


async def publish_task(
    maker: async_sessionmaker[AsyncSession],
    *,
    github: GithubLinkClient,
    body: PopiContributionTaskRequest,
    actor: str,
) -> PopiContributionTaskView:
    expected = contribution_task_confirmation(body.slug)
    if body.confirmation != expected:
        raise HTTPException(400, f"confirmation must match exact phrase: {expected!r}")
    async with maker() as session:
        values, _ = await lane.load_settings(session)
    if body.repo not in values.contribution_policy.target_repos:
        raise HTTPException(422, f"{body.repo} is not on the contribution allowlist")
    try:
        is_open = await issue_is_open(github, body.repo, body.issue_number)
    except GithubResourceMissing:
        is_open = False
    except GithubProviderUnavailable as exc:
        raise HTTPException(503, str(exc)) from exc
    if not is_open:
        raise HTTPException(
            422, f"{body.repo}#{body.issue_number} is not an open GitHub issue"
        )
    _, digest = _canonical(body.model_dump(exclude={"reason", "confirmation"}))
    task = PopiContributionTask(
        task_id=uuid4(),
        **body.model_dump(exclude={"reason", "confirmation"}),
        task_digest=digest,
        published_by=actor,
        publish_reason=body.reason,
        published_at=_now(),
    )
    try:
        async with maker() as session, session.begin():
            session.add(task)
            await session.flush()
            return task_view(task)
    except IntegrityError as exc:
        raise HTTPException(
            409, "this slug is taken, or the issue already has an open task"
        ) from exc


async def close_task(
    session: AsyncSession,
    *,
    task_id: UUID,
    body: PopiContributionTaskCloseRequest,
    actor: str,
) -> PopiContributionTaskView:
    """Stop accepting new pull requests. Ones opened before this still count."""
    task = await session.get(PopiContributionTask, task_id, with_for_update=True)
    if task is None:
        raise HTTPException(404, "contribution task not found")
    if task.closed_at is not None:
        raise HTTPException(409, "this contribution task is already closed")
    task.closed_at, task.closed_by, task.close_reason = _now(), actor, body.reason
    await session.flush()
    return task_view(task)


async def register_contribution(
    maker: async_sessionmaker[AsyncSession],
    *,
    github: GithubLinkClient,
    body: PopiContributionRegisterRequest,
    actor: str,
) -> PopiContributionView:
    """Record a pull request for a task that was published before it opened."""
    async with maker() as session:
        task = await session.get(PopiContributionTask, body.task_id)
    if task is None:
        raise HTTPException(404, "contribution task not found")
    pull = await _pull(github, task.repo, body.pr_number)
    if pull.created_at <= task.published_at:
        raise HTTPException(
            422, "the pull request was opened before the task was published"
        )
    if pull.author_is_bot:
        raise HTTPException(422, "the pull request's author is not a person")
    contribution = PopiContribution(
        contribution_id=uuid4(),
        task_id=task.task_id,
        repo=task.repo,
        pr_number=body.pr_number,
        github_user_id=pull.author_id,
        github_login=pull.author_login,
        pr_created_at=pull.created_at,
        registered_by=actor,
        registered_at=_now(),
    )
    try:
        async with maker() as session, session.begin():
            # The task may have closed while GitHub answered.
            current = await session.get(
                PopiContributionTask, task.task_id, with_for_update=True
            )
            assert current is not None  # Tasks are never deleted.
            if current.closed_at is not None and pull.created_at >= current.closed_at:
                raise HTTPException(
                    422, "the pull request was opened after the task closed"
                )
            session.add(contribution)
            await session.flush()
            return contribution_view(contribution, current, None)
    except IntegrityError as exc:
        raise HTTPException(409, "this pull request is already registered") from exc


async def _pull(github: GithubLinkClient, repo: str, number: int) -> PullRequest:
    try:
        return await read_pull_request(github, repo, number)
    except GithubResourceMissing as exc:
        raise HTTPException(404, f"{repo}#{number} is not a pull request") from exc
    except GithubProviderUnavailable as exc:
        raise HTTPException(503, str(exc)) from exc


@dataclass(frozen=True)
class _Payee:
    hotkey: str
    coldkey: str
    link_id: UUID


async def check_contribution(
    maker: async_sessionmaker[AsyncSession],
    *,
    github: GithubLinkClient,
    chain: ChainClient,
    netuid: int,
    contribution_id: UUID,
) -> PopiContributionView:
    """Read every fact again and append the result.

    A provider that cannot answer is a 503 and writes nothing, so an outage never
    becomes a recorded verdict.
    """
    async with maker() as session:
        contribution = await session.get(PopiContribution, contribution_id)
        if contribution is None:
            raise HTTPException(404, "contribution not found")
        task = await session.get(PopiContributionTask, contribution.task_id)
        assert task is not None
        values, _ = await lane.load_settings(session)
        link = await active_github_link(
            session, github_user_id=contribution.github_user_id
        )
        payee = (
            _Payee(link.hotkey, link.coldkey, link.link_id)
            if link is not None
            else None
        )
    policy = values.contribution_policy

    pull = await _pull(github, contribution.repo, contribution.pr_number)
    if pull.author_id != contribution.github_user_id:
        raise HTTPException(409, "GitHub now names a different author")
    merge: MergeEvidence | None = None
    if pull.merged_at is not None:
        try:
            merge = await read_merge_evidence(github, pull)
        except GithubProviderUnavailable as exc:
            raise HTTPException(503, str(exc)) from exc

    owner: str | None = None
    subnet_owner: str | None = None
    if payee is not None:
        try:
            block = await finalized_owner(chain, payee.hotkey)
            owner = block.coldkey
            subnet_owner = await chain.get_subnet_owner_coldkey(
                netuid, block.block_hash
            )
        except ContributorProofRejected:
            owner = None
        except ChainError:
            raise HTTPException(503, "finalized ownership unavailable; retry") from None

    async with maker() as session, session.begin():
        # The link may have changed while GitHub and the chain answered.
        link = await active_github_link(
            session, github_user_id=contribution.github_user_id
        )
        if (link.link_id if link else None) != (payee.link_id if payee else None):
            raise HTTPException(409, "the GitHub link changed during the check; retry")
        version = await current_cla_version(session)
        signature = (
            await current_cla_signature(
                session, netuid=netuid, hotkey=payee.hotkey, version=version
            )
            if payee is not None
            else None
        )
        now = _now()
        hold_ends = (
            pull.merged_at + timedelta(days=policy.hold_days)
            if pull.merged_at is not None
            else None
        )
        blockers = _blockers(
            policy=policy,
            pull=pull,
            merge=merge,
            hold_ends=hold_ends,
            now=now,
            linked=payee is not None,
            hotkey_has_owner=owner is not None,
            owner_matches=payee is not None and owner == payee.coldkey,
            is_subnet_owner=owner is not None and owner == subnet_owner,
            cla_published=version is not None,
            cla_signed=signature is not None,
        )
        flags = list(merge.flags) if merge is not None else []
        if merge is not None and not merge.ditto_approved:
            flags.insert(0, "no_ditto_review")
        evidence, digest = _canonical(
            {
                "repo": pull.repo,
                "pr_number": pull.number,
                "author_id": pull.author_id,
                "author_association": pull.author_association,
                "base_ref": pull.base_ref,
                "head_sha": pull.head_sha,
                "merged_at": pull.merged_at.isoformat() if pull.merged_at else None,
                "merge_commit_sha": pull.merge_commit_sha,
                "merged_by_id": pull.merged_by_id,
                "hold_ends_at": hold_ends.isoformat() if hold_ends else None,
                "ditto_review": merge.ditto_review if merge else None,
                "reverted_by": merge.reverted_by if merge else None,
                "undone_ratio": merge.undone_ratio if merge else None,
                "co_author_ids": list(merge.co_author_ids) if merge else [],
                "default_branch_sha": merge.default_branch_sha if merge else None,
                "task_digest": task.task_digest,
                "cla_version": version.version if version is not None else None,
            }
        )
        check = PopiContributionCheck(
            check_id=uuid4(),
            contribution_id=contribution_id,
            checked_at=now,
            merged_at=pull.merged_at,
            merge_commit_sha=pull.merge_commit_sha,
            merged_head_sha=pull.head_sha if pull.merged_at else None,
            ditto_approved=merge is not None and merge.ditto_approved,
            reverted=merge is not None and merge.reverted_by is not None,
            hotkey=payee.hotkey if payee else None,
            coldkey=payee.coldkey if payee else None,
            github_link_id=payee.link_id if payee else None,
            cla_signature_id=signature.signature_id if signature else None,
            blockers=blockers,
            flags=flags,
            evidence=evidence,
            evidence_sha256=digest,
        )
        session.add(check)
        await session.flush()
        return contribution_view(contribution, task, check)


def _blockers(
    *,
    policy: PopiContributionPolicy,
    pull: PullRequest,
    merge: MergeEvidence | None,
    hold_ends: datetime | None,
    now: datetime,
    linked: bool,
    hotkey_has_owner: bool,
    owner_matches: bool,
    is_subnet_owner: bool,
    cla_published: bool,
    cla_signed: bool,
) -> list[str]:
    staff = {*policy.staff_github_user_ids} | {
        operator.github_user_id for operator in policy.operators
    }
    found = {
        "repo_not_allowed": pull.repo not in policy.target_repos,
        "author_is_staff": pull.author_id in staff
        or pull.author_association in ("OWNER", "MEMBER"),
        "not_merged": merge is None,
        "wrong_base": pull.base_ref != pull.default_branch,
        "reverted": merge is not None and merge.reverted_by is not None,
        "merge_not_on_default_branch": merge is not None
        and merge.history_complete
        and not merge.on_default_branch,
        "history_not_readable": merge is not None and not merge.history_complete,
        "hold_open": hold_ends is not None and now < hold_ends,
        "no_github_link": not linked,
        "hotkey_has_no_owner": linked and not hotkey_has_owner,
        "hotkey_owner_changed": hotkey_has_owner and not owner_matches,
        "payee_is_subnet_owner": is_subnet_owner,
        "cla_not_published": not cla_published,
        "cla_not_signed": cla_published and linked and not cla_signed,
    }
    return [code for code, present in found.items() if present]
