"""The alert for merged contributions: one issue, no names, no repeats."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location(
    "popi_contribution_monitor", ROOT / "scripts/popi_contribution_monitor.py"
)
assert _spec is not None and _spec.loader is not None
monitor = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(monitor)


class Github:
    def __init__(self) -> None:
        self.issues: list[dict[str, Any]] = []
        self.comments: list[str] = []

    def __call__(self, method: str, path: str, payload: dict[str, Any] | None) -> Any:
        if method == "GET":
            assert "creator=github-actions%5Bbot%5D" in path
            return [i for i in self.issues if i["state"] == "open"]
        assert payload is not None
        if path == "issues":
            self.issues.append(
                {"number": len(self.issues) + 1, "state": "open", **payload}
            )
        elif path.endswith("/comments"):
            self.comments.append(payload["body"])
        else:
            self.issues[int(path.split("/")[1]) - 1].update(payload)
        return {}


def _health(attention: int, overdue: int = 0, digest: str = "a") -> dict[str, Any]:
    return {
        "needs_attention": attention,
        "overdue_checks": overdue,
        "digest": digest * 64 if attention or overdue else None,
    }


def test_one_issue_speaks_again_only_when_the_problems_change() -> None:
    github = Github()
    sent: list[str] = []

    def run(health: dict[str, Any] | None) -> str:
        return monitor.report(monitor.describe(health), github, sent.append)

    assert run(_health(0)) == "clear" and github.issues == []
    assert run(_health(1)) == "opened"
    assert run(_health(1)) == "unchanged"
    # The same count can be a different contribution.
    assert run(_health(1, digest="b")) == "changed"
    assert run(_health(1, digest="b")) == "unchanged"
    assert run(None) == "changed"
    assert run(_health(0)) == "clear"
    assert [i["state"] for i in github.issues] == ["closed"]
    assert github.issues[0]["assignees"] == ["Peyton-Spencer"]
    assert len(sent) == 3 and len(github.comments) == 3
    assert run(_health(0, overdue=2)) == "opened"
    assert "could not be rechecked" in github.issues[1]["body"]


def test_an_issue_someone_else_opened_is_left_alone() -> None:
    github = Github()
    github.issues.append(
        {"number": 1, "state": "open", "title": monitor.TITLE, "body": "mine"}
    )
    assert monitor.report(None, github, lambda _text: None) == "clear"
    assert github.issues[0]["state"] == "open"


@pytest.mark.parametrize(
    "answer",
    ["{}", "[]", "no", '{"needs_attention": 1, "overdue_checks": 0, "digest": null}'],
)
def test_an_unusable_answer_is_a_problem_not_a_pass(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, answer: str
) -> None:
    served = tmp_path / "health.json"
    served.write_text(answer)
    monkeypatch.setattr(monitor, "HEALTH", served.as_uri())
    assert monitor.read_health(attempts=1) is None
    assert monitor.describe(None)[0] == monitor.UNREADABLE
