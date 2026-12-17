"""SN-487: round selection and the generator ledger use one owner identity.

Round 26124 had seven columns and no c7. Every active, qualified, unscored
generator waiting at open belonged to an owner that already held a column
(lh2gen, bountygen, kinlist), while those owners' superseded rows on their
other hotkeys stayed on the ledger at their old scores: never re-scored, but
paid per hotkey for the whole freshness window. The kin* owner also froze
rows on purpose with uploads made to fail ("withdrawn by owner ... not meant
to run").

These tests seed that board directly (real Postgres) and pin the fix:

* the ledger pays one entry per ``owner_key``, the column round selection
  last seated that owner in;
* a superseded row counts only while its hotkey's newer upload is still
  active, so a rejected or withdrawn replacement cannot freeze it;
* a replacement rejected on its own evaluation restores the row it
  superseded, which must qualify again before it earns.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

import ditto.api_server.generator_competition as competition
from ditto.api_models.generator import GeneratorCompetitionSettings
from ditto.api_server.generator_competition import ResolvedSettings
from ditto.api_server.generator_rounds import (
    SKIPPED_UNCHANGED,
    build_round_ledger,
    reconcile_voided_round_scores,
    select_round_columns,
    void_round,
)
from ditto.db.models import (
    GeneratorRound,
    GeneratorRoundCaseVerdict,
    GeneratorSubmission,
)
from ditto.db.queries.generator import restore_superseded

_NOW = datetime.now(UTC).replace(microsecond=0)
_SETTINGS = GeneratorCompetitionSettings(
    mode="enforce", counted_columns=5, challenger_columns=1, window_days=7
)
_RESOLVED = ResolvedSettings(settings=_SETTINGS, revision=1, checksum="x", valid=True)


@dataclass
class _Sub:
    key: str
    owner: str
    hotkey: str
    status: str = "active"
    qualified: bool = True
    submitted_hours_ago: float = 48.0
    status_reason: str | None = None


def _row(sub: _Sub, submission_id: UUID) -> GeneratorSubmission:
    raw = f"generator:{sub.key}".encode()
    return GeneratorSubmission(
        submission_id=submission_id,
        miner_hotkey=sub.hotkey,
        owner_key=sub.owner,
        source_sha256=hashlib.sha256(raw).hexdigest(),
        tree_sha256=hashlib.sha256(raw + b":tree").hexdigest(),
        source_bytes=raw,
        size_bytes=len(raw),
        # A module per owner, so no two owners share a template family.
        module=f"example.com/{sub.owner.split(':')[-1]}",
        go_version="1.23",
        file_count=2,
        status=sub.status,
        status_reason=sub.status_reason,
        attempts=0,
        next_run_at=_NOW,
        submitted_at=_NOW - timedelta(hours=sub.submitted_hours_ago),
        updated_at=_NOW,
        qualified_at=_NOW - timedelta(days=8) if sub.qualified else None,
    )


def _round(
    index: int, scored_at: datetime, columns: list[tuple[str, UUID, _Sub, float, bool]]
) -> tuple[GeneratorRound, list[GeneratorRoundCaseVerdict]]:
    """A scored round with one verdict per column, enough for the ledger."""
    secret = hashlib.sha256(f"secret:{index}".encode()).digest()
    rnd = GeneratorRound(
        round_index=index,
        status="scored",
        epochs_per_round=1,
        first_epoch_index=index,
        secret=secret,
        commitment=hashlib.sha256(secret).hexdigest(),
        committed_at=scored_at - timedelta(hours=1),
        committed_epoch_index=index - 1,
        commitment_publication="disabled",
        seed="ab" * 32,
        columns=[
            {
                "column_id": column_id,
                "submission_id": str(submission_id),
                "miner_hotkey": sub.hotkey,
                "owner_key": sub.owner,
                "source_sha256": "0" * 64,
                "counted": counted,
                "public_default": False,
            }
            for column_id, submission_id, sub, _score, counted in columns
        ],
        score={
            "columns": [
                {
                    "column_id": column_id,
                    "pack": {"score": score, "discriminating": 3},
                }
                for column_id, _sid, _sub, score, _counted in columns
            ]
        },
        scored_at=scored_at,
    )
    verdicts = [
        GeneratorRoundCaseVerdict(
            round_index=index,
            column_id=column_id,
            case_id=f"{column_id}/case-0",
            submission_id=submission_id,
            position=0,
            fingerprint=f"fp:{index}:{column_id}",
            status="discriminating",
            panel_size=3,
            solvers=1,
            solver_owners=1,
            mean_score=0.5,
            champion_failed=True,
            credit=1.0,
        )
        for column_id, submission_id, _sub, _score, _counted in columns
    ]
    return rnd, verdicts


# The round-26124 board (SN-487), with the ticket's submission prefixes.
_SUBS = [
    # Round 26124's counted columns c0..c4 and challengers c5, c6.
    _Sub("33c60a4b-g10cand", "coldkey:g10cand", "5G10cand"),
    _Sub("c955422c-qv2", "coldkey:qv2", "5Qv2"),
    _Sub("ce635a13-bountygen", "coldkey:5HQk61qz", "5Dex4afD"),
    _Sub("663cf753-desearch", "coldkey:desearch", "5Desearch"),
    _Sub("a0b29a05-kinlist", "coldkey:5Gv89Pdw", "5KinListA"),
    _Sub("05e146d8-lh2gen", "coldkey:5DRYjGxd", "5CCrBmKy"),
    _Sub("70effa69-starter", "coldkey:starter", "5Starter"),
    # lh2gen's other hotkey: the scored row at board #1, superseded by an
    # active replacement the owner dedupe kept out of round 26124.
    _Sub(
        "79d8eb2a-lh2gen",
        "coldkey:5DRYjGxd",
        "5EyKrm2f",
        status="superseded",
        submitted_hours_ago=72,
        status_reason="superseded by 1074d277",
    ),
    _Sub("1074d277-lh2gen", "coldkey:5DRYjGxd", "5EyKrm2f", submitted_hours_ago=20),
    # bountygen's other hotkey: the same shape.
    _Sub(
        "22caa69d-bountygen",
        "coldkey:5HQk61qz",
        "5GTo8TLp",
        status="superseded",
        submitted_hours_ago=72,
    ),
    _Sub("0506250c-bountygen", "coldkey:5HQk61qz", "5GTo8TLp", submitted_hours_ago=20),
    # kin*: a row frozen by a self-withdraw upload, rejected generation_failed.
    _Sub(
        "eed24f51-kinlist",
        "coldkey:5Gv89Pdw",
        "5HGQghQp",
        status="superseded",
        submitted_hours_ago=72,
    ),
    _Sub(
        "f1944b00-kin-withdraw",
        "coldkey:5Gv89Pdw",
        "5HGQghQp",
        status="rejected",
        submitted_hours_ago=20,
        status_reason=(
            "generation_failed: seed 0: withdrawn by owner: this upload only "
            "replaces my entry on hotkey 5HGQghQp; it is not meant to run"
        ),
    ),
    # kin*: a row frozen behind an owner-blocked active replacement since
    # round 26090, almost seven days ago.
    _Sub(
        "69f12191-kin",
        "coldkey:5Gv89Pdw",
        "5KinFrozen",
        status="superseded",
        submitted_hours_ago=24 * 7,
    ),
    _Sub(
        "6a1f0000-kin-blocked", "coldkey:5Gv89Pdw", "5KinFrozen", submitted_hours_ago=20
    ),
    # A legitimate miner whose replacement failed a round pack ("invalid
    # pack"): its superseded row is no longer paid either.
    _Sub(
        "206867a5-sn118gen",
        "coldkey:5F22h7oh",
        "5HQsecKg",
        status="superseded",
        submitted_hours_ago=72,
    ),
    _Sub(
        "f21477a2-sn118gen",
        "coldkey:5F22h7oh",
        "5HQsecKg",
        status="rejected",
        submitted_hours_ago=20,
        status_reason="round_generation_failed: round 26114 column c6: invalid pack",
    ),
]

# Round 26124's counted columns and challengers, by key prefix.
_R26124 = [
    ("c0", "33c60a4b", 0.30, True),
    ("c1", "c955422c", 0.25, True),
    ("c2", "ce635a13", 0.05, True),
    ("c3", "663cf753", 0.20, True),
    ("c4", "a0b29a05", 0.10, True),
    ("c5", "05e146d8", 0.344, False),
    ("c6", "70effa69", 0.01, False),
]
# Older single-column rounds that scored the now-superseded rows.
_OLDER = [
    (26123, timedelta(hours=2), "79d8eb2a", 0.372),
    (26121, timedelta(hours=4), "22caa69d", 0.281),
    (26120, timedelta(hours=5), "eed24f51", 0.228),
    (26113, timedelta(hours=12), "206867a5", 0.065),
    (26090, timedelta(days=6, hours=21), "69f12191", 0.201),
]


async def _seed_board(
    maker: async_sessionmaker[AsyncSession],
) -> dict[str, tuple[UUID, _Sub]]:
    ids = {sub.key.split("-")[0]: (uuid4(), sub) for sub in _SUBS}
    async with maker() as session, session.begin():
        for submission_id, sub in ids.values():
            session.add(_row(sub, submission_id))
        await session.flush()
        for index, ago, prefix, score in _OLDER:
            sid, sub = ids[prefix]
            rnd, verdicts = _round(index, _NOW - ago, [("c0", sid, sub, score, True)])
            session.add(rnd)
            await session.flush()
            session.add_all(verdicts)
        rnd, verdicts = _round(
            26124,
            _NOW - timedelta(hours=1),
            [
                (column_id, *ids[prefix], score, counted)
                for column_id, prefix, score, counted in _R26124
            ],
        )
        session.add(rnd)
        await session.flush()
        session.add_all(verdicts)
        # Active generators carry their latest round score for selection.
        for _column_id, prefix, score, _counted in _R26124:
            row = await session.get(GeneratorSubmission, ids[prefix][0])
            assert row is not None
            row.round_score = score
            row.round_scored_index = 26124
    return ids


async def _ledger(maker: async_sessionmaker[AsyncSession]) -> list[Any]:
    async with maker() as session:
        return (await build_round_ledger(session, resolved=_RESOLVED, now=_NOW)).entries


async def test_round_26124_board_pays_each_owner_once_for_its_latest_column(
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    ids = await _seed_board(session_maker)
    by_id = {sid: prefix for prefix, (sid, _sub) in ids.items()}
    entries = await _ledger(session_maker)

    # Before SN-487 the ledger also paid 79d8eb2a (board #1), 22caa69d,
    # eed24f51, 69f12191 and 206867a5: superseded rows nobody re-scores.
    assert sorted(by_id[e.submission_id] for e in entries) == sorted(
        prefix for _column_id, prefix, _score, _counted in _R26124
    )
    owners = [ids[by_id[e.submission_id]][1].owner for e in entries]
    assert len(owners) == len(set(owners)), owners
    assert all(e.round_index == 26124 for e in entries)
    assert all(e.weight_eligible for e in entries)
    # lh2gen is paid for the column it held (c5, 0.344), not its frozen 0.372.
    lh2 = next(e for e in entries if e.miner_hotkey == "5CCrBmKy")
    assert by_id[lh2.submission_id] == "05e146d8" and lh2.score == pytest.approx(0.344)
    assert not {e.miner_hotkey for e in entries} & {
        "5EyKrm2f",
        "5GTo8TLp",
        "5HGQghQp",
        "5KinFrozen",
        "5HQsecKg",
    }


async def test_the_next_round_seats_and_pays_the_same_owner_identity(
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    ids = await _seed_board(session_maker)
    by_id = {sid: prefix for prefix, (sid, _sub) in ids.items()}
    async with session_maker() as session:
        selection = await select_round_columns(session, _SETTINGS)
    columns = selection.columns
    seated = [column["owner_key"] for column in columns]
    assert len(seated) == len(set(seated)), seated
    # bountygen's waiting replacement takes a challenger column, so its
    # owner's column moves to hotkey 5GTo8TLp; nobody's superseded row is
    # seated (superseded rows are never selected).
    assert "0506250c" in {by_id[UUID(c["submission_id"])] for c in columns}

    # Score that round: every owner's paid entry follows its new column.
    async with session_maker() as session, session.begin():
        subs = dict(ids.values())
        rnd, verdicts = _round(
            26125,
            _NOW - timedelta(minutes=5),
            [
                (
                    column["column_id"],
                    UUID(column["submission_id"]),
                    subs[UUID(column["submission_id"])],
                    0.15,
                    column["counted"],
                )
                for column in columns
            ],
        )
        session.add(rnd)
        await session.flush()
        session.add_all(verdicts)
    entries = await _ledger(session_maker)
    paid = {ids[by_id[e.submission_id]][1].owner: e.submission_id for e in entries}
    for column in columns:
        assert paid[column["owner_key"]] == UUID(column["submission_id"]), column
    assert len(paid) == len(entries)


async def test_restore_never_makes_a_second_active_submission(
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    prior_id, rejected_id, other_id = uuid4(), uuid4(), uuid4()
    prior = _Sub(
        "prior",
        "coldkey:x",
        "5X",
        status="superseded",
        submitted_hours_ago=48,
        status_reason=f"superseded by {rejected_id}",
    )
    rejected = _Sub(
        "rejected", "coldkey:x", "5X", status="rejected", submitted_hours_ago=2
    )
    other = _Sub("other", "coldkey:x", "5X", submitted_hours_ago=1)
    async with session_maker() as session, session.begin():
        session.add_all(
            [_row(prior, prior_id), _row(rejected, rejected_id), _row(other, other_id)]
        )
    async with session_maker() as session, session.begin():
        row = await session.get(GeneratorSubmission, rejected_id)
        assert row is not None
        assert await restore_superseded(session, row, now=_NOW) is None
        assert (await session.get(GeneratorSubmission, prior_id)).status == "superseded"  # type: ignore[union-attr]


async def test_restore_yields_to_an_upload_holding_the_hotkey_lock(
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    """An upload committing a new active row makes the restore moot; the
    reject never waits on it (that order could deadlock)."""
    prior_id, rejected_id = uuid4(), uuid4()
    prior = _Sub(
        "prior",
        "coldkey:y",
        "5Y",
        status="superseded",
        submitted_hours_ago=48,
        status_reason=f"superseded by {rejected_id}",
    )
    rejected = _Sub(
        "rejected", "coldkey:y", "5Y", status="rejected", submitted_hours_ago=2
    )
    async with session_maker() as session, session.begin():
        session.add_all([_row(prior, prior_id), _row(rejected, rejected_id)])
    async with session_maker() as upload, upload.begin():
        await upload.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
            {"key": "generator-upload:5Y"},
        )
        async with session_maker() as session, session.begin():
            row = await session.get(GeneratorSubmission, rejected_id)
            assert row is not None
            assert await restore_superseded(session, row, now=_NOW) is None
    async with session_maker() as session, session.begin():
        row = await session.get(GeneratorSubmission, rejected_id)
        assert row is not None
        assert await restore_superseded(session, row, now=_NOW) == prior_id


async def test_restore_never_reactivates_a_superseded_public_default(
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    """The public default is registered by operators. A superseded default on
    the rejected row's hotkey is never brought back."""
    default_id, rejected_id = uuid4(), uuid4()
    default = _Sub("old-default", "", "5V", status="superseded", submitted_hours_ago=48)
    rejected = _Sub("miner", "coldkey:v", "5V", submitted_hours_ago=2)
    async with session_maker() as session, session.begin():
        stale = _row(default, default_id)
        stale.public_default = True
        session.add_all([stale, _row(rejected, rejected_id)])
    async with session_maker() as session, session.begin():
        row = await session.get(GeneratorSubmission, rejected_id)
        assert row is not None
        await competition._reject(  # noqa: SLF001 - the scorer's reject path
            session, row, "build_failed: x", now=_NOW
        )
    async with session_maker() as session:
        stale_row = await session.get(GeneratorSubmission, default_id)
        assert stale_row is not None and stale_row.status == "superseded"


def _skipped_round(
    index: int, *, closed_at: datetime, carried_from: int
) -> GeneratorRound:
    secret = hashlib.sha256(f"skip:{index}".encode()).digest()
    return GeneratorRound(
        round_index=index,
        status="skipped",
        epochs_per_round=1,
        first_epoch_index=index,
        secret=secret,
        commitment=hashlib.sha256(secret).hexdigest(),
        committed_at=closed_at - timedelta(hours=1),
        committed_epoch_index=index - 1,
        commitment_publication="disabled",
        seed="cd" * 32,
        closed_at=closed_at,
        generation={
            SKIPPED_UNCHANGED: {
                "reason": SKIPPED_UNCHANGED,
                "carried_from_round": carried_from,
                "signature": "0" * 64,
                "skipped_at": closed_at.isoformat(),
            }
        },
    )


def _void_round(index: int, *, closed_at: datetime) -> GeneratorRound:
    secret = hashlib.sha256(f"void:{index}".encode()).digest()
    return GeneratorRound(
        round_index=index,
        status="void",
        void_reason="infra: test void",
        epochs_per_round=1,
        first_epoch_index=index,
        secret=secret,
        commitment=hashlib.sha256(secret).hexdigest(),
        committed_at=closed_at - timedelta(hours=1),
        committed_epoch_index=index - 1,
        commitment_publication="disabled",
        closed_at=closed_at,
    )


async def test_chained_unscored_uploads_revoke_superseded_grace_immediately(
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    """S -> M -> A chaining revokes S's superseded grace immediately."""
    s_id, m_id, a_id, other_id = uuid4(), uuid4(), uuid4(), uuid4()
    s_sub = _Sub(
        "crown-s",
        "coldkey:crown",
        "5Crown",
        status="superseded",
        submitted_hours_ago=24,
        status_reason=f"superseded by {m_id}",
    )
    m_sub = _Sub(
        "chain-m",
        "coldkey:crown",
        "5Crown",
        status="superseded",
        submitted_hours_ago=12,
        status_reason=f"superseded by {a_id}",
    )
    a_sub = _Sub(
        "chain-a",
        "coldkey:crown",
        "5Crown",
        status="active",
        submitted_hours_ago=1,
    )
    other = _Sub("other", "coldkey:other", "5Other", submitted_hours_ago=30)
    async with session_maker() as session, session.begin():
        session.add_all(
            [
                _row(s_sub, s_id),
                _row(m_sub, m_id),
                _row(a_sub, a_id),
                _row(other, other_id),
            ]
        )
        await session.flush()
        rnd, verdicts = _round(
            100,
            _NOW - timedelta(hours=2),
            [
                ("c0", s_id, s_sub, 0.99, True),
                ("c1", other_id, other, 0.40, True),
            ],
        )
        session.add(rnd)
        await session.flush()
        session.add_all(verdicts)

    entries = await _ledger(session_maker)
    assert [e.submission_id for e in entries] == [other_id]


async def test_rejected_intermediate_or_trailing_upload_does_not_restore_grace(
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    """Neither S -> M(rejected) -> A nor S -> A -> N(rejected) grants grace to S."""
    # Case 1: S -> M(rejected) -> A (even if S.status_reason was overwritten to A)
    s1_id, m1_id, a1_id = uuid4(), uuid4(), uuid4()
    s1 = _Sub(
        "s1",
        "coldkey:midrej",
        "5MidRej",
        status="superseded",
        submitted_hours_ago=24,
        status_reason=f"superseded by {a1_id}",
    )
    m1 = _Sub(
        "m1",
        "coldkey:midrej",
        "5MidRej",
        status="rejected",
        submitted_hours_ago=12,
        status_reason="build_failed: synthetic",
    )
    a1 = _Sub(
        "a1",
        "coldkey:midrej",
        "5MidRej",
        status="active",
        submitted_hours_ago=1,
    )
    # Case 2: S -> A(restored active) -> N(rejected)
    s2_id, a2_id, n2_id = uuid4(), uuid4(), uuid4()
    s2 = _Sub(
        "s2",
        "coldkey:trailrej",
        "5TrailRej",
        status="superseded",
        submitted_hours_ago=24,
        status_reason=f"superseded by {a2_id}",
    )
    a2 = _Sub(
        "a2",
        "coldkey:trailrej",
        "5TrailRej",
        status="active",
        qualified=False,
        submitted_hours_ago=12,
        status_reason=f"restored: replacement {n2_id} was rejected",
    )
    n2 = _Sub(
        "n2",
        "coldkey:trailrej",
        "5TrailRej",
        status="rejected",
        submitted_hours_ago=1,
        status_reason="build_failed: synthetic",
    )
    # Case 3: S -> A(copy-held)
    s3_id, a3_id = uuid4(), uuid4()
    s3 = _Sub(
        "s3",
        "coldkey:copyheld",
        "5CopyHeld",
        status="superseded",
        submitted_hours_ago=24,
        status_reason=f"superseded by {a3_id}",
    )
    a3 = _Sub(
        "a3",
        "coldkey:copyheld",
        "5CopyHeld",
        status="active",
        qualified=False,
        submitted_hours_ago=1,
    )
    # Case 4: S -> A where S.status_reason names a different submission
    s4_id, a4_id = uuid4(), uuid4()
    s4 = _Sub(
        "s4",
        "coldkey:badreason",
        "5BadReason",
        status="superseded",
        submitted_hours_ago=24,
        status_reason=f"superseded by {uuid4()}",
    )
    a4 = _Sub(
        "a4",
        "coldkey:badreason",
        "5BadReason",
        status="active",
        submitted_hours_ago=1,
    )
    async with session_maker() as session, session.begin():
        a3_row = _row(a3, a3_id)
        a3_row.copy_held_at = _NOW - timedelta(minutes=30)
        session.add_all(
            [
                _row(s1, s1_id),
                _row(m1, m1_id),
                _row(a1, a1_id),
                _row(s2, s2_id),
                _row(a2, a2_id),
                _row(n2, n2_id),
                _row(s3, s3_id),
                a3_row,
                _row(s4, s4_id),
                _row(a4, a4_id),
            ]
        )
        await session.flush()
        rnd, verdicts = _round(
            200,
            _NOW - timedelta(hours=2),
            [
                ("c0", s1_id, s1, 0.95, True),
                ("c1", s2_id, s2, 0.90, True),
                ("c2", s3_id, s3, 0.85, True),
                ("c3", s4_id, s4, 0.80, True),
            ],
        )
        session.add(rnd)
        await session.flush()
        session.add_all(verdicts)

    assert await _ledger(session_maker) == []


async def test_single_hop_grace_lasts_one_round_and_expires_after_two(
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    """A direct S -> A upgrade retains S across at most 1 scored round (void
    rounds excluded), then expires once a second scored round completes without
    measuring A."""
    s_id, a_id, peer_id = uuid4(), uuid4(), uuid4()
    s_sub = _Sub(
        "incumbent-s",
        "coldkey:incumbent",
        "5Incumbent",
        status="superseded",
        submitted_hours_ago=48,
        status_reason=f"superseded by {a_id}",
    )
    a_sub = _Sub(
        "upgrade-a",
        "coldkey:incumbent",
        "5Incumbent",
        status="active",
        submitted_hours_ago=5,
    )
    peer = _Sub("peer", "coldkey:peer", "5Peer", submitted_hours_ago=48)
    async with session_maker() as session, session.begin():
        session.add_all([_row(s_sub, s_id), _row(a_sub, a_id), _row(peer, peer_id)])
        await session.flush()
        # Round 300 scores S and peer BEFORE A was uploaded (6h ago vs 5h ago).
        r300, v300 = _round(
            300,
            _NOW - timedelta(hours=6),
            [
                ("c0", s_id, s_sub, 0.92, True),
                ("c1", peer_id, peer, 0.50, True),
            ],
        )
        session.add(r300)
        await session.flush()
        session.add_all(v300)

    # 0 scored rounds after Round 300: S keeps grace.
    entries = await _ledger(session_maker)
    assert [(e.submission_id, e.score) for e in entries] == [
        (s_id, pytest.approx(0.92)),
        (peer_id, pytest.approx(0.50)),
    ]

    # A void round (Round 301) and 1 scored round without A (Round 302):
    # S STILL retains grace for the single intervening round.
    async with session_maker() as session, session.begin():
        session.add(_void_round(301, closed_at=_NOW - timedelta(hours=4)))
        r302, v302 = _round(
            302,
            _NOW - timedelta(hours=3),
            [("c0", peer_id, peer, 0.52, True)],
        )
        session.add(r302)
        await session.flush()
        session.add_all(v302)

    entries = await _ledger(session_maker)
    assert [(e.submission_id, e.score) for e in entries] == [
        (s_id, pytest.approx(0.92)),
        (peer_id, pytest.approx(0.52)),
    ]

    # A second scored round completes without measuring A (Round 303):
    # S's grace expires and S drops off the ledger immediately.
    async with session_maker() as session, session.begin():
        r303, v303 = _round(
            303,
            _NOW - timedelta(hours=1),
            [("c0", peer_id, peer, 0.55, True)],
        )
        session.add(r303)
        await session.flush()
        session.add_all(v303)

    entries = await _ledger(session_maker)
    assert [(e.submission_id, e.score) for e in entries] == [
        (peer_id, pytest.approx(0.55)),
    ]


async def test_stale_submission_cannot_gain_fresh_superseded_grace(
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    """A submission last scored more than 1 completed round ago gets zero
    superseded grace even on a brand-new direct S -> A upload."""
    s_id, a_id, peer_id = uuid4(), uuid4(), uuid4()
    s_sub = _Sub(
        "stale-s",
        "coldkey:stale",
        "5Stale",
        status="superseded",
        submitted_hours_ago=96,
        status_reason=f"superseded by {a_id}",
    )
    a_sub = _Sub("stale-a", "coldkey:stale", "5Stale", submitted_hours_ago=0.1)
    peer = _Sub("stale-peer", "coldkey:speer", "5SPeer", submitted_hours_ago=96)
    async with session_maker() as session, session.begin():
        session.add_all([_row(s_sub, s_id), _row(a_sub, a_id), _row(peer, peer_id)])
        await session.flush()
        for r_idx, hours_ago, cols in (
            (
                310,
                48,
                [("c0", s_id, s_sub, 0.90, True), ("c1", peer_id, peer, 0.50, True)],
            ),
            (311, 24, [("c0", peer_id, peer, 0.52, True)]),
            (312, 2, [("c0", peer_id, peer, 0.55, True)]),
        ):
            rnd, verdicts = _round(r_idx, _NOW - timedelta(hours=hours_ago), cols)
            session.add(rnd)
            await session.flush()
            session.add_all(verdicts)

    entries = await _ledger(session_maker)
    assert [e.submission_id for e in entries] == [peer_id]


async def test_skipped_rounds_and_in_flight_upload_respect_one_round_grace(
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    """Skipped rounds carrying another round expire grace; skips carrying S's
    own round refresh S's effective round; an upload submitted while S was
    in-flight cannot stretch grace across a second post-upload round."""
    # 1) S1 scored in R400, superseded by A1, R401 scored without A1,
    #    R402 skipped carrying R401 -> 2 completed rounds after R400 -> S1 expires.
    s1_id, a1_id, peer_id = uuid4(), uuid4(), uuid4()
    s1 = _Sub(
        "skip-s1",
        "coldkey:skip1",
        "5Skip1",
        status="superseded",
        submitted_hours_ago=48,
        status_reason=f"superseded by {a1_id}",
    )
    a1 = _Sub("skip-a1", "coldkey:skip1", "5Skip1", submitted_hours_ago=5)
    peer = _Sub("skip-peer", "coldkey:skippeer", "5SkipPeer", submitted_hours_ago=48)
    async with session_maker() as session, session.begin():
        session.add_all([_row(s1, s1_id), _row(a1, a1_id), _row(peer, peer_id)])
        await session.flush()
        r400, v400 = _round(
            400,
            _NOW - timedelta(hours=6),
            [("c0", s1_id, s1, 0.90, True), ("c1", peer_id, peer, 0.40, True)],
        )
        r401, v401 = _round(
            401,
            _NOW - timedelta(hours=3),
            [("c0", peer_id, peer, 0.42, True)],
        )
        r402 = _skipped_round(
            402, closed_at=_NOW - timedelta(hours=1), carried_from=401
        )
        session.add_all([r400, r401, r402])
        await session.flush()
        session.add_all(v400 + v401)

    entries = await _ledger(session_maker)
    assert [e.submission_id for e in entries] == [peer_id]

    # 2) Upload A2 submitted BEFORE R401 scored S2 (in-flight S2 scored in R401,
    #    then R402 skipped carrying R401): 2 completed rounds finished after A2
    #    was uploaded -> S2's grace expires even though only 1 round is > R401.
    s2_id, a2_id = uuid4(), uuid4()
    s2 = _Sub(
        "inflight-s2",
        "coldkey:inflight",
        "5Inflight",
        status="superseded",
        submitted_hours_ago=48,
        status_reason=f"superseded by {a2_id}",
    )
    a2 = _Sub("inflight-a2", "coldkey:inflight", "5Inflight", submitted_hours_ago=4)
    async with session_maker() as session, session.begin():
        session.add_all([_row(s2, s2_id), _row(a2, a2_id)])
        await session.flush()
        r401_row = await session.get(GeneratorRound, 401)
        assert r401_row is not None
        r401_row.columns = [
            *(r401_row.columns or ()),
            {
                "column_id": "c1",
                "submission_id": str(s2_id),
                "miner_hotkey": s2.hotkey,
                "owner_key": s2.owner,
                "source_sha256": "0" * 64,
                "counted": True,
                "public_default": False,
            },
        ]
        r401_row.score = {
            "columns": [
                *(r401_row.score or {}).get("columns", ()),
                {"column_id": "c1", "pack": {"score": 0.91, "discriminating": 3}},
            ]
        }
        session.add(
            GeneratorRoundCaseVerdict(
                round_index=401,
                column_id="c1",
                case_id="c1/case-0",
                submission_id=s2_id,
                position=0,
                fingerprint="fp:401:c1",
                status="discriminating",
                panel_size=3,
                solvers=1,
                solver_owners=1,
                mean_score=0.5,
                champion_failed=True,
                credit=1.0,
            )
        )

    # S2 had R401 (3h ago) and R402 (1h ago) complete AFTER A2 was uploaded (4h ago).
    entries = await _ledger(session_maker)
    assert [e.submission_id for e in entries] == [peer_id]

    # 3) If A2 was uploaded AFTER R402 (which carried R401), S2's effective round
    #    is 402 (0 rounds after 402 and 0 rounds after upload) -> S2 keeps grace.
    async with session_maker() as session, session.begin():
        a2_row = await session.get(GeneratorSubmission, a2_id)
        assert a2_row is not None
        a2_row.submitted_at = _NOW - timedelta(minutes=30)

    entries = await _ledger(session_maker)
    assert [e.submission_id for e in entries] == [s2_id, peer_id]


async def test_legitimate_upgrade_gets_seated_and_replaces_incumbent_cleanly(
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    """A top-5 incumbent's direct active qualified replacement A is seated ahead
    of crowded new challengers, keeps S's score during the intervening round,
    and replaces S on the ledger once A is scored; a chained upgrade does not
    jump the queue."""
    top_ids = [uuid4() for _ in range(5)]
    top_subs = [
        _Sub(f"top-{i}", f"coldkey:top{i}", f"5Top{i}", submitted_hours_ago=72)
        for i in range(5)
    ]
    # Top #1 (top-0) legitimately upgrades S -> A.
    upgrade_id = uuid4()
    top_subs[0].status = "superseded"
    top_subs[0].status_reason = f"superseded by {upgrade_id}"
    upgrade_sub = _Sub(
        "top0-upgrade",
        "coldkey:top0",
        "5Top0",
        status="active",
        submitted_hours_ago=1,
    )
    # Top #2 (top-1) tries a chained upload S -> M -> A: loses grace AND priority.
    chain_m_id, chain_a_id = uuid4(), uuid4()
    top_subs[1].status = "superseded"
    top_subs[1].status_reason = f"superseded by {chain_m_id}"
    chain_m_sub = _Sub(
        "top1-m",
        "coldkey:top1",
        "5Top1",
        status="superseded",
        submitted_hours_ago=2,
        status_reason=f"superseded by {chain_a_id}",
    )
    chain_a_sub = _Sub(
        "top1-a",
        "coldkey:top1",
        "5Top1",
        status="active",
        submitted_hours_ago=1,
    )
    # Extra scored peers so all 5 counted columns + 1 exploration column are filled.
    extra_scored_ids = [uuid4() for _ in range(4)]
    extra_scored_subs = [
        _Sub(f"extra-{i}", f"coldkey:extra{i}", f"5Extra{i}", submitted_hours_ago=72)
        for i in range(4)
    ]
    # 4 earlier-qualified brand-new challengers that would otherwise fill all
    # remaining slots below MAX_COLUMNS=8 and starve top-0's upgrade.
    crowd_ids = [uuid4() for _ in range(4)]
    crowd_subs = [
        _Sub(f"crowd-{i}", f"coldkey:crowd{i}", f"5Crowd{i}", submitted_hours_ago=10)
        for i in range(4)
    ]

    async with session_maker() as session, session.begin():
        rows: list[GeneratorSubmission] = []
        for idx, (sid, sub) in enumerate(zip(top_ids, top_subs, strict=True)):
            row = _row(sub, sid)
            row.round_score = 0.95 - idx * 0.05
            row.round_scored_index = 500
            rows.append(row)
        for idx, (sid, sub) in enumerate(
            zip(extra_scored_ids, extra_scored_subs, strict=True)
        ):
            row = _row(sub, sid)
            row.round_score = 0.50 - idx * 0.05
            row.round_scored_index = 500
            rows.append(row)
        up_row = _row(upgrade_sub, upgrade_id)
        up_row.qualified_at = _NOW - timedelta(minutes=5)
        rows.append(up_row)
        rows.append(_row(chain_m_sub, chain_m_id))
        chain_a_row = _row(chain_a_sub, chain_a_id)
        chain_a_row.qualified_at = _NOW - timedelta(minutes=6)
        rows.append(chain_a_row)
        for idx, (sid, sub) in enumerate(zip(crowd_ids, crowd_subs, strict=True)):
            row = _row(sub, sid)
            row.qualified_at = _NOW - timedelta(hours=5 - idx)
            rows.append(row)
        session.add_all(rows)
        await session.flush()
        r500, v500 = _round(
            500,
            _NOW - timedelta(hours=2),
            [
                (f"c{i}", top_ids[i], top_subs[i], 0.95 - i * 0.05, True)
                for i in range(5)
            ]
            + [
                (
                    f"c{5 + i}",
                    extra_scored_ids[i],
                    extra_scored_subs[i],
                    0.50 - i * 0.05,
                    False,
                )
                for i in range(3)
            ],
        )
        session.add(r500)
        await session.flush()
        session.add_all(v500)

    # Before Round 501 scores: top-0 (direct upgrade) stays on the ledger with
    # grace, while top-1 (chained upload) is dropped immediately.
    before_entries = await _ledger(session_maker)
    before_ids = {e.submission_id for e in before_entries}
    assert top_ids[0] in before_ids
    assert top_ids[1] not in before_ids

    # Round 501 column selection seats top-0's direct upgrade A immediately
    # despite 4 earlier-qualified challengers, and does NOT prioritize top-1's
    # chained upload.
    async with session_maker() as session:
        selection = await select_round_columns(session, _SETTINGS)
    seated_ids = [UUID(c["submission_id"]) for c in selection.columns]
    assert len(seated_ids) == 8
    assert upgrade_id in seated_ids
    assert chain_a_id not in seated_ids

    # Score Round 501 with A scoring 0.88: A seamlessly replaces S on the ledger.
    async with session_maker() as session, session.begin():
        r501, v501 = _round(
            501,
            _NOW - timedelta(minutes=1),
            [("c0", upgrade_id, upgrade_sub, 0.88, False)],
        )
        session.add(r501)
        await session.flush()
        session.add_all(v501)
        up_row_db = await session.get(GeneratorSubmission, upgrade_id)
        assert up_row_db is not None
        up_row_db.round_score = 0.88
        up_row_db.round_scored_index = 501

    after_entries = await _ledger(session_maker)
    top0_entries = [e for e in after_entries if e.miner_hotkey == "5Top0"]
    assert [(e.submission_id, e.round_index, e.score) for e in top0_entries] == [
        (upgrade_id, 501, pytest.approx(0.88))
    ]


async def test_multi_hotkey_owner_cannot_roll_back_to_older_hotkey_score(
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    """When an owner's latest scored hotkey loses superseded grace (or is
    rejected), the owner cannot roll back to an older hotkey's higher score."""
    # Owner A: H1 has active S1 (0.99 in R600), H2 has M2 (0.05 in R601)
    # whose grace is killed by chaining M2 -> M3 -> M4.
    s1_id, m2_id, m3_id, m4_id = uuid4(), uuid4(), uuid4(), uuid4()
    s1 = _Sub("mh-s1", "coldkey:multiA", "5MultiA1", submitted_hours_ago=48)
    m2 = _Sub(
        "mh-m2",
        "coldkey:multiA",
        "5MultiA2",
        status="superseded",
        submitted_hours_ago=24,
        status_reason=f"superseded by {m3_id}",
    )
    m3 = _Sub(
        "mh-m3",
        "coldkey:multiA",
        "5MultiA2",
        status="superseded",
        submitted_hours_ago=12,
        status_reason=f"superseded by {m4_id}",
    )
    m4 = _Sub("mh-m4", "coldkey:multiA", "5MultiA2", submitted_hours_ago=1)

    # Owner B: H1 has superseded B1 (0.98 in R600, direct upgrade B1 -> B1a),
    # H2 had B2 scored in R601 (0.04) and then operator-rejected.
    b1_id, b1a_id, b2_id = uuid4(), uuid4(), uuid4()
    b1 = _Sub(
        "mh-b1",
        "coldkey:multiB",
        "5MultiB1",
        status="superseded",
        submitted_hours_ago=48,
        status_reason=f"superseded by {b1a_id}",
    )
    b1a = _Sub("mh-b1a", "coldkey:multiB", "5MultiB1", submitted_hours_ago=2)
    b2 = _Sub(
        "mh-b2",
        "coldkey:multiB",
        "5MultiB2",
        status="rejected",
        submitted_hours_ago=24,
        status_reason="operator_rejected: cheating",
    )

    peer_id = uuid4()
    peer = _Sub("mh-peer", "coldkey:peerM", "5PeerM", submitted_hours_ago=48)

    async with session_maker() as session, session.begin():
        session.add_all(
            [
                _row(s1, s1_id),
                _row(m2, m2_id),
                _row(m3, m3_id),
                _row(m4, m4_id),
                _row(b1, b1_id),
                _row(b1a, b1a_id),
                _row(b2, b2_id),
                _row(peer, peer_id),
            ]
        )
        await session.flush()
        r600, v600 = _round(
            600,
            _NOW - timedelta(hours=4),
            [
                ("c0", s1_id, s1, 0.99, True),
                ("c1", b1_id, b1, 0.98, True),
                ("c2", peer_id, peer, 0.50, True),
            ],
        )
        r601, v601 = _round(
            601,
            _NOW - timedelta(hours=1),
            [
                ("c0", m2_id, m2, 0.05, True),
                ("c1", b2_id, b2, 0.04, True),
                ("c2", peer_id, peer, 0.51, True),
            ],
        )
        session.add_all([r600, r601])
        await session.flush()
        session.add_all(v600 + v601)

    entries = await _ledger(session_maker)
    assert [e.submission_id for e in entries] == [peer_id]


async def test_exploration_column_does_not_displace_counted_incumbent_upgrade(
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    """A higher-scoring non-counted exploration column cannot displace a counted
    incumbent from incumbent upgrade priority."""
    top_ids = [uuid4() for _ in range(5)]
    top_subs = [
        _Sub(f"cnt-{i}", f"coldkey:cnt{i}", f"5Cnt{i}", submitted_hours_ago=72)
        for i in range(5)
    ]
    # 5th counted incumbent (lowest score among counted) upgrades directly S -> A.
    upgrade_id = uuid4()
    top_subs[4].status = "superseded"
    top_subs[4].status_reason = f"superseded by {upgrade_id}"
    upgrade_sub = _Sub(
        "cnt4-upgrade",
        "coldkey:cnt4",
        "5Cnt4",
        status="active",
        submitted_hours_ago=1,
    )
    # Non-counted exploration column out-scores every counted incumbent.
    expl_id = uuid4()
    expl_sub = _Sub("expl-hi", "coldkey:expl", "5ExplHi", submitted_hours_ago=72)
    extra_id = uuid4()
    extra_sub = _Sub("extra-ex", "coldkey:extex", "5ExtEx", submitted_hours_ago=72)
    crowd_ids = [uuid4() for _ in range(4)]
    crowd_subs = [
        _Sub(f"cr-{i}", f"coldkey:cr{i}", f"5Cr{i}", submitted_hours_ago=10)
        for i in range(4)
    ]

    async with session_maker() as session, session.begin():
        rows: list[GeneratorSubmission] = []
        for idx, (sid, sub) in enumerate(zip(top_ids, top_subs, strict=True)):
            row = _row(sub, sid)
            row.round_score = 0.90 - idx * 0.05
            row.round_scored_index = 700
            rows.append(row)
        expl_row = _row(expl_sub, expl_id)
        expl_row.round_score = 0.99
        expl_row.round_scored_index = 700
        rows.append(expl_row)
        extra_row = _row(extra_sub, extra_id)
        extra_row.round_score = 0.40
        extra_row.round_scored_index = 700
        rows.append(extra_row)
        up_row = _row(upgrade_sub, upgrade_id)
        up_row.qualified_at = _NOW - timedelta(minutes=5)
        rows.append(up_row)
        for idx, (sid, sub) in enumerate(zip(crowd_ids, crowd_subs, strict=True)):
            row = _row(sub, sid)
            row.qualified_at = _NOW - timedelta(hours=5 - idx)
            rows.append(row)
        session.add_all(rows)
        await session.flush()
        r700, v700 = _round(
            700,
            _NOW - timedelta(hours=2),
            [
                (f"c{i}", top_ids[i], top_subs[i], 0.90 - i * 0.05, True)
                for i in range(5)
            ]
            + [
                ("c5", expl_id, expl_sub, 0.99, False),
                ("c6", extra_id, extra_sub, 0.40, False),
            ],
        )
        session.add(r700)
        await session.flush()
        session.add_all(v700)

    async with session_maker() as session:
        selection = await select_round_columns(session, _SETTINGS)
    seated_ids = [UUID(c["submission_id"]) for c in selection.columns]
    assert len(seated_ids) == 8
    assert upgrade_id in seated_ids


async def test_ledger_ignores_insufficient_panel_columns_and_preserves_incumbent_grace(
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    """Round 26282 live-DB regression: an already-scored round whose columns
    carry pack.status='insufficient_panel' (0.0) must never overwrite prior
    scores or wipe out an incumbent upgrade's superseded grace on the ledger."""
    incumbent_id = uuid4()
    incumbent_sub = _Sub("inc-a", "coldkey:inc", "5IncA", submitted_hours_ago=72)
    orchard_v2_id = uuid4()
    orchard_v1_id = uuid4()
    orchard_v1_sub = _Sub(
        "orch-v1",
        "coldkey:orch",
        "5Orch",
        status="superseded",
        submitted_hours_ago=48,
        status_reason=f"superseded by {orchard_v2_id}",
    )
    orchard_v2_sub = _Sub(
        "orch-v2",
        "coldkey:orch",
        "5Orch",
        status="active",
        submitted_hours_ago=6,
    )
    other_id = uuid4()
    other_sub = _Sub("other-c5", "coldkey:c5", "5OtherC5", submitted_hours_ago=48)

    async with session_maker() as session, session.begin():
        session.add_all(
            [
                _row(incumbent_sub, incumbent_id),
                _row(orchard_v1_sub, orchard_v1_id),
                _row(orchard_v2_sub, orchard_v2_id),
                _row(other_sub, other_id),
            ]
        )
        await session.flush()
        # Round 26281: real scored round for incumbent and orchard v1.
        r1, v1 = _round(
            26281,
            _NOW - timedelta(hours=8),
            [
                ("c0", incumbent_id, incumbent_sub, 0.25, True),
                ("c1", orchard_v1_id, orchard_v1_sub, 0.1125, True),
            ],
        )
        # Round 26282: persisted as 'scored' before the record_round_score fix,
        # where incumbent + orchard v2 got insufficient_panel -> 0.0 and only
        # uncounted challenger c5 got status='scored'.
        r2, v2 = _round(
            26282,
            _NOW - timedelta(hours=1),
            [
                ("c0", incumbent_id, incumbent_sub, 0.0, True),
                ("c5", other_id, other_sub, 0.1037, False),
                ("c6", orchard_v2_id, orchard_v2_sub, 0.0, False),
            ],
        )
        assert r2.score is not None
        for col in r2.score["columns"]:
            if col["column_id"] in {"c0", "c6"}:
                col["pack"]["status"] = "insufficient_panel"
            else:
                col["pack"]["status"] = "scored"
        session.add_all([r1, r2])
        await session.flush()
        session.add_all([*v1, *v2])

    async with session_maker() as session:
        ledger = await build_round_ledger(session, resolved=_RESOLVED, now=_NOW)
    by_hotkey = {e.miner_hotkey: e for e in ledger.entries}
    # Incumbent keeps its Round 26281 real score (not Round 26282's 0.0).
    assert by_hotkey["5IncA"].round_index == 26281
    assert by_hotkey["5IncA"].score == pytest.approx(0.25)
    # Orchard v1 keeps its Round 26281 paid seat under 1-round superseded grace
    # because orchard v2's insufficient_panel column in Round 26282 is ignored.
    assert by_hotkey["5Orch"].submission_id == orchard_v1_id
    assert by_hotkey["5Orch"].round_index == 26281
    assert by_hotkey["5Orch"].score == pytest.approx(0.1125)
    # The one column that actually scored in Round 26282 is still credited.
    assert by_hotkey["5OtherC5"].round_index == 26282
    assert by_hotkey["5OtherC5"].score == pytest.approx(0.1037)


async def test_reconcile_voided_round_scores_clears_or_restores_cached_scores(
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    """Voiding a round clears cached round_score/round_scored_index on
    submissions whose only measurement was in that round, and restores the
    prior valid scored round on submissions that scored earlier."""
    incumbent_id, fresh_id = uuid4(), uuid4()
    incumbent_sub = _Sub("rec-inc", "coldkey:recinc", "5RecInc", submitted_hours_ago=72)
    fresh_sub = _Sub(
        "rec-fresh", "coldkey:recfresh", "5RecFresh", submitted_hours_ago=6
    )

    async with session_maker() as session, session.begin():
        inc_row = _row(incumbent_sub, incumbent_id)
        inc_row.round_score = 0.0
        inc_row.round_scored_index = 801
        fresh_row = _row(fresh_sub, fresh_id)
        fresh_row.round_score = 0.0
        fresh_row.round_scored_index = 801
        session.add_all([inc_row, fresh_row])
        await session.flush()

        r800, v800 = _round(
            800,
            _NOW - timedelta(hours=6),
            [("c0", incumbent_id, incumbent_sub, 0.77, True)],
        )
        r801, v801 = _round(
            801,
            _NOW - timedelta(hours=2),
            [
                ("c0", incumbent_id, incumbent_sub, 0.0, True),
                ("c1", fresh_id, fresh_sub, 0.0, False),
            ],
        )
        session.add_all([r800, r801])
        await session.flush()
        session.add_all([*v800, *v801])

        void_round(r801, "insufficient_panel: operator retroactive void", now=_NOW)
        updated = await reconcile_voided_round_scores(session, 801, now=_NOW)
        assert updated == 2

    async with session_maker() as session:
        inc_after = await session.get(GeneratorSubmission, incumbent_id)
        fresh_after = await session.get(GeneratorSubmission, fresh_id)
        assert inc_after is not None and fresh_after is not None
        assert inc_after.round_score == pytest.approx(0.77)
        assert inc_after.round_scored_index == 800
        assert fresh_after.round_score is None
        assert fresh_after.round_scored_index is None


async def test_incumbent_upgrade_reseated_after_inline_and_retroactive_void(
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    """Incumbent S scored in R1 -> upgraded to A -> A seated in R2 -> R2 voided
    (both inline and retroactively after R3/R4): A is recognized as unmeasured
    and re-seated as an incumbent upgrade in the next round ahead of crowded
    challengers."""
    top_ids = [uuid4() for _ in range(5)]
    top_subs = [
        _Sub(f"vr-top-{i}", f"coldkey:vrtop{i}", f"5VrTop{i}", submitted_hours_ago=72)
        for i in range(5)
    ]
    upgrade_id = uuid4()
    top_subs[0].status = "superseded"
    top_subs[0].status_reason = f"superseded by {upgrade_id}"
    upgrade_sub = _Sub(
        "vr-orchard-v2",
        "coldkey:vrtop0",
        "5VrTop0",
        status="active",
        submitted_hours_ago=8,
    )
    extra_ids = [uuid4() for _ in range(3)]
    extra_subs = [
        _Sub(f"vr-ext-{i}", f"coldkey:vrext{i}", f"5VrExt{i}", submitted_hours_ago=72)
        for i in range(3)
    ]
    crowd_ids = [uuid4() for _ in range(4)]
    crowd_subs = [
        _Sub(f"vr-cr-{i}", f"coldkey:vrcr{i}", f"5VrCr{i}", submitted_hours_ago=12)
        for i in range(4)
    ]

    async with session_maker() as session, session.begin():
        rows: list[GeneratorSubmission] = []
        for idx, (sid, sub) in enumerate(zip(top_ids, top_subs, strict=True)):
            row = _row(sub, sid)
            row.round_score = 0.90 - idx * 0.05
            row.round_scored_index = 900
            rows.append(row)
        for idx, (sid, sub) in enumerate(zip(extra_ids, extra_subs, strict=True)):
            row = _row(sub, sid)
            row.round_score = 0.45 - idx * 0.05
            row.round_scored_index = 900
            rows.append(row)
        up_row = _row(upgrade_sub, upgrade_id)
        up_row.qualified_at = _NOW - timedelta(hours=7)
        # Simulate poisoned cached score from pre-#3829 insufficient_panel R901.
        up_row.round_score = 0.0
        up_row.round_scored_index = 901
        rows.append(up_row)
        for idx, (sid, sub) in enumerate(zip(crowd_ids, crowd_subs, strict=True)):
            row = _row(sub, sid)
            row.qualified_at = _NOW - timedelta(hours=10 - idx)
            rows.append(row)
        session.add_all(rows)
        await session.flush()

        r900, v900 = _round(
            900,
            _NOW - timedelta(hours=9),
            [
                (f"c{i}", top_ids[i], top_subs[i], 0.90 - i * 0.05, True)
                for i in range(5)
            ]
            + [
                (f"c{5 + i}", extra_ids[i], extra_subs[i], 0.45 - i * 0.05, False)
                for i in range(3)
            ],
        )
        # R901 seated A in c6 and was voided inline (insufficient_panel).
        r901 = _void_round(901, closed_at=_NOW - timedelta(hours=6))
        r901.columns = [
            {
                "column_id": "c6",
                "submission_id": str(upgrade_id),
                "miner_hotkey": upgrade_sub.hotkey,
                "owner_key": upgrade_sub.owner,
                "source_sha256": "0" * 64,
                "counted": False,
                "public_default": False,
            }
        ]
        session.add_all([r900, r901])
        await session.flush()
        session.add_all(v900)

    # Even BEFORE reconcile_voided_round_scores clears the stale DB column,
    # select_round_columns recognizes A as unmeasured and re-seats it ahead of
    # the 4 earlier-qualified challengers.
    async with session_maker() as session:
        selection = await select_round_columns(session, _SETTINGS)
    seated_ids = [UUID(c["submission_id"]) for c in selection.columns]
    assert len(seated_ids) == 8
    assert upgrade_id in seated_ids
    # Ledger keeps S under grace (0 completed rounds after R900; R901 is void).
    ledger_inline = await _ledger(session_maker)
    assert any(e.submission_id == top_ids[0] for e in ledger_inline)

    # Reconciling the voided round clears A's cached round_score / index in DB.
    async with session_maker() as session, session.begin():
        assert await reconcile_voided_round_scores(session, 901, now=_NOW) == 1
        up_db = await session.get(GeneratorSubmission, upgrade_id)
        assert up_db is not None
        assert up_db.round_score is None
        assert up_db.round_scored_index is None

    # Retroactive void scenario: R902 and R903 complete as scored WITHOUT A
    # (exact Nike R26282/26283/26284 failure mode).
    async with session_maker() as session, session.begin():
        for r_idx, hours_ago in ((902, 4), (903, 2)):
            rnd, verdicts = _round(
                r_idx,
                _NOW - timedelta(hours=hours_ago),
                [
                    (f"c{i - 1}", top_ids[i], top_subs[i], 0.85 - i * 0.05, True)
                    for i in range(1, 5)
                ]
                + [("c4", extra_ids[0], extra_subs[0], 0.45, True)],
            )
            session.add(rnd)
            await session.flush()
            session.add_all(verdicts)

    # Strict #3747 ledger grace expires after 2 completed rounds (R902, R903),
    # so S cannot freeze a crown indefinitely on the paid ledger...
    ledger_after_two = await _ledger(session_maker)
    assert all(e.submission_id != top_ids[0] for e in ledger_after_two)

    # ...yet select_round_columns STILL re-seats A as an incumbent upgrade in
    # R904 ahead of the 4 earlier-qualified challengers because A's first seated
    # round (R901) was voided while S held grace and A has never been measured.
    async with session_maker() as session:
        selection_after = await select_round_columns(session, _SETTINGS)
    seated_after = [UUID(c["submission_id"]) for c in selection_after.columns]
    assert len(seated_after) == 8
    assert upgrade_id in seated_after


async def test_voided_round_does_not_bypass_superseded_crown_freeze_protections(
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    """Negative anti-exploit test: voided rounds never let chained uploads,
    rejected intermediates, unseated replacements, or already-scored upgrades
    bypass #3747's superseded-crown freeze protections."""
    # 1) Chained upload S1 -> M1 -> A1 where A1 was seated in a voided round.
    s1_id, m1_id, a1_id = uuid4(), uuid4(), uuid4()
    s1 = _Sub(
        "ex-s1",
        "coldkey:ex1",
        "5Ex1",
        status="superseded",
        submitted_hours_ago=72,
        status_reason=f"superseded by {m1_id}",
    )
    m1 = _Sub(
        "ex-m1",
        "coldkey:ex1",
        "5Ex1",
        status="superseded",
        submitted_hours_ago=8,
        status_reason=f"superseded by {a1_id}",
    )
    a1 = _Sub("ex-a1", "coldkey:ex1", "5Ex1", status="active", submitted_hours_ago=7)

    # 2) Rejected intermediate S2 -> M2 (rejected) -> A2 with A2 in voided round.
    s2_id, m2_id, a2_id = uuid4(), uuid4(), uuid4()
    s2 = _Sub(
        "ex-s2",
        "coldkey:ex2",
        "5Ex2",
        status="superseded",
        submitted_hours_ago=72,
        status_reason=f"superseded by {m2_id}",
    )
    m2 = _Sub(
        "ex-m2",
        "coldkey:ex2",
        "5Ex2",
        status="rejected",
        submitted_hours_ago=8,
        status_reason="invalid",
    )
    a2 = _Sub("ex-a2", "coldkey:ex2", "5Ex2", status="active", submitted_hours_ago=7)

    # 3) Direct upgrade S3 -> A3 where A3 was NEVER seated in the voided round
    #    and 2 scored rounds (R952, R953) completed without A3.
    s3_id, a3_id = uuid4(), uuid4()
    s3 = _Sub(
        "ex-s3",
        "coldkey:ex3",
        "5Ex3",
        status="superseded",
        submitted_hours_ago=72,
        status_reason=f"superseded by {a3_id}",
    )
    a3 = _Sub("ex-a3", "coldkey:ex3", "5Ex3", status="active", submitted_hours_ago=7)

    # 4) Direct upgrade S4 -> A4 where A4 WAS validly scored in R952 (0.02) and
    #    then also seated in a later voided round R954: owner_latest_scored_round
    #    advanced, so S4 has no grace and A4 is already measured.
    s4_id, a4_id = uuid4(), uuid4()
    s4 = _Sub(
        "ex-s4",
        "coldkey:ex4",
        "5Ex4",
        status="superseded",
        submitted_hours_ago=72,
        status_reason=f"superseded by {a4_id}",
    )
    a4 = _Sub("ex-a4", "coldkey:ex4", "5Ex4", status="active", submitted_hours_ago=7)

    # Anchor scored peers + 4 earlier-qualified challengers filling slots.
    peers = [
        (
            uuid4(),
            _Sub(f"ex-p-{i}", f"coldkey:exp{i}", f"5ExP{i}", submitted_hours_ago=72),
        )
        for i in range(6)
    ]
    crowd = [
        (
            uuid4(),
            _Sub(f"ex-c-{i}", f"coldkey:exc{i}", f"5ExC{i}", submitted_hours_ago=12),
        )
        for i in range(4)
    ]

    async with session_maker() as session, session.begin():
        all_rows: list[GeneratorSubmission] = []
        for idx, (sid, sub) in enumerate(
            [(s1_id, s1), (s2_id, s2), (s3_id, s3), (s4_id, s4)]
        ):
            row = _row(sub, sid)
            row.round_score = 0.95 - idx * 0.02
            row.round_scored_index = 950
            all_rows.append(row)
        for sid, sub in [(m1_id, m1), (m2_id, m2)]:
            all_rows.append(_row(sub, sid))
        for idx, (sid, sub) in enumerate([(a1_id, a1), (a2_id, a2), (a3_id, a3)]):
            row = _row(sub, sid)
            row.qualified_at = _NOW - timedelta(minutes=10 - idx)
            all_rows.append(row)
        a4_row = _row(a4, a4_id)
        a4_row.qualified_at = _NOW - timedelta(hours=6)
        a4_row.round_score = 0.02
        a4_row.round_scored_index = 952
        all_rows.append(a4_row)
        for idx, (sid, sub) in enumerate(peers):
            row = _row(sub, sid)
            row.round_score = 0.60 - idx * 0.05
            row.round_scored_index = 953
            all_rows.append(row)
        for idx, (sid, sub) in enumerate(crowd):
            row = _row(sub, sid)
            row.qualified_at = _NOW - timedelta(hours=5 - idx)
            all_rows.append(row)
        session.add_all(all_rows)
        await session.flush()

        r950, v950 = _round(
            950,
            _NOW - timedelta(hours=9),
            [
                ("c0", s1_id, s1, 0.95, True),
                ("c1", s2_id, s2, 0.93, True),
                ("c2", s3_id, s3, 0.91, True),
                ("c3", s4_id, s4, 0.89, True),
                ("c4", peers[0][0], peers[0][1], 0.60, True),
            ],
        )
        # Voided round R951 seated A1 (chained) and A2 (rejected intermediate),
        # NOT A3 (unseated).
        r951 = _void_round(951, closed_at=_NOW - timedelta(hours=6))
        r951.columns = [
            {
                "column_id": "c5",
                "submission_id": str(a1_id),
                "miner_hotkey": a1.hotkey,
                "owner_key": a1.owner,
                "source_sha256": "0" * 64,
                "counted": False,
                "public_default": False,
            },
            {
                "column_id": "c6",
                "submission_id": str(a2_id),
                "miner_hotkey": a2.hotkey,
                "owner_key": a2.owner,
                "source_sha256": "0" * 64,
                "counted": False,
                "public_default": False,
            },
        ]
        # R952 scores peers and validly scores A4 at 0.02.
        r952, v952 = _round(
            952,
            _NOW - timedelta(hours=4),
            [
                (f"c{i}", peers[i][0], peers[i][1], 0.60 - i * 0.05, True)
                for i in range(5)
            ]
            + [("c5", a4_id, a4, 0.02, False)],
        )
        # R953 scores peers (2nd completed round after R950 without A3).
        r953, v953 = _round(
            953,
            _NOW - timedelta(hours=2),
            [
                (f"c{i}", peers[i][0], peers[i][1], 0.60 - i * 0.05, True)
                for i in range(5)
            ],
        )
        # Later voided round R954 seated A4 (already validly scored in R952).
        r954 = _void_round(954, closed_at=_NOW - timedelta(hours=1))
        r954.columns = [
            {
                "column_id": "c5",
                "submission_id": str(a4_id),
                "miner_hotkey": a4.hotkey,
                "owner_key": a4.owner,
                "source_sha256": "0" * 64,
                "counted": False,
                "public_default": False,
            }
        ]
        session.add_all([r950, r951, r952, r953, r954])
        await session.flush()
        session.add_all([*v950, *v952, *v953])

    # Ledger: none of S1, S2, S3, S4 retain grace; A4 appears at its real 0.02.
    entries = await _ledger(session_maker)
    by_sub = {e.submission_id: e for e in entries}
    assert s1_id not in by_sub
    assert s2_id not in by_sub
    assert s3_id not in by_sub
    assert s4_id not in by_sub
    assert a4_id in by_sub and by_sub[a4_id].score == pytest.approx(0.02)

    # Column selection: none of A1, A2, A3 jump ahead of the earlier-qualified
    # challengers.
    async with session_maker() as session:
        selection = await select_round_columns(session, _SETTINGS)
    seated_ids = {UUID(c["submission_id"]) for c in selection.columns}
    assert a1_id not in seated_ids
    assert a2_id not in seated_ids
    assert a3_id not in seated_ids


async def test_incumbent_upgrade_reseated_after_partial_insufficient_panel_round(
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    """When R2 finishes as 'scored' (other columns reached min_panel) while
    incumbent upgrade A's own column had pack.status='insufficient_panel', A
    is still recognized as unmeasured even if a stale 0.0 round_score was
    cached on A, and retains incumbent-upgrade seating priority."""
    top_ids = [uuid4() for _ in range(5)]
    top_subs = [
        _Sub(f"ip-top-{i}", f"coldkey:iptop{i}", f"5IpTop{i}", submitted_hours_ago=72)
        for i in range(5)
    ]
    upgrade_id = uuid4()
    top_subs[0].status = "superseded"
    top_subs[0].status_reason = f"superseded by {upgrade_id}"
    upgrade_sub = _Sub(
        "ip-orchard-v2",
        "coldkey:iptop0",
        "5IpTop0",
        status="active",
        submitted_hours_ago=8,
    )
    extra_ids = [uuid4() for _ in range(2)]
    extra_subs = [
        _Sub(f"ip-ext-{i}", f"coldkey:ipext{i}", f"5IpExt{i}", submitted_hours_ago=72)
        for i in range(2)
    ]
    crowd_ids = [uuid4() for _ in range(4)]
    crowd_subs = [
        _Sub(f"ip-cr-{i}", f"coldkey:ipcr{i}", f"5IpCr{i}", submitted_hours_ago=12)
        for i in range(4)
    ]

    async with session_maker() as session, session.begin():
        rows: list[GeneratorSubmission] = []
        for idx, (sid, sub) in enumerate(zip(top_ids, top_subs, strict=True)):
            row = _row(sub, sid)
            row.round_score = 0.88 - idx * 0.05
            row.round_scored_index = 960
            rows.append(row)
        for idx, (sid, sub) in enumerate(zip(extra_ids, extra_subs, strict=True)):
            row = _row(sub, sid)
            row.round_score = 0.40 - idx * 0.05
            row.round_scored_index = 960
            rows.append(row)
        up_row = _row(upgrade_sub, upgrade_id)
        up_row.qualified_at = _NOW - timedelta(hours=7)
        # Stale 0.0 cached from pre-#3829 partial insufficient_panel round R961.
        up_row.round_score = 0.0
        up_row.round_scored_index = 961
        rows.append(up_row)
        for idx, (sid, sub) in enumerate(zip(crowd_ids, crowd_subs, strict=True)):
            row = _row(sub, sid)
            row.qualified_at = _NOW - timedelta(hours=10 - idx)
            rows.append(row)
        session.add_all(rows)
        await session.flush()

        r960, v960 = _round(
            960,
            _NOW - timedelta(hours=9),
            [
                (f"c{i}", top_ids[i], top_subs[i], 0.88 - i * 0.05, True)
                for i in range(5)
            ]
            + [
                (f"c{5 + i}", extra_ids[i], extra_subs[i], 0.40 - i * 0.05, False)
                for i in range(2)
            ],
        )
        r961, v961 = _round(
            961,
            _NOW - timedelta(hours=6),
            [
                (f"c{i - 1}", top_ids[i], top_subs[i], 0.83 - i * 0.05, True)
                for i in range(1, 5)
            ]
            + [
                ("c4", extra_ids[0], extra_subs[0], 0.41, True),
                ("c6", upgrade_id, upgrade_sub, 0.0, False),
            ],
        )
        assert r961.score is not None
        for col in r961.score["columns"]:
            col["pack"]["status"] = (
                "insufficient_panel" if col["column_id"] == "c6" else "scored"
            )
        # R962 also completes without A (2 completed rounds after R960).
        r962, v962 = _round(
            962,
            _NOW - timedelta(hours=2),
            [
                (f"c{i - 1}", top_ids[i], top_subs[i], 0.84 - i * 0.05, True)
                for i in range(1, 5)
            ]
            + [("c4", extra_ids[0], extra_subs[0], 0.42, True)],
        )
        session.add_all([r960, r961, r962])
        await session.flush()
        session.add_all([*v960, *v961, *v962])

    async with session_maker() as session:
        selection = await select_round_columns(session, _SETTINGS)
    seated_ids = [UUID(c["submission_id"]) for c in selection.columns]
    assert len(seated_ids) == 8
    assert upgrade_id in seated_ids
