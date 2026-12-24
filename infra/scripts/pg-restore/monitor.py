#!/usr/bin/env python3
"""Tell a person when Platform backups, restore drills or backup keys need work.

Reads the results of the backup-check and restore-drill runs and the reviewed key
expiry file. It holds no backup credential. While anything is wrong it keeps one
public issue open and assigned to the owner; the issue says only that the check
failed. The reason goes to the private operations Slack channel.

Anything it cannot read counts as a failure.
"""

import json
import os
import re
import sys
import urllib.request
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

REPOSITORY = "ditto-assistant/ditto-subnet"
OWNER = "Peyton-Spencer"
BOT = "github-actions[bot]"
RUNS = "actions/workflows/platform-pg-restore-drill.yml/runs?branch=main&per_page=100"
# Must equal the two `run-name` values of that workflow.
CHECK_TITLE = "Platform PostgreSQL backup check"
DRILL_TITLE = "Platform PostgreSQL restore drill"

# The check runs every 6 hours; two missed runs are tolerated, three are not.
CHECK_LIMIT = timedelta(hours=20)
DRILL_LIMIT = timedelta(days=10)
KEY_NAMES = ["backup reader", "backup writer"]
KEY_MAX_DAYS = 366
KEY_NOTICE_DAYS = (45, 14, 7, 0)

ISSUE_TITLE = "Platform database backup check failed"
MARKER = re.compile(
    r"<!-- platform-pg-backup-alert notified=(\S+)( private=pending)? -->"
)
BODY = (
    "The scheduled Platform database backup check failed or needs attention.\n\n"
    "Details are not public. Operators: see the operations Slack channel, "
    "`get_database_backup_status` in Backroom, and "
    "`infra/docs/platform-postgres-backup-restore.md`.\n\n"
    "This issue closes itself when the check passes again.\n\n"
    "<!-- platform-pg-backup-alert notified={} -->\n"
)


def issue_body(notified, *, delivered=True):
    """`private=pending` marks a notice the private channel has not accepted."""
    return BODY.format(notified + ("" if delivered else " private=pending"))


@dataclass(frozen=True)
class Problem:
    detail: str  # private: Slack only
    since: datetime | None = None  # when it began, if known
    remind: timedelta | None = timedelta(days=7)


def instant(value):
    result = datetime.fromisoformat(value)
    if result.tzinfo is None:
        raise ValueError("timestamp has no timezone")
    return result


def run_problems(runs, now):
    """Judge the backup check and the restore drill from their own runs."""
    problems = []
    for title, limit, what in (
        (CHECK_TITLE, CHECK_LIMIT, "backup check"),
        (DRILL_TITLE, DRILL_LIMIT, "restore drill"),
    ):
        rows = sorted(
            (
                (instant(run["run_started_at"]), run["conclusion"])
                for run in runs
                if run["display_title"] == title
                and run["head_branch"] == "main"
                and run["event"] in ("schedule", "workflow_dispatch")
                and run["status"] == "completed"
            ),
            reverse=True,
        )
        failures = []
        passed = None
        for started, conclusion in rows:
            if conclusion == "success":
                passed = started
                break
            failures.append(started)
        if failures:
            problems.append(
                Problem(f"The latest {what} did not pass.", since=failures[-1])
            )
        if passed is None and not failures:
            problems.append(Problem(f"No {what} has run.", remind=timedelta(days=1)))
        elif passed is not None and now - passed > limit:
            problems.append(
                Problem(f"No {what} has passed recently.", since=passed + limit)
            )
    return problems


def key_problems(document, now):
    keys = document["keys"]
    if sorted(key["name"] for key in keys) != KEY_NAMES:
        raise ValueError("key expiry file does not list exactly the backup keys")
    problems = []
    for key in keys:
        created = date.fromisoformat(key["created"])
        expires = date.fromisoformat(key["expires"])
        if not 0 < (expires - created).days <= KEY_MAX_DAYS:
            raise ValueError("key lifetime is not plausible")
        # The start of the expiry day, so a warning is never late.
        end = datetime(expires.year, expires.month, expires.day, tzinfo=UTC)
        crossed = [
            end - timedelta(days=days)
            for days in KEY_NOTICE_DAYS
            if end - timedelta(days=days) <= now
        ]
        if not crossed:
            continue
        left = (end - now).days
        problems.append(
            Problem(
                f"The {key['name']} key has expired."
                if now >= end
                else f"The {key['name']} key expires in {left} days.",
                since=max(crossed),
                # Repeat at each stage only; weekly once it has expired.
                remind=timedelta(days=7) if now >= end else None,
            )
        )
    return problems


def evaluate(read_runs, read_keys, now):
    """Every problem found. A source that cannot be read is itself a problem."""
    problems = []
    for what, find in (
        ("backup and drill results", lambda: run_problems(read_runs(), now)),
        ("key expiry file", lambda: key_problems(read_keys(), now)),
    ):
        try:
            problems += find()
        except Exception as error:
            problems.append(
                Problem(
                    f"The monitor could not read the {what} ({type(error).__name__}).",
                    remind=timedelta(days=1),
                )
            )
    return problems


def due(problems, notified, now):
    """Is there news since the last notification, or is a reminder due?"""
    return any(
        (problem.since is not None and problem.since > notified)
        or (problem.remind is not None and now - notified >= problem.remind)
        for problem in problems
    )


class GitHub:
    def __init__(self, token):
        self.token = token

    def __call__(self, method, path, body=None):
        request = urllib.request.Request(
            f"https://api.github.com/repos/{REPOSITORY}/{path}",
            method=method,
            data=None if body is None else json.dumps(body).encode(),
            headers={
                "Accept": "application/vnd.github+json",
                "Authorization": f"Bearer {self.token}",
                "X-GitHub-Api-Version": "2022-11-28",
            },
        )
        with urllib.request.urlopen(request, timeout=30) as response:
            return json.load(response)


def read_runs(api):
    runs = []
    for page in range(1, 4):
        rows = api("GET", f"{RUNS}&page={page}")["workflow_runs"]
        runs += rows
        if len(rows) < 100:
            break
    return runs


def open_alerts(api):
    """Our open issues, oldest first. Only the bot's own count: this is public."""
    rows = []
    for page in range(1, 11):
        found = api(
            "GET",
            "issues?state=open&creator=github-actions%5Bbot%5D"
            f"&sort=created&direction=asc&per_page=100&page={page}",
        )
        rows += found
        if len(found) < 100:
            break
    return [
        row
        for row in rows
        if row["user"]["login"] == BOT
        and row["title"] == ISSUE_TITLE
        and "pull_request" not in row
        and MARKER.search(row["body"] or "")
    ]


def notified_at(issue):
    try:
        return instant(MARKER.search(issue["body"]).group(1))
    except ValueError:
        return instant(issue["created_at"])


def slack(webhook, text):
    if not webhook:
        print("::warning::The private alert channel is not configured")
        return True
    request = urllib.request.Request(
        webhook,
        data=json.dumps({"text": text}).encode(),
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=15):
            return True
    except Exception:
        # The error can carry the webhook URL.
        print("::error::The private alert channel did not accept the message")
        return False


def report(problems, api, send, now):
    """Make the issue and Slack match `problems`. Return False on a lost alert."""
    issues = open_alerts(api)
    stamp = now.isoformat(timespec="seconds")

    if not problems:
        for issue in issues:
            path = f"issues/{issue['number']}"
            api("POST", f"{path}/comments", {"body": "The backup check passes again."})
            api("PATCH", path, {"state": "closed", "state_reason": "completed"})
        if issues:
            # Best effort. The closed issue already says so, and failing this run
            # would open a new alert for healthy backups.
            send("Platform database backups: recovered. All checks pass.")
        return True

    text = "Platform database backups need attention:\n" + "\n".join(
        f"- {problem.detail}" for problem in problems
    )
    if not issues:
        # Slack first, but its failure never stops the issue.
        sent = send(text)
        issue = api(
            "POST",
            "issues",
            {
                "title": ISSUE_TITLE,
                "body": issue_body(stamp, delivered=sent),
                "assignees": [OWNER],
            },
        )
        # GitHub drops an assignee it does not accept without an error.
        return sent and OWNER in [user["login"] for user in issue["assignees"]]

    issue, *duplicates = issues
    path = f"issues/{issue['number']}"
    for extra in duplicates:
        api("PATCH", f"issues/{extra['number']}", {"state": "closed"})
    if not due(problems, notified_at(issue), now):
        notified, pending = MARKER.search(issue["body"]).groups()
        if not pending:
            return True
        # The owner has the issue but not the reason. Retry only the private
        # message, on every run, without another public comment.
        sent = send(text)
        if sent:
            api("PATCH", path, {"body": issue_body(notified)})
        return sent
    sent = send(text)
    api(
        "POST",
        f"{path}/comments",
        {"body": f"@{OWNER} The backup check still needs attention."},
    )
    updated = api(
        "PATCH",
        path,
        {"body": issue_body(stamp, delivered=sent), "assignees": [OWNER]},
    )
    return sent and OWNER in [user["login"] for user in updated["assignees"]]


def main():
    api = GitHub(os.environ["GH_TOKEN"])
    webhook = os.environ.get("SLACK_OPS_WEBHOOK_URL", "").strip()
    keys = Path(__file__).with_name("key-expiry.json")
    now = datetime.now(UTC)
    problems = evaluate(
        lambda: read_runs(api), lambda: json.loads(keys.read_text()), now
    )
    delivered = report(problems, api, lambda text: slack(webhook, text), now)
    # The run log is public too.
    print("Backup monitor: " + ("needs attention" if problems else "all checks pass"))
    if not delivered:
        print("::error::A backup alert was not fully delivered", file=sys.stderr)
    return 0 if delivered else 1


if __name__ == "__main__":
    raise SystemExit(main())
