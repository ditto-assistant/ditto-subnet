#!/usr/bin/env python3
"""Credential-free tests of the backup check, the monitor and its alerts."""

import contextlib
import importlib.util
import io
import json
import re
import sys
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]


def load(name, file):
    spec = importlib.util.spec_from_file_location(name, HERE / file)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


check_backup = load("check_backup", "check-backup.py")
monitor = load("monitor", "monitor.py")

NOW = datetime(2027, 3, 1, 12, tzinfo=UTC)
HOUR, DAY = timedelta(hours=1), timedelta(days=1)


class Store:
    """A bucket holding backups made at the given instants."""

    def __init__(self, *instants):
        self.objects = {}
        for started in instants:
            self.add(started)

    def add(self, started, *, without=()):
        stamp = started.strftime("%Y%m%dT%H%M%SZ")
        names = {
            "dump": f"ditto_platform_prod-{stamp}.dump.age",
            "globals": f"globals-{stamp}.sql.age",
        }
        manifest = {
            "format_version": 1,
            "database": "ditto_platform_prod",
            "database_locale": check_backup.drill.DATABASE_LOCALE,
            "server_version_num": 160004,
            "alembic_version": "abc",
            "started_at": started.isoformat(),
            "completed_at": (started + HOUR / 2).isoformat(),
            "row_counts": {"agents": 1, "screening_attempts": 1, "scores": 1},
            "objects": [
                {"name": name, "sha256": "0" * 64, "size": 100}
                for name in names.values()
            ],
        }
        base = started.strftime("daily/%Y/%m/%d/")
        rows = dict.fromkeys(names.values(), b"x" * 100)
        rows[f"manifest-{stamp}.json"] = json.dumps(manifest).encode()
        for name, body in rows.items():
            if not any(name.startswith(prefix) for prefix in without):
                self.objects[base + name] = body

    def list(self, prefix):
        return [
            {"key": key, "size": len(body)}
            for key, body in self.objects.items()
            if key.startswith(prefix)
        ]

    def download(self, key, destination, max_bytes):
        assert max_bytes == 65536
        destination.write_bytes(self.objects[key])


class CheckTest(unittest.TestCase):
    def fails(self, store):
        with self.assertRaises((RuntimeError, ValueError)):
            check_backup.check(store, NOW)

    def test_fresh_backup_passes_up_to_36_hours(self):
        check_backup.check(Store(NOW - 6 * HOUR, NOW - 30 * HOUR), NOW)
        check_backup.check(Store(NOW - 36 * HOUR), NOW)

    def test_stale_or_missing_backup_fails(self):
        self.fails(Store(NOW - 36 * HOUR - timedelta(seconds=1)))
        self.fails(Store())

    def test_incomplete_newest_backup_fails_even_with_a_fresh_older_one(self):
        for missing in ("ditto_platform_prod", "globals", "manifest"):
            with self.subTest(missing=missing):
                store = Store(NOW - 30 * HOUR)
                store.add(NOW - 6 * HOUR, without=[missing])
                self.fails(store)

    def test_upload_in_progress_is_not_a_failure_but_hides_no_stale_backup(self):
        store = Store(NOW - 25 * HOUR)
        store.add(NOW - HOUR, without=["manifest"])
        check_backup.check(store, NOW)
        store = Store(NOW - 40 * HOUR)
        store.add(NOW - HOUR, without=["manifest"])
        self.fails(store)

    def test_truncated_object_fails(self):
        store = Store(NOW - 6 * HOUR)
        dump = next(key for key in store.objects if ".dump.age" in key)
        store.objects[dump] = b"x"
        self.fails(store)

    def test_an_error_is_retried_then_fails_without_its_text(self):
        def refuse(_directory):
            raise RuntimeError("https://provider.invalid/?signature=private")

        pauses, output = [], io.StringIO()
        with contextlib.redirect_stderr(output), contextlib.redirect_stdout(output):
            code = check_backup.main(None, connect=refuse, pause=pauses.append)
        self.assertEqual(code, 1)
        self.assertEqual(len(pauses), 2)
        self.assertNotIn("signature", output.getvalue())

        fresh = Store(datetime.now(UTC) - HOUR)
        answers = iter([RuntimeError("blip"), fresh])

        def flaky(_directory):
            answer = next(answers)
            if isinstance(answer, Exception):
                raise answer
            return answer

        with contextlib.redirect_stdout(output):
            self.assertEqual(
                check_backup.main(None, connect=flaky, pause=lambda _: None), 0
            )


def run(title, started, conclusion="success", **changes):
    return {
        "display_title": title,
        "head_branch": "main",
        "event": "schedule",
        "status": "completed" if conclusion else "in_progress",
        "conclusion": conclusion,
        "run_started_at": started.isoformat().replace("+00:00", "Z"),
        **changes,
    }


def healthy(now=NOW):
    return [
        run(monitor.CHECK_TITLE, now - 5 * HOUR),
        run(monitor.DRILL_TITLE, now - 3 * DAY),
    ]


def keys(expires="2027-12-24", created="2026-12-24"):
    return {
        "keys": [
            {"name": name, "created": created, "expires": expires}
            for name in monitor.KEY_NAMES
        ]
    }


class EvaluateTest(unittest.TestCase):
    def problems(self, runs=None, document=None, now=NOW):
        runs = healthy(now) if runs is None else runs
        return monitor.evaluate(
            lambda: runs, lambda: keys() if document is None else document, now
        )

    def test_healthy(self):
        self.assertEqual(self.problems(), [])

    def test_failed_cancelled_or_skipped_run_alerts_at_once(self):
        for title in (monitor.CHECK_TITLE, monitor.DRILL_TITLE):
            for conclusion in ("failure", "cancelled", "timed_out", "skipped"):
                with self.subTest(title=title, conclusion=conclusion):
                    runs = healthy() + [run(title, NOW - HOUR, conclusion)]
                    (problem,) = self.problems(runs)
                    self.assertEqual(problem.since, NOW - HOUR)

    def test_since_is_the_first_failure_after_the_last_pass(self):
        title = monitor.CHECK_TITLE
        runs = healthy() + [
            run(title, NOW - 9 * HOUR, "failure"),
            run(title, NOW - 3 * HOUR, "failure"),
            run(title, NOW - 2 * HOUR, "failure"),
        ]
        (problem,) = self.problems(runs)
        self.assertEqual(problem.since, NOW - 3 * HOUR)

    def test_checks_that_stopped_running_alert(self):
        drill = run(monitor.DRILL_TITLE, NOW - DAY)
        (problem,) = self.problems([run(monitor.CHECK_TITLE, NOW - 21 * HOUR), drill])
        self.assertEqual(problem.since, NOW - HOUR)
        (problem,) = self.problems([drill])
        self.assertIn("No backup check has run", problem.detail)

    def test_drill_must_pass_every_ten_days(self):
        check = run(monitor.CHECK_TITLE, NOW - HOUR)
        self.assertEqual(
            self.problems([check, run(monitor.DRILL_TITLE, NOW - 10 * DAY)]), []
        )
        old = run(monitor.DRILL_TITLE, NOW - 10 * DAY - HOUR)
        self.assertEqual(len(self.problems([check, old])), 1)

    def test_a_run_from_elsewhere_proves_nothing(self):
        for changes in (
            {"head_branch": "topic"},
            {"event": "push"},
            {"display_title": "other"},
        ):
            with self.subTest(changes=changes):
                runs = healthy()
                runs[0].update(changes)
                self.assertEqual(len(self.problems(runs)), 1)

    def test_key_stages(self):
        end = datetime(2027, 12, 24, tzinfo=UTC)
        self.assertEqual(self.problems(now=end - 45 * DAY - HOUR), [])
        for days, stage in ((45, 45), (20, 45), (14, 14), (8, 14), (7, 7), (1, 7)):
            with self.subTest(days=days):
                problems = self.problems(now=end - days * DAY)
                self.assertEqual(len(problems), 2)
                self.assertEqual(problems[0].since, end - stage * DAY)
                self.assertIsNone(problems[0].remind)
        problems = self.problems(now=end)
        self.assertIn("has expired", problems[0].detail)

    def test_an_unreadable_source_is_a_problem_and_hides_nothing(self):
        def refuse():
            raise OSError("https://api.invalid/private")

        problems = monitor.evaluate(refuse, lambda: keys("2027-03-05"), NOW)
        self.assertEqual(len(problems), 3)
        self.assertNotIn("private", "".join(p.detail for p in problems))
        one_key = {"keys": keys()["keys"][:1]}
        for document in (one_key, {}, keys("2037-12-24"), keys("soon")):
            with self.subTest(document=document):
                self.assertEqual(len(self.problems(document=document)), 1)
        self.assertEqual(len(self.problems([{}])), 1)


class Issues:
    """The few GitHub issue calls the monitor makes."""

    def __init__(self, *, accepts_owner=True):
        self.rows, self.comments, self.accepts_owner = [], [], accepts_owner

    def add(self, title, body, login=monitor.BOT):
        row = {
            "number": len(self.rows) + 1,
            "state": "open",
            "title": title,
            "body": body,
            "user": {"login": login},
            "created_at": NOW.isoformat(),
            "assignees": [],
        }
        self.rows.append(row)
        return row

    def __call__(self, method, path, body=None):
        if method == "GET":
            page = int(re.search(r"&page=(\d+)$", path).group(1))
            return self.open()[(page - 1) * 100 : page * 100]
        if method == "POST" and path == "issues":
            row = self.add(body["title"], body["body"])
            row["assignees"] = self.assignees(body)
            return row
        row = self.rows[int(path.split("/")[1]) - 1]
        if path.endswith("/comments"):
            self.comments.append(body["body"])
            return {}
        row.update(body)
        if "assignees" in body:
            row["assignees"] = self.assignees(body)
        return row

    def assignees(self, body):
        return [{"login": n} for n in body["assignees"] if self.accepts_owner]

    def open(self):
        return [row for row in self.rows if row["state"] == "open"]


class ReportTest(unittest.TestCase):
    def setUp(self):
        self.issues, self.slack = Issues(), []

    def report(self, problems, now=NOW, sent=True):
        def send(text):
            self.slack.append(text)
            return sent

        return monitor.report(problems, self.issues, send, now)

    def test_one_issue_then_silence_then_a_weekly_reminder_then_recovery(self):
        failing = [monitor.Problem("secret detail", since=NOW - HOUR)]
        self.assertTrue(self.report(failing))
        for hours in range(2, 24 * 7, 2):
            self.assertTrue(self.report(failing, NOW + hours * HOUR))
        self.assertEqual((len(self.issues.rows), len(self.slack)), (1, 1))
        self.assertEqual(self.issues.comments, [])
        self.assertEqual(self.issues.rows[0]["assignees"], [{"login": monitor.OWNER}])

        self.report(failing, NOW + 7 * DAY)
        self.report(failing, NOW + 7 * DAY + HOUR)
        self.assertEqual((len(self.issues.comments), len(self.slack)), (1, 2))

        self.report([], NOW + 8 * DAY)
        self.report([], NOW + 9 * DAY)
        self.assertEqual(self.issues.open(), [])
        self.assertEqual((len(self.issues.comments), len(self.slack)), (2, 3))

        self.report(failing, NOW + 10 * DAY)
        self.assertEqual(len(self.issues.open()), 1)

    def test_a_new_failure_is_announced_while_an_older_notice_is_open(self):
        renewal = monitor.Problem("key", since=NOW - DAY, remind=None)
        self.report([renewal])
        self.report([renewal], NOW + 20 * DAY)
        self.assertEqual(len(self.slack), 1)
        broken = monitor.Problem("backup", since=NOW + 21 * DAY)
        self.report([renewal, broken], NOW + 21 * DAY + HOUR)
        self.report([renewal, broken], NOW + 21 * DAY + 2 * HOUR)
        self.assertEqual(len(self.slack), 2)

    def test_key_notice_repeats_at_14_and_7_days_only(self):
        end = datetime(2027, 12, 24, tzinfo=UTC)
        announced = []
        for hours in range(50 * 24, 0, -2):
            now = end - hours * HOUR
            before = len(self.slack)
            self.report(monitor.key_problems(keys(), now), now)
            if len(self.slack) > before:
                announced.append(hours // 24)
        # Exactly at a stage the notice opens; the next run must not repeat it.
        self.assertEqual(announced, [45, 14, 7])

    def test_public_text_never_carries_the_detail(self):
        self.report([monitor.Problem("secret detail", since=NOW)])
        self.report([monitor.Problem("secret detail", since=NOW)], NOW + 8 * DAY)
        self.report([], NOW + 9 * DAY)
        public = json.dumps(self.issues.rows) + json.dumps(self.issues.comments)
        self.assertNotIn("secret detail", public)
        self.assertIn("secret detail", self.slack[0])

    def test_another_persons_lookalike_issue_is_ignored(self):
        stamp = (NOW + 365 * DAY).isoformat()
        self.issues.add(monitor.ISSUE_TITLE, monitor.BODY.format(stamp), "someone")
        self.report([monitor.Problem("x", since=NOW)])
        self.assertEqual(len(self.issues.open()), 2)
        self.report([], NOW + DAY)
        self.assertEqual(len(self.issues.open()), 1)

    def test_duplicates_are_closed(self):
        for _ in range(2):
            self.issues.add(monitor.ISSUE_TITLE, monitor.BODY.format(NOW.isoformat()))
        self.report([monitor.Problem("x", since=NOW - DAY)], NOW + HOUR)
        self.assertEqual([row["number"] for row in self.issues.open()], [1])

    def test_a_lost_alert_is_reported(self):
        failing = [monitor.Problem("x", since=NOW)]
        self.assertFalse(self.report(failing, sent=False))
        self.assertEqual(len(self.issues.open()), 1)  # the issue still opens
        self.issues = Issues(accepts_owner=False)
        self.assertFalse(self.report(failing))

        def refuse(*_args):
            raise OSError("GitHub is down")

        self.issues = refuse
        with self.assertRaises(OSError):
            self.report(failing)

    def test_a_refused_private_message_is_retried_without_public_noise(self):
        failing = [monitor.Problem("x", since=NOW - HOUR)]
        self.assertFalse(self.report(failing, sent=False))
        self.assertFalse(self.report(failing, NOW + 2 * HOUR, sent=False))
        self.assertTrue(self.report(failing, NOW + 4 * HOUR))
        self.assertTrue(self.report(failing, NOW + 6 * HOUR))
        self.assertEqual((len(self.slack), self.issues.comments), (3, []))
        # The retry does not postpone the weekly reminder; a refused one is
        # retried the same way.
        self.assertFalse(self.report(failing, NOW + 7 * DAY, sent=False))
        self.assertTrue(self.report(failing, NOW + 7 * DAY + 2 * HOUR))
        self.assertTrue(self.report(failing, NOW + 7 * DAY + 4 * HOUR))
        self.assertEqual((len(self.slack), len(self.issues.comments)), (5, 1))

    def test_a_refused_recovery_message_is_not_a_new_alert(self):
        self.report([monitor.Problem("x", since=NOW)])
        self.assertTrue(self.report([], NOW + HOUR, sent=False))
        self.assertEqual(self.issues.open(), [])

    def test_the_alert_is_found_behind_a_full_page_of_other_issues(self):
        for number in range(150):
            self.issues.add(f"other {number}", "")
        failing = [monitor.Problem("x", since=NOW)]
        self.report(failing)
        self.report(failing, NOW + 2 * HOUR)
        self.assertEqual(len(self.issues.open()), 151)

    def test_an_unconfigured_slack_channel_does_not_fail_the_alert(self):
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertTrue(monitor.slack("", "text"))


class WorkflowTest(unittest.TestCase):
    def setUp(self):
        directory = ROOT / ".github/workflows"
        self.runner = (directory / "platform-pg-restore-drill.yml").read_text()
        self.monitor = (directory / "platform-pg-backup-monitor.yml").read_text()

    def test_run_names_and_cron_agree(self):
        run_name = self.runner[: self.runner.index("\non:\n")]
        self.assertIn(f"&& '{monitor.CHECK_TITLE}'\n", run_name)
        self.assertIn(f"|| '{monitor.DRILL_TITLE}' }}}}", run_name)
        # A mirror drill must never satisfy, or fail, the primary drill alert.
        self.assertIn(
            "|| inputs.task == 'restore-mirror' "
            "&& 'Platform PostgreSQL mirror restore drill'",
            run_name,
        )
        cron = "40 1,7,13,19 * * *"
        self.assertIn(f'- cron: "{cron}"', self.runner)
        # run-name, the check job, and the drill job's exclusion.
        self.assertEqual(self.runner.count(f"'{cron}'"), 3)
        self.assertIn(f"TITLE: {monitor.ISSUE_TITLE}", self.monitor)
        self.assertIn(f"assignees[]={monitor.OWNER}", self.monitor)

    def test_the_check_never_reads_the_private_identity(self):
        check = self.runner[: self.runner.index("\n  restore:\n")]
        self.assertIn("platform-pg-backup-reader-access-key-id", check)
        self.assertNotIn("age-identity", check)

    def test_the_monitor_has_no_cloud_identity(self):
        self.assertNotIn("id-token", self.monitor)
        self.assertNotIn("contents: write", self.monitor)
        self.assertIn("if: failure()", self.monitor)
        for action in re.findall(r"uses: (\S+)", self.runner + self.monitor):
            self.assertRegex(action, r"@[0-9a-f]{40}$")

    def test_the_committed_key_file_is_valid(self):
        document = json.loads((HERE / "key-expiry.json").read_text())
        created = max(key["created"] for key in document["keys"])
        now = datetime.fromisoformat(created).replace(tzinfo=UTC) + DAY
        self.assertEqual(monitor.key_problems(document, now), [])


if __name__ == "__main__":
    unittest.main()
