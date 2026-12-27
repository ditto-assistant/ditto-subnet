"""Safety and concurrency tests for the private static-preflight audit journal."""

from __future__ import annotations

import json
from pathlib import Path
from uuid import UUID

import pytest

from ditto_screener.preflight_audit import (
    StaticPreflightAuditError,
    StaticPreflightAuditJournal,
)

_AGENT = UUID("550e8400-e29b-41d4-a716-446655440000")
_ATTEMPT = UUID("7c5df3f9-3ea7-47ba-92d1-1bbcf4c5f300")
_DIGEST = "a" * 64


def _record(journal: StaticPreflightAuditJournal, **payload: object) -> None:
    journal.record(
        agent_id=_AGENT,
        attempt_id=_ATTEMPT,
        artifact_sha256=_DIGEST,
        payload=payload,
    )


def test_journal_creates_private_directory_and_file(tmp_path: Path) -> None:
    path = tmp_path / "private" / "preflight.jsonl"

    _record(StaticPreflightAuditJournal(str(path)), mode="shadow")

    assert path.parent.stat().st_mode & 0o777 == 0o700
    assert path.stat().st_mode & 0o777 == 0o600
    assert json.loads(path.read_text())["mode"] == "shadow"


def test_oversize_record_is_rejected_without_creating_file(tmp_path: Path) -> None:
    path = tmp_path / "preflight.jsonl"

    with pytest.raises(StaticPreflightAuditError, match="exceeds safety bound"):
        _record(StaticPreflightAuditJournal(str(path)), padding="x" * (32 * 1024))

    assert not path.exists()
