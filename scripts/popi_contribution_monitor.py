#!/usr/bin/env python3
"""Tell the owner when a merged contribution or its receipt needs a look.

Reads Platform's public counts, which never say which contribution or whose.
While anything is wrong it keeps one public issue open and assigned to the owner,
and posts to the operations Slack channel if a webhook is configured. It speaks
again only when the set of problems changes, and closes the issue once it is
empty. It cannot revoke a receipt or change a payout.
"""

import json
import os
import re
import sys
import time
import urllib.request

REPOSITORY = "ditto-assistant/ditto-subnet"
OWNER = "Peyton-Spencer"
BOT = "github-actions[bot]"
HEALTH = "https://platform-api.heyditto.ai/api/v1/public/popi/contributions/health"
TITLE = "Merged contributions in PoPI need a look"
# Opened by the workflow when this script fails. Must equal its FAILED_TITLE.
FAILED_TITLE = "PoPI contribution monitor failed"
MARKER = re.compile(r"<!-- popi-contribution-alert digest=([0-9a-z]+) -->")
UNREADABLE = "unreadable"


def describe(health):
    """The digest and message for what is wrong, or None when nothing is."""
    if health is None:
        return UNREADABLE, "Platform's contribution counts could not be read."
    lines = []
    if health["needs_attention"]:
        lines.append(
            f"{health['needs_attention']} contribution(s) or receipt(s) had a revert, "
            "or lost a GitHub link or contributor agreement."
        )
    if health["overdue_checks"]:
        lines.append(
            f"{health['overdue_checks']} contribution(s) could not be rechecked for "
            "over 36 hours."
        )
    if not lines:
        return None
    return health["digest"], " ".join(lines)


def body(digest, message):
    return (
        f"{message}\n\n"
        "Nothing was revoked and no payout changed. Operators: open Merged "
        "contributions in Backroom, or call `list_popi_contributions`, to see which "
        "and why. Then decide whether to revoke or reject.\n\n"
        "This issue closes itself when nothing needs a look.\n\n"
        f"<!-- popi-contribution-alert digest={digest} -->\n"
    )


def run(problem, api, send):
    """Report, then close the workflow's failure issue, since this run worked."""
    opened = api(
        "GET",
        f"issues?state=open&creator={BOT}&per_page=100".replace("[", "%5B").replace(
            "]", "%5D"
        ),
        None,
    )
    outcome = report(problem, opened, api, send)
    for issue in opened:
        if issue["title"] == FAILED_TITLE:
            api("PATCH", f"issues/{issue['number']}", {"state": "closed"})
    return outcome


def report(problem, opened, api, send):
    """Bring the one open issue in line with the current problem."""
    issues = [
        issue
        for issue in opened
        if issue["title"] == TITLE and MARKER.search(issue["body"] or "")
    ]
    if problem is None:
        for issue in issues:
            path = f"issues/{issue['number']}"
            api("POST", f"{path}/comments", {"body": "Nothing needs a look any more."})
            api("PATCH", path, {"state": "closed"})
        return "clear"
    digest, message = problem
    if not issues:
        api(
            "POST",
            "issues",
            {"title": TITLE, "body": body(digest, message), "assignees": [OWNER]},
        )
        send(message)
        return "opened"
    # Someone may have reopened an older one, which would keep stale counts.
    issue, *duplicates = issues
    for duplicate in duplicates:
        api("PATCH", f"issues/{duplicate['number']}", {"state": "closed"})
    if MARKER.search(issue["body"])[1] == digest:
        return "unchanged"
    # The comment comes first: if it fails, the old digest makes the next run retry.
    path = f"issues/{issue['number']}"
    api("POST", f"{path}/comments", {"body": f"This changed. {message}"})
    api("PATCH", path, {"body": body(digest, message)})
    send(message)
    return "changed"


def read_health(attempts=3, wait=20):
    for attempt in range(attempts):
        try:
            with urllib.request.urlopen(HEALTH, timeout=30) as response:
                health = json.load(response)
            counts = (health["needs_attention"], health["overdue_checks"])
            if all(type(n) is int and n >= 0 for n in counts) and (
                not any(counts) or re.fullmatch(r"[0-9a-f]{64}", health["digest"])
            ):
                return health
        except (OSError, ValueError, KeyError, TypeError):
            pass
        if attempt + 1 < attempts:
            time.sleep(wait)
    return None


def github(method, path, payload):
    request = urllib.request.Request(
        f"https://api.github.com/repos/{REPOSITORY}/{path}",
        method=method,
        data=None if payload is None else json.dumps(payload).encode(),
        headers={
            "Authorization": f"Bearer {os.environ['GH_TOKEN']}",
            "Accept": "application/vnd.github+json",
            "Content-Type": "application/json",
        },
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.load(response)


def slack(message):
    webhook = os.environ.get("SLACK_OPS_WEBHOOK_URL", "").strip()
    if not webhook:
        return
    request = urllib.request.Request(
        webhook,
        data=json.dumps({"text": f"{TITLE}. {message}"}).encode(),
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=30):
            pass
    except (OSError, ValueError):
        # Never print the error: it can carry the webhook. The issue still stands.
        print("Slack did not accept the notice", file=sys.stderr)


if __name__ == "__main__":
    try:
        print(run(describe(read_health()), github, slack))
    except Exception:
        # GitHub may be what failed, so tell the other channel before giving up.
        slack("The monitor itself failed, so nothing was checked.")
        raise
