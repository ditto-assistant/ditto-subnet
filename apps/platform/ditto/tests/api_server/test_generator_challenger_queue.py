"""Unit tests for the challenger queue's template families and pick order."""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime, timedelta
from uuid import NAMESPACE_URL, uuid5

from ditto.api_server.generator_challenger_queue import (
    challenger_queue,
    same_template,
)
from ditto.db.models import GeneratorSubmission

_NOW = datetime(2026, 11, 11, 15, tzinfo=UTC)


def _gen(
    name: str,
    *,
    owner: str,
    minutes: int,
    module: str = "example.com/gen",
    files: int = 46,
    size: int = 200_000,
    score: float | None = None,
    prescreen: float | None = None,
) -> GeneratorSubmission:
    qualified = _NOW + timedelta(minutes=minutes)
    return GeneratorSubmission(
        submission_id=uuid5(NAMESPACE_URL, name),
        miner_hotkey=f"5{name}",
        owner_key=f"coldkey:{owner}",
        module=module,
        file_count=files,
        size_bytes=size,
        qualified_at=qualified,
        submitted_at=qualified - timedelta(minutes=1),
        round_score=score,
        round_scored_index=None if score is None else 1,
        prescreen_score=prescreen,
    )


def _order(rows: list[GeneratorSubmission], in_flight=None) -> list[str]:
    return [
        entry.row.miner_hotkey[1:] for entry in challenger_queue(rows, in_flight or {})
    ]


def test_the_size_tolerance_is_one_percent_of_the_larger_archive() -> None:
    base = _gen("base", owner="a", minutes=0, size=200_000)
    assert same_template(base, _gen("near", owner="b", minutes=1, size=202_000))
    assert not same_template(base, _gen("far", owner="c", minutes=2, size=202_100))
    assert not same_template(base, _gen("mod", owner="d", minutes=3, module="other"))


def test_an_in_flight_generator_is_measured_and_never_picked() -> None:
    rows = [
        _gen("kin1", owner="kin", minutes=0),
        _gen("kin2", owner="kin", minutes=1),
        _gen("dr", owner="dr", minutes=10, module="gen-v3h"),
    ]
    entries = challenger_queue(rows, {rows[0].submission_id: 26113})
    assert [entry.row.miner_hotkey[1:] for entry in entries] == ["dr", "kin2", "kin1"]
    assert [entry.in_flight_round for entry in entries] == [None, None, 26113]
    # kin1 is being measured, so kin2 is its family's second measurement.
    assert entries[1].family_measured == 1 and entries[1].family_position == 1


def _probe(*tags: str) -> list[str]:
    return [hashlib.sha256(tag.encode()).hexdigest() for tag in tags]
