"""What GitHub says about one pull request, for merged-contribution PoPI.

Every fact comes from GitHub's API. Nothing here reads an operator's word for a
merge, an author, a review or a revert, and an answer that cannot be read in
full is reported as such instead of being assumed to be good.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Final

from ditto.api_server.github_link import (
    GithubLinkClient,
    GithubProviderUnavailable,
    GithubResourceMissing,
)

# The ditto-code GitHub App. The ids are what identify it: anyone can post a
# check called "Ditto Review" from another app or pick a similar login.
DITTO_REVIEW_APP_ID: Final = 3_889_634
DITTO_REVIEW_USER_ID: Final = 288_481_362
DITTO_REVIEW_CHECK: Final = "Ditto Review"

_PAGE: Final = 100
_MAX_PAGES: Final = 50
_MAX_CHANGED_BLOBS: Final = 60
_BLOB_CONCURRENCY: Final = 6
# A line shorter than this (a brace, ``else:``) says nothing about a revert.
_MIN_LINE: Final = 6
# Share of the pull request's lines that later commits may undo unremarked.
_UNDONE_FLAG_RATIO: Final = 0.2

_VERDICT_STATES: Final = frozenset({"APPROVED", "CHANGES_REQUESTED", "DISMISSED"})
_NOREPLY_ID = re.compile(r"^(\d+)\+[^@]+@users\.noreply\.github\.com$", re.I)
_CO_AUTHOR = re.compile(r"^co-authored-by:.*<([^<>\s]+)>\s*$", re.I | re.M)
_COVERAGE = re.compile(
    r"^File coverage: (\d+) fully reviewed, (\d+) reviewed briefly, "
    r"(\d+) not reviewed\.",
    re.M,
)


@dataclass(frozen=True)
class PullRequest:
    repo: str
    number: int
    author_id: int
    author_login: str
    author_is_bot: bool
    author_association: str
    created_at: datetime
    base_ref: str
    default_branch: str
    head_sha: str
    merged_at: datetime | None
    merge_commit_sha: str | None
    merged_by_id: int | None


@dataclass(frozen=True)
class MergeEvidence:
    """Read after a merge. ``flags`` ask a person to look; they block nothing."""

    ditto_approved: bool
    ditto_review: str
    on_default_branch: bool
    history_complete: bool
    reverted_by: str | None
    undone_ratio: float | None
    co_author_ids: tuple[int, ...]
    default_branch_sha: str
    flags: tuple[str, ...]


def _time(value: Any) -> datetime:
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        raise ValueError("timestamp without a zone")
    return parsed


async def _pages(
    github: GithubLinkClient,
    path: str,
    params: dict[str, str | int] | None = None,
    *,
    key: str | None = None,
) -> tuple[list[dict[str, Any]], bool]:
    """Every row of a paged list, and whether the list was read to its end."""
    rows: list[dict[str, Any]] = []
    for page in range(1, _MAX_PAGES + 1):
        body = await github.public_json(
            path, {**(params or {}), "per_page": _PAGE, "page": page}
        )
        batch = body[key] if key is not None else body
        if not isinstance(batch, list):
            raise ValueError("expected a list")
        rows.extend(batch)
        if len(batch) < _PAGE:
            return rows, True
    return rows, False


async def read_pull_request(
    github: GithubLinkClient, repo: str, number: int
) -> PullRequest:
    """The pull request's identity and merge state."""
    try:
        pull = await github.public_json(f"/repos/{repo}/pulls/{number}")
        merged = pull["merged"] is True
        if pull["base"]["repo"]["full_name"].lower() != repo.lower():
            # GitHub follows a renamed repository; the allowlist must not.
            raise GithubResourceMissing(repo)
        return PullRequest(
            repo=repo,
            number=int(pull["number"]),
            author_id=int(pull["user"]["id"]),
            author_login=str(pull["user"]["login"]),
            author_is_bot=pull["user"]["type"] != "User",
            author_association=str(pull["author_association"]),
            created_at=_time(pull["created_at"]),
            base_ref=str(pull["base"]["ref"]),
            default_branch=str(pull["base"]["repo"]["default_branch"]),
            head_sha=str(pull["head"]["sha"]),
            merged_at=_time(pull["merged_at"]) if merged else None,
            merge_commit_sha=str(pull["merge_commit_sha"]) if merged else None,
            merged_by_id=int(pull["merged_by"]["id"])
            if merged and pull["merged_by"]
            else None,
        )
    except (KeyError, TypeError, ValueError):
        raise GithubProviderUnavailable(
            "GitHub returned an unreadable pull request; retry later"
        ) from None


async def issue_is_open(github: GithubLinkClient, repo: str, number: int) -> bool:
    """Whether the number is an open issue, and not a pull request."""
    issue = await github.public_json(f"/repos/{repo}/issues/{number}")
    return (
        isinstance(issue, dict)
        and issue.get("state") == "open"
        and "pull_request" not in issue
    )


def ditto_review_verdict(
    head_sha: str,
    reviews: Iterable[dict[str, Any]],
    checks: Iterable[dict[str, Any]],
) -> tuple[bool, str]:
    """Whether Ditto's review cleared exactly this commit, and why.

    Ditto approves pull requests from this repository. On a fork it may post only
    its check. The check also succeeds when there are findings, and does not say
    how severe they are, so a check with findings counts only beside Ditto's own
    summary of the same commit saying that none of them blocks.
    """
    mine = [
        review
        for review in reviews
        if review["user"]
        and review["user"]["id"] == DITTO_REVIEW_USER_ID
        and review["commit_id"] == head_sha
    ]
    verdicts = [review for review in mine if review["state"] in _VERDICT_STATES]
    if verdicts:
        latest = max(verdicts, key=lambda r: (_time(r["submitted_at"]), r["id"]))
        if latest["state"] == "APPROVED":
            return True, "approved"
        return False, latest["state"].lower()

    runs = [
        run
        for run in checks
        if run["app"]
        and run["app"]["id"] == DITTO_REVIEW_APP_ID
        and run["name"] == DITTO_REVIEW_CHECK
        and run["head_sha"] == head_sha
    ]
    if not runs:
        return False, "no_review"
    # The highest id is the newest run, including one still in progress.
    run = max(runs, key=lambda r: r["id"])
    if run["status"] != "completed" or run["conclusion"] != "success":
        return False, "review_not_successful"
    output = run["output"]
    coverage = _COVERAGE.search(output["summary"] or "")
    if (
        coverage is None
        or int(coverage[3]) > 0
        or int(coverage[1]) + int(coverage[2]) == 0
    ):
        return False, "review_incomplete"
    if output["title"] == "No issues found":
        return True, "check_without_findings"
    summaries = [
        review
        for review in mine
        if (review["body"] or "").startswith("### Ditto Review\n")
    ]
    if summaries:
        latest = max(summaries, key=lambda r: (_time(r["submitted_at"]), r["id"]))
        if latest["body"].split("\n", 2)[1].startswith("**No blocking issues**"):
            return True, "check_with_minor_findings"
    return False, "review_has_findings"


def labelled_revert(
    commits: Iterable[dict[str, Any]], *, repo: str, number: int, merge_sha: str
) -> str | None:
    """The first later commit whose message says it reverts this pull request."""
    by_number = re.compile(
        rf"\breverts?:?\s+(?:{re.escape(repo)})?#{number}\b"
        rf"|\A\s*(?:\w+(?:\([^)]*\))?!?:\s*)?revert\b[^\n]*#{number}\b",
        re.I,
    )
    for commit in commits:
        if commit["sha"] == merge_sha:
            continue
        message = commit["commit"]["message"]
        shas = re.findall(r"\breverts?\s+commit\s+([0-9a-f]{7,40})\b", message, re.I)
        if by_number.search(message) or any(
            merge_sha.startswith(sha.lower()) for sha in shas
        ):
            return str(commit["sha"])
    return None


def _co_authors(
    commits: Iterable[dict[str, Any]],
    merge_commits: Iterable[dict[str, Any]],
    author_id: int,
) -> tuple[tuple[int, ...], bool]:
    """GitHub ids of everyone else credited, and whether anyone has no id.

    A merge commit's own author can be whoever pressed merge, so only its
    trailers count.
    """
    ids: set[int] = set()
    unidentified = False
    commits = list(commits)
    for commit in commits:
        author = commit["author"]
        if author and author.get("id"):
            ids.add(int(author["id"]))
        else:
            unidentified = True
    for commit in [*commits, *merge_commits]:
        for email in _CO_AUTHOR.findall(commit["commit"]["message"]):
            match = _NOREPLY_ID.match(email)
            if match:
                ids.add(int(match[1]))
            elif email.split("@")[0].lower() not in ("noreply", "no-reply"):
                # A tool's "noreply" trailer is not a person.
                unidentified = True
    ids.discard(author_id)
    return tuple(sorted(ids)), unidentified


def _patch_lines(patch: str) -> tuple[set[str], set[str]]:
    added: set[str] = set()
    removed: set[str] = set()
    for line in patch.splitlines():
        text = line[1:].strip()
        if len(text) < _MIN_LINE:
            continue
        if line.startswith("+"):
            added.add(text)
        elif line.startswith("-"):
            removed.add(text)
    # A moved or re-indented line is on both sides and proves nothing.
    return added - removed, removed - added


async def _tree(github: GithubLinkClient, repo: str, sha: str) -> dict[str, str] | None:
    body = await github.public_json(f"/repos/{repo}/git/trees/{sha}", {"recursive": 1})
    if body["truncated"]:
        return None
    return {row["path"]: row["sha"] for row in body["tree"] if row["type"] == "blob"}


async def _undone_ratio(
    github: GithubLinkClient,
    repo: str,
    *,
    files: list[dict[str, Any]],
    merge_sha: str,
    now_sha: str,
) -> tuple[float | None, bool]:
    """How much of the pull request later commits undid, and if that is certain.

    This finds a manual or partial revert that no commit message mentions.
    """
    merged, current = (
        await _tree(github, repo, merge_sha),
        await _tree(github, repo, now_sha),
    )
    if merged is None or current is None:
        return None, False
    certain = True
    current_blobs = set(current.values())
    total = undone = 0
    changed: list[tuple[set[str], set[str], str, str]] = []
    for file in files:
        path, patch = file["filename"], file.get("patch")
        if patch is None:
            # Binary or too large for GitHub to show: compare the whole file.
            added, removed = set[str](), set[str]()
            weight = 1
        else:
            added, removed = _patch_lines(patch)
            weight = len(added) + len(removed)
        total += weight
        if file["status"] == "removed":
            if path in current:
                undone += weight
                certain = certain and patch is not None
            continue
        before, after = merged.get(path), current.get(path)
        if before is None or before == after or before in current_blobs:
            continue
        # Without a patch the file's size is unknown, so its weight of one cannot
        # stand for how much of the pull request it was.
        if patch is None:
            certain = False
            undone += weight if after is None else 0
        elif after is None:
            undone += weight
        else:
            changed.append((added, removed, before, after))
    if len(changed) > _MAX_CHANGED_BLOBS:
        return None, False

    limit = asyncio.Semaphore(_BLOB_CONCURRENCY)

    async def lines(sha: str) -> set[str]:
        async with limit:
            blob = await github.public_json(f"/repos/{repo}/git/blobs/{sha}")
        content = base64.b64decode(blob["content"]).decode("utf-8", "replace")
        return {line.strip() for line in content.splitlines()}

    contents = await asyncio.gather(
        *(lines(sha) for _, _, before, after in changed for sha in (before, after))
    )
    for index, (added, removed, _, _) in enumerate(changed):
        before_lines, after_lines = contents[2 * index], contents[2 * index + 1]
        undone += len((added & before_lines) - after_lines)
        undone += len((removed & after_lines) - before_lines)
    return (undone / total if total else 0.0), certain


async def read_merge_evidence(
    github: GithubLinkClient, pull: PullRequest
) -> MergeEvidence:
    """Everything a merged pull request needs beyond its own record."""
    assert pull.merged_at is not None and pull.merge_commit_sha is not None
    base = f"/repos/{pull.repo}"
    try:
        head = await github.public_json(f"{base}/commits/{pull.default_branch}")
        now_sha = str(head["sha"])
        reviews, reviews_complete = await _pages(
            github, f"{base}/pulls/{pull.number}/reviews"
        )
        checks, checks_complete = await _pages(
            github,
            f"{base}/commits/{pull.head_sha}/check-runs",
            {"check_name": DITTO_REVIEW_CHECK, "filter": "all"},
            key="check_runs",
        )
        commits, commits_complete = await _pages(
            github, f"{base}/pulls/{pull.number}/commits"
        )
        files, files_complete = await _pages(
            github, f"{base}/pulls/{pull.number}/files"
        )
        # The merge commit carries the merge time, so it is in this list exactly
        # when the default branch still contains it.
        later, history_complete = await _pages(
            github,
            f"{base}/commits",
            {
                "sha": now_sha,
                "since": (pull.merged_at - timedelta(minutes=5)).isoformat(),
            },
        )
        merge_commits = [c for c in later if c["sha"] == pull.merge_commit_sha]
        if reviews_complete and checks_complete:
            approved, review = ditto_review_verdict(pull.head_sha, reviews, checks)
        else:
            approved, review = False, "review_unreadable"
        co_authors, unidentified = _co_authors(commits, merge_commits, pull.author_id)
        undone, certain = await _undone_ratio(
            github,
            pull.repo,
            files=files,
            merge_sha=pull.merge_commit_sha,
            now_sha=now_sha,
        )
        flags = []
        # GitHub lists at most 250 commits and 3000 files of a pull request.
        if unidentified or not commits_complete or len(commits) >= 250:
            flags.append("co_authors_not_all_identified")
        if undone is not None and undone >= _UNDONE_FLAG_RATIO:
            flags.append("later_commits_undid_part")
        if undone is None or not certain or not files_complete or len(files) >= 3000:
            flags.append("later_changes_not_fully_compared")
        return MergeEvidence(
            ditto_approved=approved,
            ditto_review=review,
            on_default_branch=bool(merge_commits),
            history_complete=history_complete,
            reverted_by=labelled_revert(
                later,
                repo=pull.repo,
                number=pull.number,
                merge_sha=pull.merge_commit_sha,
            ),
            undone_ratio=undone,
            co_author_ids=co_authors,
            default_branch_sha=now_sha,
            flags=tuple(flags),
        )
    except GithubResourceMissing:
        raise GithubProviderUnavailable(
            "GitHub no longer has part of this pull request's record; retry later"
        ) from None
    except (KeyError, TypeError, ValueError, AttributeError, binascii.Error):
        raise GithubProviderUnavailable(
            "GitHub returned an unreadable record; retry later"
        ) from None
