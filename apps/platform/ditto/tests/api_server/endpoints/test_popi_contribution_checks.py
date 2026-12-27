"""Contribution tasks, registration and GitHub verification.

Real PostgreSQL, GitHub links and agreement signatures. GitHub's repository API
and the chain are faked.
"""

from __future__ import annotations

import base64
import hashlib
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import AsyncMock

import httpx
import pytest
from sqlalchemy import func, select, text, update

from ditto.api_server.github_link import (
    GithubLinkClient,
    GithubLinkConfig,
    GithubProviderUnavailable,
    GithubResourceMissing,
)
from ditto.api_server.popi_contribution_github import (
    DITTO_REVIEW_APP_ID,
    DITTO_REVIEW_USER_ID,
    ditto_review_verdict,
    labelled_revert,
)
from ditto.chain import ChainConnectionError, ExtrinsicNotFoundError
from ditto.db.models import PopiContributionCheck, PopiSettings
from ditto.tests.api_server.endpoints.test_admin_artifact_release_settings import (
    _HEADERS as _ADMIN_TOKEN,
)
from ditto.tests.api_server.endpoints.test_bounty_claims import ALICE, BOB, World
from ditto.tests.api_server.endpoints.test_contributor_cla import (
    publish as publish_cla,
)

REPO = "ditto-assistant/ditto-subnet"
BASE = f"/repos/{REPO}"
ADMIN = "/api/v1/admin/popi/contributions"
HEADERS = {**_ADMIN_TOKEN, "X-Admin-Actor": "operator-fixture@example.com"}
HEAD, MERGE, NOW_SHA = "a" * 40, "b" * 40, "c" * 40
COVERED = (
    "Ditto reviewed this pull request.\n\n"
    "File coverage: 3 fully reviewed, 1 reviewed briefly, 0 not reviewed."
)


def _iso(value: datetime) -> str:
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _review(state: str, body: str = "", *, sha: str = HEAD, **over: Any) -> dict:
    return {
        "id": over.get("id", 1),
        "user": {"id": over.get("user_id", DITTO_REVIEW_USER_ID)},
        "state": state,
        "body": body,
        "commit_id": sha,
        "submitted_at": over.get("at", "2026-12-20T00:00:00Z"),
    }


def _run(title: str = "No issues found", **over: Any) -> dict:
    return {
        "id": over.get("id", 1),
        "app": {"id": over.get("app_id", DITTO_REVIEW_APP_ID)},
        "name": "Ditto Review",
        "head_sha": over.get("sha", HEAD),
        "status": over.get("status", "completed"),
        "conclusion": over.get("conclusion", "success"),
        "output": {"title": title, "summary": over.get("summary", COVERED)},
    }


def _commit(sha: str, message: str, author: int | None = ALICE.user_id) -> dict:
    return {
        "sha": sha,
        "author": {"id": author} if author else None,
        "commit": {"message": message},
    }


class Repo:
    """A fake of the GitHub REST reads the checks make."""

    def __init__(self) -> None:
        self.created = datetime.now(UTC) + timedelta(minutes=1)
        self.merged: datetime | None = datetime.now(UTC) - timedelta(days=8)
        self.author = {"id": ALICE.user_id, "login": ALICE.login, "type": "User"}
        self.association = "CONTRIBUTOR"
        self.base_ref = "main"
        self.reviews = [_review("APPROVED")]
        self.checks: list[dict] = []
        self.commits = [_commit(HEAD, "fix: one")]
        self.files = [
            {
                "filename": "one.py",
                "status": "modified",
                "patch": "@@ -1 +1,2 @@\n-return broken\n"
                "+return repaired\n+log.info(1)",
            }
        ]
        self.later = [_commit(MERGE, "fix: one (#7)")]
        self.trees = {MERGE: {"one.py": "blob1"}, NOW_SHA: {"one.py": "blob1"}}
        self.blobs = {"blob1": "def f():\n  return repaired\n  log.info(1)\n"}
        self.issue: dict = {"state": "open"}
        self.down = False

    async def get(self, path: str, params: dict | None = None) -> Any:
        if self.down:
            raise GithubProviderUnavailable("GitHub could not answer; retry later")
        page = (params or {}).get("page", 1)

        def listed(rows: list) -> list:
            return rows[(page - 1) * 100 : page * 100]

        if path == f"{BASE}/pulls/7":
            return {
                "number": 7,
                "user": self.author,
                "author_association": self.association,
                "created_at": _iso(self.created),
                "merged": self.merged is not None,
                "merged_at": _iso(self.merged) if self.merged else None,
                "merge_commit_sha": MERGE,
                "merged_by": {"id": 6766068} if self.merged else None,
                "head": {"sha": HEAD},
                "base": {
                    "ref": self.base_ref,
                    "repo": {"full_name": REPO, "default_branch": "main"},
                },
            }
        if path == f"{BASE}/issues/1":
            return self.issue
        if path == f"{BASE}/pulls/7/reviews":
            return listed(self.reviews)
        if path == f"{BASE}/commits/{HEAD}/check-runs":
            return {"check_runs": listed(self.checks)}
        if path == f"{BASE}/pulls/7/commits":
            return listed(self.commits)
        if path == f"{BASE}/pulls/7/files":
            return listed(self.files)
        if path == f"{BASE}/commits/main":
            return {"sha": NOW_SHA}
        if path == f"{BASE}/commits":
            assert params and params["sha"] == NOW_SHA
            return listed(self.later)
        if path.startswith(f"{BASE}/git/trees/"):
            tree = self.trees[path.rsplit("/", 1)[1]]
            return {
                "truncated": False,
                "tree": [
                    {"path": p, "sha": s, "type": "blob"} for p, s in tree.items()
                ],
            }
        if path.startswith(f"{BASE}/git/blobs/"):
            content = self.blobs[path.rsplit("/", 1)[1]]
            return {"content": base64.b64encode(content.encode()).decode()}
        raise GithubResourceMissing(path)


class Fixture:
    def __init__(self, world: World, repo: Repo) -> None:
        self.world, self.repo, self.client = world, repo, world.client

    async def publish(self, **over: Any) -> httpx.Response:
        slug = over.get("slug", "fix-one")
        return await self.client.post(
            f"{ADMIN}/tasks",
            headers=HEADERS,
            json={
                "repo": REPO,
                "issue_number": 1,
                "slug": slug,
                "title": "Fix one",
                "scope": "Repair one.py.",
                "acceptance_evidence": "A regression test.",
                "max_tier": "T2",
                "reason": "Wanted by miners",
                "confirmation": f"PUBLISH CONTRIBUTION TASK {slug}",
                **over,
            },
        )

    async def register(self) -> httpx.Response:
        tasks = await self.client.get(f"{ADMIN}/tasks", headers=HEADERS)
        return await self.client.post(
            ADMIN,
            headers=HEADERS,
            json={"task_id": tasks.json()["items"][0]["task_id"], "pr_number": 7},
        )

    async def registered(self) -> str:
        assert (await self.publish()).status_code == 201
        response = await self.register()
        assert response.status_code == 201, response.text
        return response.json()["contribution_id"]

    async def check(self, contribution_id: str) -> dict:
        response = await self.client.post(
            f"{ADMIN}/{contribution_id}/check", headers=HEADERS
        )
        assert response.status_code == 200, response.text
        return response.json()["latest_check"]


@pytest.fixture
async def fx(app, client, session_maker) -> Fixture:
    world, repo = World(app, client, session_maker), Repo()
    app.state.github_link.public_json = repo.get
    app.state.chain.get_subnet_owner_coldkey = AsyncMock(return_value="subnet-owner")
    app.state.chain.get_recent_neurons = AsyncMock(return_value=[])
    return Fixture(world, repo)


async def _ready(fx: Fixture) -> str:
    fx.world.agreement = await publish_cla(fx.client)
    await fx.world.link(ALICE)
    return await fx.registered()


def codes(check: dict, key: str = "blockers") -> set[str]:
    return {note["code"] for note in check[key]}


async def test_a_verified_contribution_is_ready_and_pays_the_linked_keys(
    fx: Fixture,
) -> None:
    check = await fx.check(await _ready(fx))
    assert check["status"] == "ready"
    assert check["blockers"] == check["flags"] == []
    assert check["hotkey"] == ALICE.hotkey.ss58_address
    assert check["coldkey"] == ALICE.coldkey.ss58_address
    assert check["ditto_approved"] is True
    assert check["merge_commit_sha"] == MERGE
    listed = (await fx.client.get(ADMIN, headers=HEADERS)).json()
    assert listed["items"][0]["latest_check"]["check_id"] == check["check_id"]


async def test_no_published_agreement_is_a_clear_block(fx: Fixture) -> None:
    fx.world.agreement = None
    await fx.world.link(ALICE, sign_cla=False)
    check = await fx.check(await fx.registered())
    assert check["status"] == "blocked"
    assert codes(check) == {"cla_not_published"}
    assert "No contributor agreement is published" in check["blockers"][0]["message"]


async def test_an_unsigned_agreement_blocks(fx: Fixture) -> None:
    await publish_cla(fx.client)
    await fx.world.link(ALICE, sign_cla=False)
    assert codes(await fx.check(await fx.registered())) == {"cla_not_signed"}


async def test_an_unlinked_author_has_no_payee(fx: Fixture) -> None:
    await publish_cla(fx.client)
    check = await fx.check(await fx.registered())
    assert codes(check) == {"no_github_link"}
    assert check["hotkey"] is None and check["coldkey"] is None


async def test_the_hold_and_the_merge_only_need_time(fx: Fixture) -> None:
    contribution = await _ready(fx)
    fx.repo.merged = None
    check = await fx.check(contribution)
    assert (check["status"], codes(check)) == ("waiting", {"not_merged"})
    fx.repo.merged = datetime.now(UTC) - timedelta(days=6, hours=23)
    check = await fx.check(contribution)
    assert (check["status"], codes(check)) == ("waiting", {"hold_open"})


@pytest.mark.parametrize(
    ("change", "code"),
    [
        (lambda fx: setattr(fx.repo, "association", "MEMBER"), "author_is_staff"),
        (lambda fx: setattr(fx.repo, "base_ref", "release"), "wrong_base"),
        (lambda fx: fx.repo.later.clear(), "merge_not_on_default_branch"),
        (
            lambda fx: fx.repo.later.insert(
                0, _commit("d" * 40, f"undo\n\nThis reverts commit {MERGE}.")
            ),
            "reverted",
        ),
        (
            lambda fx: fx.world.owners.update(
                {ALICE.hotkey.ss58_address: BOB.coldkey.ss58_address}
            ),
            "hotkey_owner_changed",
        ),
        (
            lambda fx: setattr(
                fx.world.app.state.chain,
                "get_subnet_owner_coldkey",
                AsyncMock(return_value=ALICE.coldkey.ss58_address),
            ),
            "payee_is_subnet_owner",
        ),
    ],
)
async def test_each_rule_blocks_on_its_own(fx: Fixture, change: Any, code: str) -> None:
    contribution = await _ready(fx)
    change(fx)
    check = await fx.check(contribution)
    assert (check["status"], codes(check)) == ("blocked", {code})


async def test_listed_staff_and_operators_are_excluded(
    fx: Fixture, session_maker
) -> None:
    contribution = await _ready(fx)
    for policy in (
        {"staff_github_user_ids": [ALICE.user_id]},
        {"operators": [{"actor": "a@example.com", "github_user_id": ALICE.user_id}]},
        {"target_repos": ["ditto-assistant/other"]},
    ):
        async with session_maker() as session, session.begin():
            await session.execute(
                update(PopiSettings).values(contribution_policy=policy)
            )
        expected = "repo_not_allowed" if "target_repos" in policy else "author_is_staff"
        assert codes(await fx.check(contribution)) == {expected}


async def test_an_unlabelled_partial_revert_is_flagged_for_a_person(
    fx: Fixture,
) -> None:
    contribution = await _ready(fx)
    fx.repo.trees[NOW_SHA] = {"one.py": "blob2"}
    fx.repo.blobs["blob2"] = "def f():\n  return broken\n  log.info(1)\n"
    check = await fx.check(contribution)
    assert check["status"] == "ready"
    assert codes(check, "flags") == {"later_commits_undid_part"}
    assert check["evidence"]["undone_ratio"] == pytest.approx(2 / 3)

    # Later work around the change is not a revert, and neither is moving it.
    fx.repo.blobs["blob2"] = "import x\n  return repaired\n  log.info(1)\n"
    assert (await fx.check(contribution))["flags"] == []
    fx.repo.trees[NOW_SHA] = {"moved.py": "blob1"}
    assert (await fx.check(contribution))["flags"] == []
    fx.repo.trees[NOW_SHA] = {}
    assert codes(await fx.check(contribution), "flags") == {"later_commits_undid_part"}


@pytest.mark.parametrize("status", ["added", "removed"])
async def test_undoing_a_file_github_shows_no_diff_for_is_uncertain(
    fx: Fixture, status: str
) -> None:
    contribution = await _ready(fx)
    # Many shown lines, so the unknown file alone stays under the ratio.
    lines = [f"line number {i}" for i in range(20)]
    fx.repo.files = [
        {
            "filename": "one.py",
            "status": "added",
            "patch": "\n".join(f"+{line}" for line in lines),
        },
        {"filename": "big.bin", "status": status},
    ]
    kept, undone = {"one.py": "blob1"}, {"one.py": "blob1"}
    (kept if status == "added" else undone)["big.bin"] = "blob3"
    fx.repo.trees = {MERGE: kept, NOW_SHA: kept}
    assert (await fx.check(contribution))["flags"] == []
    fx.repo.trees[NOW_SHA] = undone
    check = await fx.check(contribution)
    assert codes(check, "flags") == {"later_changes_not_fully_compared"}


async def test_co_authors_are_recorded_by_account(fx: Fixture) -> None:
    contribution = await _ready(fx)
    fx.repo.commits = [
        _commit(
            HEAD,
            "fix\n\nCo-authored-by: B <55+bob@users.noreply.github.com>\n"
            "Co-Authored-By: Claude Code <noreply@anthropic.com>",
        ),
        _commit("e" * 40, "more", author=66),
    ]
    check = await fx.check(contribution)
    assert check["evidence"]["co_author_ids"] == [55, 66]
    assert check["flags"] == []
    fx.repo.commits.append(_commit("f" * 40, "x\n\nCo-authored-by: C <c@example.com>"))
    check = await fx.check(contribution)
    assert codes(check, "flags") == {"co_authors_not_all_identified"}
    assert "c@example.com" not in str(check)


async def test_missing_ditto_review_is_a_flag_not_a_block(fx: Fixture) -> None:
    contribution = await _ready(fx)
    fx.repo.reviews = []
    check = await fx.check(contribution)
    assert check["status"] == "ready" and check["ditto_approved"] is False
    assert codes(check, "flags") == {"no_ditto_review"}
    fx.repo.checks = [_run()]
    assert (await fx.check(contribution))["ditto_approved"] is True


async def test_an_outage_is_never_recorded(fx: Fixture, session_maker) -> None:
    contribution = await _ready(fx)
    url = f"{ADMIN}/{contribution}/check"
    fx.repo.down = True
    assert (await fx.client.post(url, headers=HEADERS)).status_code == 503
    fx.repo.down = False
    fx.world.app.state.chain.get_subnet_owner_coldkey = AsyncMock(
        side_effect=ChainConnectionError("down")
    )
    assert (await fx.client.post(url, headers=HEADERS)).status_code == 503
    async with session_maker() as session:
        count = await session.scalar(
            select(func.count()).select_from(PopiContributionCheck)
        )
    assert count == 0


async def test_only_work_opened_after_a_published_task_counts(fx: Fixture) -> None:
    assert (await fx.publish()).status_code == 201
    fx.repo.created = datetime.now(UTC) - timedelta(days=1)
    refused = await fx.register()
    assert refused.status_code == 422
    assert "before the task was published" in refused.text

    fx.repo.created = datetime.now(UTC) + timedelta(minutes=1)
    fx.repo.author["type"] = "Bot"
    assert (await fx.register()).status_code == 422
    fx.repo.author["type"] = "User"
    assert (await fx.register()).status_code == 201
    assert (await fx.register()).status_code == 409


async def test_a_closed_task_takes_no_later_work(fx: Fixture) -> None:
    task = (await fx.publish()).json()
    url = f"{ADMIN}/tasks/{task['task_id']}/close"
    body = {"reason": "No longer wanted"}
    assert (await fx.client.post(url, headers=HEADERS, json=body)).status_code == 200
    assert (await fx.client.post(url, headers=HEADERS, json=body)).status_code == 409
    refused = await fx.register()
    assert refused.status_code == 422 and "after the task closed" in refused.text


async def test_a_task_that_closes_while_github_answers_takes_no_later_work(
    fx: Fixture,
) -> None:
    task = (await fx.publish()).json()
    read = fx.repo.get

    async def close_then_read(path: str, params: dict | None = None) -> Any:
        closed = await fx.client.post(
            f"{ADMIN}/tasks/{task['task_id']}/close",
            headers=HEADERS,
            json={"reason": "No longer wanted"},
        )
        assert closed.status_code == 200
        return await read(path, params)

    fx.world.app.state.github_link.public_json = close_then_read
    refused = await fx.register()
    assert refused.status_code == 422 and "after the task closed" in refused.text


async def test_a_hotkey_without_an_owner_is_not_called_a_changed_owner(
    fx: Fixture,
) -> None:
    contribution = await _ready(fx)
    fx.world.app.state.chain.get_coldkey_for_hotkey = AsyncMock(
        side_effect=ExtrinsicNotFoundError("no Owner entry")
    )
    check = await fx.check(contribution)
    assert codes(check) == {"hotkey_has_no_owner"}
    assert "linking again does not help" in check["blockers"][0]["message"]


async def test_publishing_is_guarded(fx: Fixture) -> None:
    assert (await fx.publish(confirmation="yes")).status_code == 400
    assert (await fx.publish(repo="ditto-assistant/other")).status_code == 422
    fx.repo.issue = {"state": "open", "pull_request": {}}
    assert (await fx.publish()).status_code == 422
    fx.repo.issue = {"state": "closed"}
    assert (await fx.publish()).status_code == 422
    fx.repo.issue = {"state": "open"}
    assert (await fx.publish(repo="Ditto-Assistant/Ditto-Subnet")).status_code == 201
    assert (await fx.publish(slug="again")).status_code == 409


async def test_writes_need_a_signed_in_operator(fx: Fixture) -> None:
    forged = {**HEADERS, "X-Backroom-Operator-Proof": "1700000000:" + "00" * 32}
    response = await fx.client.post(f"{ADMIN}/tasks", headers=forged, json={})
    assert response.status_code == 403
    assert (await fx.client.get(ADMIN)).status_code == 401


async def test_checks_are_append_only(fx: Fixture, session_maker) -> None:
    await fx.check(await _ready(fx))
    for statement in (
        "UPDATE popi_contribution_checks SET ditto_approved = true",
        "DELETE FROM popi_contribution_checks",
    ):
        with pytest.raises(Exception, match="append-only"):
            async with session_maker() as session, session.begin():
                await session.execute(text(statement))


SUMMARY = "### Ditto Review\n**No blocking issues** · 1 non-blocking suggestion"


@pytest.mark.parametrize(
    ("reviews", "checks", "expected"),
    [
        ([_review("APPROVED")], [], (True, "approved")),
        ([_review("APPROVED", sha="9" * 40)], [], (False, "no_review")),
        ([_review("APPROVED", user_id=1)], [], (False, "no_review")),
        ([_review("DISMISSED")], [_run()], (False, "dismissed")),
        (
            [
                _review("APPROVED"),
                _review("CHANGES_REQUESTED", id=2, at="2026-12-21T00:00:00Z"),
            ],
            [_run()],
            (False, "changes_requested"),
        ),
        ([], [_run()], (True, "check_without_findings")),
        ([], [_run(app_id=15368)], (False, "no_review")),
        ([], [_run(sha="9" * 40)], (False, "no_review")),
        ([], [_run(conclusion="neutral")], (False, "review_not_successful")),
        ([], [_run(conclusion="skipped")], (False, "review_not_successful")),
        (
            [],
            [_run(), _run(id=2, status="in_progress", conclusion=None)],
            (False, "review_not_successful"),
        ),
        ([], [_run(summary="Done.")], (False, "review_incomplete")),
        (
            [],
            [_run(summary=COVERED.replace("0 not", "2 not"))],
            (False, "review_incomplete"),
        ),
        ([], [_run("1 finding")], (False, "review_has_findings")),
        (
            [_review("COMMENTED", SUMMARY)],
            [_run("1 finding")],
            (True, "check_with_minor_findings"),
        ),
        (
            [_review("COMMENTED", SUMMARY, user_id=1)],
            [_run("1 finding")],
            (False, "review_has_findings"),
        ),
        (
            [_review("COMMENTED", "### Ditto Review\n**1 blocking issue**")],
            [_run("1 finding")],
            (False, "review_has_findings"),
        ),
    ],
)
def test_ditto_review_rule(
    reviews: list[dict], checks: list[dict], expected: tuple[bool, str]
) -> None:
    assert ditto_review_verdict(HEAD, reviews, checks) == expected


@pytest.mark.parametrize(
    ("message", "reverted"),
    [
        (f"x\n\nThis reverts commit {MERGE[:12]}.", True),
        ('Revert "fix: one (#7)" (#9)', True),
        (f"undo\n\nReverts {REPO}#7", True),
        ("fix: revert #7", True),
        ("revert(api): one (#7) broke builds", True),
        ("fix: two (#70)", False),
        ('Revert "fix: other (#70)" (#71)', False),
        ("x\n\nThis reverts commit " + "9" * 40, False),
        ("feat: follow up to #7", False),
    ],
)
def test_labelled_reverts(message: str, reverted: bool) -> None:
    commits = [_commit(MERGE, "revert the bad thing (#7)"), _commit("d" * 40, message)]
    found = labelled_revert(commits, repo=REPO, number=7, merge_sha=MERGE)
    assert (found is not None) is reverted


async def test_public_reads_separate_missing_from_unavailable() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["authorization"].startswith("Basic ")
        return {
            "/ok": httpx.Response(200, json={"ok": True}),
            "/gone": httpx.Response(404),
            "/moved": httpx.Response(301, headers={"location": "https://x.test"}),
            "/limited": httpx.Response(403, text="secret detail"),
            "/bad": httpx.Response(200, text="<html>"),
        }[request.url.path]

    client = GithubLinkClient(
        GithubLinkConfig(client_id="id", client_secret="shh"),
        transport=httpx.MockTransport(handler),
    )
    assert await client.public_json("/ok") == {"ok": True}
    with pytest.raises(GithubResourceMissing):
        await client.public_json("/gone")
    for path in ("/moved", "/limited", "/bad"):
        with pytest.raises(GithubProviderUnavailable) as caught:
            await client.public_json(path)
        assert "secret" not in str(caught.value)
    with pytest.raises(GithubProviderUnavailable):
        await GithubLinkClient(GithubLinkConfig()).public_json("/ok")
    await client.aclose()


def test_the_task_digest_covers_its_terms() -> None:
    from ditto.api_server.popi_contributions import _canonical

    value, digest = _canonical({"b": 1, "a": "x"})
    assert value == {"a": "x", "b": 1}
    assert digest == hashlib.sha256(b'{"a":"x","b":1}').hexdigest()
