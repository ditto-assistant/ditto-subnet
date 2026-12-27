"""Unit tests for the challenger queue's template families and pick order."""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime, timedelta
from uuid import NAMESPACE_URL, uuid5

from ditto.api_server.generator_challenger_queue import (
    FAMILY_POSITION_AGING_INTERVAL,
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


def test_continuous_unmeasured_arrivals_cannot_starve_aged_followup() -> None:
    """An older family_position=1 build strictly advances ahead of newer
    family_position=0 arrivals once it waits past (family_position + 1) aging
    intervals, even when its novelty and prescreen score are lower, and is
    seated within bounded rounds under a continuous arrival stream."""
    interval_minutes = int(FAMILY_POSITION_AGING_INTERVAL.total_seconds() // 60)
    measured = _gen(
        "fam-measured",
        owner="fam",
        minutes=0,
        module="example.com/fam",
        score=0.5,
    )
    followup = _gen(
        "fam-followup",
        owner="fam",
        minutes=10,
        module="example.com/fam",
        prescreen=0.05,
    )
    # Brand-new unmeasured families arriving >= 2 aging intervals (24h+) after
    # followup, with higher prescreen scores and 100% novel probe fingerprints.
    late_arrivals = [
        _gen(
            f"late-{idx}",
            owner=f"late-owner-{idx}",
            minutes=10 + 2 * interval_minutes + idx * 30,
            module=f"example.com/late-{idx}",
            prescreen=0.9,
        )
        for idx in range(5)
    ]
    rows = [measured, followup, *late_arrivals]
    probes = {
        measured.submission_id: _probe("shared-1", "shared-2"),
        followup.submission_id: _probe("shared-1", "followup-only"),
        **{
            row.submission_id: _probe(f"late-{idx}-a", f"late-{idx}-b")
            for idx, row in enumerate(late_arrivals)
        },
    }
    entries = challenger_queue(rows, {}, probes)
    assert entries[0].row.submission_id == followup.submission_id
    # Raw family_position stays 1 for wire/API visibility; aging only changes rank.
    assert entries[0].family_position == 1
    assert entries[0].family_measured == 1

    # Multi-round simulation: 2 new family_position=0 builds arrive every 4.8h
    # round while 2 challenger slots drain per round. Without aging, followup
    # would starve forever; with aging, it is seated within bounded rounds.
    sim_measured = _gen(
        "sim-m", owner="sim-fam", minutes=0, module="example.com/sim", score=0.5
    )
    sim_followup = _gen("sim-f", owner="sim-fam", minutes=10, module="example.com/sim")
    sim_rows: list[GeneratorSubmission] = [sim_measured, sim_followup]
    sim_probes: dict = {
        sim_measured.submission_id: _probe("s1", "s2"),
        sim_followup.submission_id: _probe("s1", "s3"),
    }
    seated_round: int | None = None
    for round_num in range(1, 12):
        # 2 new unmeasured families arrive each 4.8h (288 min) round.
        for j in range(2):
            arrival = _gen(
                f"r{round_num}-{j}",
                owner=f"r{round_num}-owner-{j}",
                minutes=10 + round_num * 288 + j,
                module=f"example.com/r{round_num}-{j}",
            )
            sim_rows.append(arrival)
            sim_probes[arrival.submission_id] = _probe(
                f"r{round_num}-{j}-a", f"r{round_num}-{j}-b"
            )
        q = challenger_queue(sim_rows, {}, sim_probes)
        picked = [e.row for e in q[:2]]
        if sim_followup in picked:
            seated_round = round_num
            break
        for row in picked:
            row.round_score = 0.5
            row.round_scored_index = round_num
    assert seated_round is not None and seated_round <= 8


def test_fresh_multi_build_spam_stays_behind_unmeasured_families() -> None:
    """A family spamming 5 builds within one aging interval cannot jump ahead
    of unmeasured family_position=0 families."""
    measured = _gen(
        "spam-0",
        owner="spammer",
        minutes=0,
        module="example.com/spam",
        score=0.4,
    )
    spam = [
        _gen(
            f"spam-{idx}",
            owner="spammer",
            minutes=idx,
            module="example.com/spam",
        )
        for idx in range(1, 6)
    ]
    unmeasured = [
        _gen(
            f"honest-{idx}",
            owner=f"honest-{idx}",
            minutes=60 + idx,
            module=f"example.com/honest-{idx}",
        )
        for idx in range(3)
    ]
    order = _order([measured, *spam, *unmeasured])
    assert order[:3] == ["honest-0", "honest-1", "honest-2"]
    assert order[3:] == [f"spam-{idx}" for idx in range(1, 6)]


def test_higher_family_position_requires_proportionally_more_wait_time() -> None:
    """A family_position=2 build needs 3 aging intervals (not 2) to strictly
    outrank a brand-new family_position=0 build with higher novelty."""
    interval_minutes = int(FAMILY_POSITION_AGING_INTERVAL.total_seconds() // 60)
    m1 = _gen("m1", owner="fam", minutes=0, module="example.com/fam", score=0.4)
    m2 = _gen("m2", owner="fam", minutes=1, module="example.com/fam", score=0.5)
    pos2 = _gen("pos2", owner="fam", minutes=10, module="example.com/fam")
    probes_base = {
        m1.submission_id: _probe("a", "b"),
        m2.submission_id: _probe("c", "d"),
        pos2.submission_id: _probe("a", "e"),
    }

    # At 2 intervals (24h), pos2 has effective_position=0, tying fresh_24h, so
    # fresh_24h's higher novelty still wins.
    fresh_24h = _gen(
        "fresh24",
        owner="fresh24",
        minutes=10 + 2 * interval_minutes,
        module="example.com/fresh24",
    )
    entries_24h = challenger_queue(
        [m1, m2, pos2, fresh_24h],
        {},
        {**probes_base, fresh_24h.submission_id: _probe("x", "y")},
    )
    assert [e.row.miner_hotkey[1:] for e in entries_24h] == ["fresh24", "pos2"]

    # At 3 intervals (36h), pos2 reaches effective_position=-1 and strictly wins.
    fresh_36h = _gen(
        "fresh36",
        owner="fresh36",
        minutes=10 + 3 * interval_minutes,
        module="example.com/fresh36",
    )
    entries_36h = challenger_queue(
        [m1, m2, pos2, fresh_36h],
        {},
        {**probes_base, fresh_36h.submission_id: _probe("x", "y")},
    )
    assert [e.row.miner_hotkey[1:] for e in entries_36h] == ["pos2", "fresh36"]
