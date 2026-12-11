"""Paid or pinned generator source release.

A generator's source goes public after the embargo when it was paid (a ledger
epoch paid it generator weight) or pinned (it held a dueling column); one that
was neither stays private. ``release_at`` is the earlier of the two clocks,
but never before the notice clock: ``embargo_hours`` after the row (the public
countdown) first existed.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

import ditto.api_server.generator_source_releases as releases_mod
from ditto.api_models.generator import GeneratorCompetitionSettings
from ditto.api_models.source_disclosure import SourceDisclosure
from ditto.api_server.endpoints.admin_dueling import release_status
from ditto.api_server.generator_rounds import SKIPPED_UNCHANGED
from ditto.api_server.generator_source_releases import (
    earliest_release,
    effective_release,
    first_paid_generators,
    notice_release_time,
    paid_release_time,
    sync_generator_source_releases,
)
from ditto.db.models import (
    DuelingSeason,
    GeneratorCompetitionSettingsRevision,
    GeneratorRound,
    GeneratorSourceRelease,
    GeneratorSubmission,
    LedgerEpochSnapshot,
)
from ditto.db.queries.artifact_release_settings import ArtifactReleasePolicy
from ditto.tests.api_server.endpoints.test_generator_competition import (
    _ADMIN,
    _install,
    _settings,
)
from ditto.tests.api_server.test_dueling_seasons import (
    _DEFAULT_KEY,
    _MINER_KEY,
    _WEAK_KEY,
    _generator,
    _open_season,
)

_NOW = datetime.now(UTC).replace(microsecond=0)
_T0 = _NOW - timedelta(days=10)
_EMBARGO = timedelta(hours=48)
_BASE = "/api/v1/public/dueling"
_RELEASES = "/api/v1/admin/generator-competition/dueling/source-releases"


async def _settings_revision(
    maker: async_sessionmaker[AsyncSession], *, mode: str, at: datetime
) -> None:
    settings = GeneratorCompetitionSettings.model_validate(_settings(mode=mode))
    async with maker() as session, session.begin():
        parent = (
            await session.scalar(
                select(func.max(GeneratorCompetitionSettingsRevision.revision))
            )
            or 0
        )
        session.add(
            GeneratorCompetitionSettingsRevision(
                parent_revision=parent,
                scope="*",
                settings=settings.model_dump(mode="json"),
                checksum=f"{parent:064d}",
                reason=f"set generator mode {mode}",
                actor="operator@example.com",
                created_at=at,
            )
        )


async def _pin(
    maker: async_sessionmaker[AsyncSession],
    *,
    epoch: int,
    at: datetime,
    generator_bps: int = 3000,
) -> None:
    shares = {"memory": 10_000 - generator_bps, "generator": generator_bps}
    async with maker() as session, session.begin():
        session.add(
            LedgerEpochSnapshot(
                snapshot_id=uuid4(),
                netuid=118,
                epoch_index=epoch,
                last_epoch_block=epoch * 361,
                pinned_block=epoch * 361 + 2,
                pinned_block_hash="0x" + "ab" * 32,
                pinned_at=at,
                bench_version=19,
                entries=[],
                context={"served": {"track_shares_bps": shares, "burn_share": 0.0}},
                ledger_digest="cd" * 32,
            )
        )


async def _round(
    maker: async_sessionmaker[AsyncSession],
    *,
    index: int,
    scored_at: datetime,
    subs: list[GeneratorSubmission],
    unscored: frozenset[UUID] = frozenset(),
) -> None:
    async with maker() as session, session.begin():
        session.add(
            GeneratorRound(
                round_index=index,
                status="scored",
                epochs_per_round=4,
                first_epoch_index=index * 4,
                secret=b"\x01" * 32,
                commitment="ab" * 32,
                committed_at=scored_at - timedelta(hours=4),
                committed_epoch_index=index * 4 - 4,
                commitment_publication="disabled",
                seed="cd" * 32,
                columns=[
                    {
                        "column_id": f"c{i}",
                        "submission_id": str(sub.submission_id),
                        "owner_key": sub.owner_key,
                        "counted": True,
                        "public_default": False,
                    }
                    for i, sub in enumerate(subs)
                ],
                score={
                    "columns": [
                        {
                            "column_id": f"c{i}",
                            "pack": {"score": 0.8, "discriminating": 3},
                        }
                        for i, sub in enumerate(subs)
                        if sub.submission_id not in unscored
                    ]
                },
                scored_at=scored_at,
                lease_attempts=0,
            )
        )


async def _miner(
    maker: async_sessionmaker[AsyncSession],
    *,
    hotkey: str = _MINER_KEY,
    owner: str = "coldkey:eve",
    salt: str,
    qualified_at: datetime | None = _T0,
    **fields: Any,
) -> GeneratorSubmission:
    sub = await _generator(maker, hotkey=hotkey, owner=owner, salt=salt)
    async with maker() as session, session.begin():
        row = await session.get(GeneratorSubmission, sub.submission_id)
        assert row is not None
        row.qualified_at = qualified_at
        row.submitted_at = _T0 - timedelta(days=1)
        for key, value in fields.items():
            setattr(row, key, value)
    return sub


async def _sync(maker: async_sessionmaker[AsyncSession], now: datetime) -> list[str]:
    async with maker() as session, session.begin():
        return await sync_generator_source_releases(session, now=now)


async def _row(
    maker: async_sessionmaker[AsyncSession], sub: GeneratorSubmission
) -> GeneratorSourceRelease | None:
    async with maker() as session:
        return await session.get(GeneratorSourceRelease, sub.submission_id)


async def _paid_lane(maker: async_sessionmaker[AsyncSession]) -> None:
    """Enforce mode from T0, a paying pin every 6 hours from T0 + 1h."""
    await _settings_revision(maker, mode="enforce", at=_T0 - timedelta(days=1))
    for i in range(36):
        await _pin(maker, epoch=1000 + i, at=_T0 + timedelta(hours=1 + 6 * i))


async def _reveal_pin(
    maker: async_sessionmaker[AsyncSession],
    sub: GeneratorSubmission,
    *,
    closed_at: datetime,
    revealed_at: datetime | None,
    season_index: int = 80,
) -> UUID:
    default = await _generator(
        maker,
        hotkey=_DEFAULT_KEY,
        owner="public-default",
        salt=f"default-{season_index}",
        public_default=True,
    )
    season_id = await _open_season(maker, default, season_index=season_index)
    async with maker() as session, session.begin():
        season = await session.get(DuelingSeason, season_id)
        assert season is not None
        season.columns = [
            {
                **(season.columns or [])[0],
                "submission_id": str(sub.submission_id),
                "miner_hotkey": sub.miner_hotkey,
                "owner_key": sub.owner_key,
                "public_default": False,
            },
            *(season.columns or [])[1:],
        ]
        season.status = "revealed" if revealed_at is not None else "closed"
        season.closed_at = closed_at
        season.revealed_at = revealed_at
    return season_id


@pytest.fixture(autouse=True)
def _fresh_replay_cache(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(releases_mod, "_replay_cache", None)


def test_clock_helpers() -> None:
    assert paid_release_time(None, embargo_hours=48) is None
    assert paid_release_time(_T0, embargo_hours=48) == _T0 + _EMBARGO
    assert earliest_release(None, None) is None
    assert earliest_release(_T0, None) == _T0
    assert earliest_release(_T0 + _EMBARGO, _T0) == _T0
    assert notice_release_time(_T0, embargo_hours=48) == _T0 + _EMBARGO
    # The notice clock only delays; it never creates a clock on its own.
    late = _T0 + 2 * _EMBARGO
    assert (
        effective_release(
            pinned_release_at=None, paid_release_at=None, notice_release_at=late
        )
        is None
    )
    assert (
        effective_release(
            pinned_release_at=_T0, paid_release_at=None, notice_release_at=late
        )
        == late
    )
    assert (
        effective_release(
            pinned_release_at=late, paid_release_at=_T0, notice_release_at=_T0
        )
        == _T0
    )


class TestFirstPaid:
    async def test_first_paid_is_first_paying_pin_after_the_column_scored(
        self, session_maker: async_sessionmaker[AsyncSession]
    ) -> None:
        await _paid_lane(session_maker)
        gen = await _miner(session_maker, salt="paid")
        await _round(
            session_maker,
            index=500,
            scored_at=_T0 + timedelta(hours=8),
            subs=[gen],
        )
        async with session_maker() as session:
            paid = await first_paid_generators(session, now=_NOW)
        # Pins at T0+1h and T0+7h predate the score; T0+13h is the first.
        assert paid[gen.submission_id].paid_at == _T0 + timedelta(hours=13)
        assert paid[gen.submission_id].round_index == 500

    async def test_shadow_mode_zero_share_and_unscored_columns_never_pay(
        self, session_maker: async_sessionmaker[AsyncSession]
    ) -> None:
        await _settings_revision(
            session_maker, mode="shadow", at=_T0 - timedelta(days=1)
        )
        # Shadow: eligible-looking, never paid.
        await _pin(session_maker, epoch=1, at=_T0 + timedelta(hours=10))
        # Enforce but zero generator share: not paid either.
        await _settings_revision(
            session_maker, mode="enforce", at=_T0 + timedelta(hours=11)
        )
        await _pin(
            session_maker, epoch=2, at=_T0 + timedelta(hours=12), generator_bps=0
        )
        shadow = await _miner(session_maker, salt="shadow")
        unscored = await _miner(
            session_maker, hotkey=_WEAK_KEY, owner="coldkey:ferdie", salt="unscored"
        )
        await _round(
            session_maker,
            index=501,
            scored_at=_T0 + timedelta(hours=2),
            subs=[shadow, unscored],
            unscored=frozenset({unscored.submission_id}),
        )
        async with session_maker() as session:
            assert await first_paid_generators(session, now=_NOW) == {}
        # The first enforce pin with a share pays the scored column only.
        await _pin(session_maker, epoch=3, at=_T0 + timedelta(hours=18))
        async with session_maker() as session:
            paid = await first_paid_generators(session, now=_NOW)
        assert set(paid) == {shadow.submission_id}
        assert paid[shadow.submission_id].paid_at == _T0 + timedelta(hours=18)

    async def test_owner_is_paid_once_for_its_latest_column(
        self, session_maker: async_sessionmaker[AsyncSession]
    ) -> None:
        await _paid_lane(session_maker)
        old = await _miner(session_maker, salt="old")
        new = await _miner(session_maker, salt="new")
        await _round(
            session_maker, index=500, scored_at=_T0 + timedelta(hours=2), subs=[old]
        )
        await _round(
            session_maker, index=501, scored_at=_T0 + timedelta(hours=3), subs=[new]
        )
        async with session_maker() as session:
            paid = await first_paid_generators(session, now=_NOW)
        # Both scored before the T0+7h pin: only the owner's latest is paid.
        assert set(paid) == {new.submission_id}

    async def test_unqualified_copy_held_rejected_and_stale_are_not_paid(
        self, session_maker: async_sessionmaker[AsyncSession]
    ) -> None:
        await _paid_lane(session_maker)
        late_qual = await _miner(
            session_maker,
            salt="late-qual",
            qualified_at=_T0 + timedelta(hours=20),
        )
        held = await _miner(
            session_maker,
            hotkey=_WEAK_KEY,
            owner="coldkey:ferdie",
            salt="held",
            copy_held_at=_T0,
        )
        rejected = await _miner(
            session_maker,
            hotkey=_DEFAULT_KEY,
            owner="coldkey:dave",
            salt="rejected",
            status="rejected",
        )
        await _round(
            session_maker,
            index=500,
            scored_at=_T0 + timedelta(hours=2),
            subs=[late_qual, held, rejected],
        )
        async with session_maker() as session:
            paid = await first_paid_generators(session, now=_NOW)
        # Paid only from the first pin after qualification (T0+25h). A
        # generator rejected since was still paid then.
        assert set(paid) == {late_qual.submission_id, rejected.submission_id}
        assert paid[late_qual.submission_id].paid_at == _T0 + timedelta(hours=25)
        assert paid[rejected.submission_id].paid_at == _T0 + timedelta(hours=7)
        # The rejection keeps the payment on record but runs no paid clock.
        # Rows first appear an embargo before now, so the notice has run.
        assert await _sync(session_maker, _NOW - _EMBARGO) == []
        assert await _sync(session_maker, _NOW) == [
            f"generator {late_qual.submission_id}: source released (paid)"
        ]
        row = await _row(session_maker, rejected)
        assert row is not None and row.release_reason == "paid"
        assert row.first_paid_at == _T0 + timedelta(hours=7)
        assert row.release_at is None and row.released_at is None
        assert release_status(row, now=_NOW) == "held"
        assert await _row(session_maker, held) is None

    async def test_unscored_newer_column_does_not_hide_the_paid_one(
        self, session_maker: async_sessionmaker[AsyncSession]
    ) -> None:
        await _paid_lane(session_maker)
        old = await _miner(session_maker, salt="scored-old")
        new = await _miner(session_maker, salt="unscored-new")
        await _round(
            session_maker, index=500, scored_at=_T0 + timedelta(hours=2), subs=[old]
        )
        await _round(
            session_maker,
            index=501,
            scored_at=_T0 + timedelta(hours=3),
            subs=[new],
            unscored=frozenset({new.submission_id}),
        )
        async with session_maker() as session:
            paid = await first_paid_generators(session, now=_NOW)
        assert set(paid) == {old.submission_id}
        assert paid[old.submission_id].paid_at == _T0 + timedelta(hours=7)

    async def test_skip_carry_keeps_an_old_round_payable(
        self, session_maker: async_sessionmaker[AsyncSession]
    ) -> None:
        await _settings_revision(
            session_maker, mode="enforce", at=_T0 - timedelta(days=60)
        )
        gen = await _miner(
            session_maker, salt="carried", qualified_at=_T0 - timedelta(days=60)
        )
        # Scored 40 days before the only paying pin: older than any window.
        await _round(
            session_maker, index=300, scored_at=_T0 - timedelta(days=40), subs=[gen]
        )
        await _pin(session_maker, epoch=1, at=_T0)
        async with session_maker() as session:
            assert await first_paid_generators(session, now=_NOW) == {}
        # A skip one day before the pin carried round 300 forward.
        async with session_maker() as session, session.begin():
            session.add(
                GeneratorRound(
                    round_index=301,
                    status="skipped",
                    epochs_per_round=4,
                    first_epoch_index=301 * 4,
                    secret=b"\x01" * 32,
                    commitment="ab" * 32,
                    committed_at=_T0 - timedelta(days=2),
                    committed_epoch_index=301 * 4 - 4,
                    commitment_publication="disabled",
                    seed="cd" * 32,
                    generation={SKIPPED_UNCHANGED: {"carried_from_round": 300}},
                    closed_at=_T0 - timedelta(days=1),
                    lease_attempts=0,
                )
            )
        async with session_maker() as session:
            paid = await first_paid_generators(session, now=_NOW)
        assert paid[gen.submission_id].paid_at == _T0
        assert paid[gen.submission_id].round_index == 300

    async def test_clearing_an_older_qualification_invalidates_the_memo(
        self, session_maker: async_sessionmaker[AsyncSession]
    ) -> None:
        await _paid_lane(session_maker)
        older = await _miner(session_maker, salt="older-qual")
        newer = await _miner(
            session_maker,
            hotkey=_WEAK_KEY,
            owner="coldkey:ferdie",
            salt="newer-qual",
            qualified_at=_T0 + timedelta(hours=1),
        )
        await _round(
            session_maker,
            index=500,
            scored_at=_T0 + timedelta(hours=2),
            subs=[older, newer],
        )
        async with session_maker() as session:
            paid = await first_paid_generators(session, now=_NOW)
        assert set(paid) == {older.submission_id, newer.submission_id}
        # Not the maximum qualified_at: only the count notices it.
        async with session_maker() as session, session.begin():
            row = await session.get(GeneratorSubmission, older.submission_id)
            assert row is not None
            row.qualified_at = None
        async with session_maker() as session:
            paid = await first_paid_generators(session, now=_NOW)
        assert set(paid) == {newer.submission_id}

    async def test_window_expiry_stops_pay(
        self, session_maker: async_sessionmaker[AsyncSession]
    ) -> None:
        await _settings_revision(
            session_maker, mode="enforce", at=_T0 - timedelta(days=30)
        )
        gen = await _miner(
            session_maker, salt="stale", qualified_at=_T0 - timedelta(days=20)
        )
        await _round(
            session_maker, index=400, scored_at=_T0 - timedelta(days=9), subs=[gen]
        )
        # The first paying pin is 9 days after the score: outside window_days=7.
        await _pin(session_maker, epoch=1, at=_T0)
        async with session_maker() as session:
            assert await first_paid_generators(session, now=_NOW) == {}


class TestPaidOrPinnedRelease:
    async def test_paid_only_generator_gets_a_row_and_releases_after_embargo(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        _install(app, session_maker)
        await _paid_lane(session_maker)
        gen = await _miner(session_maker, salt="paid-only")
        await _round(
            session_maker, index=500, scored_at=_T0 + timedelta(hours=2), subs=[gen]
        )
        first_paid = _T0 + timedelta(hours=7)

        # Inside the embargo: a row with the paid clock, not released. The
        # row appears on the paying pin's own tick, so the notice clock ties.
        assert await _sync(session_maker, first_paid) == []
        row = await _row(session_maker, gen)
        assert row is not None
        assert row.release_reason == "paid"
        assert row.first_paid_at == first_paid and row.first_paid_round_index == 500
        assert row.first_season_id is None and row.bench_version is None
        assert row.seasons == 0
        assert row.pinned_release_at is None
        assert row.paid_release_at == first_paid + _EMBARGO
        assert row.notice_release_at == first_paid + _EMBARGO
        assert row.release_at == first_paid + _EMBARGO
        assert row.released_at is None

        public = (
            await client.get(f"{_BASE}/generator-sources/{gen.submission_id}")
        ).json()
        assert public["release_reason"] == "paid"
        assert public["release_basis"] == "paid"
        assert public["release_at"] is not None and public["available"] is False
        listed = (
            await client.get(
                f"{_BASE}/generator-sources", params={"miner_hotkey": _MINER_KEY}
            )
        ).json()
        assert listed["total"] == 1
        assert listed["sources"][0]["submission_id"] == str(gen.submission_id)
        board = (await client.get(_RELEASES, headers=_ADMIN)).json()
        [item] = board["items"]
        # The admin view reads the wall clock, already past this embargo.
        assert item["status"] == "due"
        assert release_status(row, now=first_paid + timedelta(hours=1)) == "embargoed"
        assert item["release_reason"] == "paid" and item["release_basis"] == "paid"
        assert item["first_paid_at"] is not None and item["first_season_id"] is None

        # After the embargo the first tick releases it.
        notes = await _sync(session_maker, _NOW)
        assert notes == [f"generator {gen.submission_id}: source released (paid)"]
        archive = await client.get(
            f"{_BASE}/generator-sources/{gen.submission_id}/archive"
        )
        assert archive.status_code == 200

    async def test_superseded_but_paid_generator_releases(
        self, session_maker: async_sessionmaker[AsyncSession]
    ) -> None:
        """The "rc9 v8" case: superseded, never pinned, still paid."""
        await _paid_lane(session_maker)
        gen = await _miner(session_maker, salt="superseded", status="superseded")
        await _round(
            session_maker, index=500, scored_at=_T0 + timedelta(hours=2), subs=[gen]
        )
        await _sync(session_maker, _NOW - _EMBARGO)
        await _sync(session_maker, _NOW)
        row = await _row(session_maker, gen)
        assert row is not None and row.release_reason == "paid"
        assert row.released_at == _NOW

    async def test_pinned_only_keeps_the_season_clock(
        self, session_maker: async_sessionmaker[AsyncSession]
    ) -> None:
        gen = await _miner(session_maker, salt="pinned-only")
        closed = _NOW - timedelta(hours=60)
        await _reveal_pin(
            session_maker,
            gen,
            closed_at=closed,
            revealed_at=closed + timedelta(hours=7),
        )
        # Its row appeared while the season was still open.
        assert await _sync(session_maker, closed - timedelta(hours=1)) == []
        notes = await _sync(session_maker, _NOW)
        assert notes == [f"generator {gen.submission_id}: source released (pinned)"]
        row = await _row(session_maker, gen)
        assert row is not None
        assert row.release_reason == "pinned" and row.first_paid_at is None
        assert row.pinned_release_at == closed + _EMBARGO == row.release_at
        assert row.paid_release_at is None

    async def test_pinned_and_paid_earliest_clock_wins(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        _install(app, session_maker)
        await _paid_lane(session_maker)
        gen = await _miner(session_maker, salt="both")
        await _round(
            session_maker, index=500, scored_at=_T0 + timedelta(hours=2), subs=[gen]
        )
        # Pinned in a season that closed later than the first payment.
        closed = _NOW - timedelta(hours=10)
        await _reveal_pin(session_maker, gen, closed_at=closed, revealed_at=closed)
        await _sync(session_maker, _T0 + timedelta(hours=7))
        notes = await _sync(session_maker, _NOW)
        assert notes == [
            f"generator {gen.submission_id}: source released (pinned_and_paid)"
        ]
        row = await _row(session_maker, gen)
        assert row is not None
        assert row.release_reason == "pinned_and_paid"
        assert row.paid_release_at == _T0 + timedelta(hours=7) + _EMBARGO
        assert row.pinned_release_at == closed + _EMBARGO
        assert row.release_at == row.paid_release_at
        public = (
            await client.get(f"{_BASE}/generator-sources/{gen.submission_id}")
        ).json()
        assert public["release_reason"] == "pinned_and_paid"
        assert public["release_basis"] == "paid"

    async def test_pin_in_unrevealed_season_reads_as_paid_publicly(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        _install(app, session_maker)
        await _paid_lane(session_maker)
        gen = await _miner(session_maker, salt="open-pin")
        await _round(
            session_maker, index=500, scored_at=_T0 + timedelta(hours=2), subs=[gen]
        )
        await _reveal_pin(
            session_maker, gen, closed_at=_NOW - timedelta(hours=1), revealed_at=None
        )
        await _sync(session_maker, _T0 + timedelta(hours=7))
        await _sync(session_maker, _NOW)
        row = await _row(session_maker, gen)
        assert row is not None and row.release_reason == "pinned_and_paid"
        assert row.pinned_release_at is None and row.released_at == _NOW
        public = (
            await client.get(f"{_BASE}/generator-sources/{gen.submission_id}")
        ).json()
        # The unrevealed pin is not disclosed.
        assert public["release_reason"] == "paid"
        assert public["pinned_release_at"] is None

    async def test_neither_paid_nor_pinned_gets_no_row(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        _install(app, session_maker)
        await _settings_revision(
            session_maker, mode="shadow", at=_T0 - timedelta(days=1)
        )
        await _pin(session_maker, epoch=1, at=_T0 + timedelta(hours=5))
        gen = await _miner(session_maker, salt="neither")
        await _round(
            session_maker, index=500, scored_at=_T0 + timedelta(hours=2), subs=[gen]
        )
        assert await _sync(session_maker, _NOW) == []
        assert await _row(session_maker, gen) is None
        status = await client.get(f"{_BASE}/generator-sources/{gen.submission_id}")
        assert status.status_code == 404
        assert (await client.get(f"{_BASE}/generator-sources")).json()["total"] == 0

    async def test_withholding_policy_never_releases_and_released_never_unreleases(
        self,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        await _paid_lane(session_maker)
        gen = await _miner(session_maker, salt="withheld")
        await _round(
            session_maker, index=500, scored_at=_T0 + timedelta(hours=2), subs=[gen]
        )

        async def _never(*_args: Any, **_kwargs: Any) -> ArtifactReleasePolicy:
            return ArtifactReleasePolicy(
                disclosure=SourceDisclosure.NEVER, embargo_hours=48
            )

        with monkeypatch.context() as patch:
            patch.setattr(releases_mod, "artifact_release_policy", _never)
            assert await _sync(session_maker, _T0 + timedelta(hours=7)) == []
        row = await _row(session_maker, gen)
        assert row is not None and row.released_at is None
        assert release_status(row, now=_NOW) == "withheld"

        await _sync(session_maker, _NOW)
        row = await _row(session_maker, gen)
        assert row is not None and row.released_at == _NOW

        # A later hold, withholding policy or lost payment never un-releases.
        async with session_maker() as session, session.begin():
            sub = await session.get(GeneratorSubmission, gen.submission_id)
            assert sub is not None
            sub.copy_held_at = _NOW
        with monkeypatch.context() as patch:
            patch.setattr(releases_mod, "artifact_release_policy", _never)
            await _sync(session_maker, _NOW + timedelta(hours=1))
        row = await _row(session_maker, gen)
        assert row is not None
        assert row.released_at == _NOW
        assert row.first_paid_at == _T0 + timedelta(hours=7)

    async def test_paid_generator_held_after_payment_keeps_row_without_clock(
        self, session_maker: async_sessionmaker[AsyncSession]
    ) -> None:
        await _paid_lane(session_maker)
        gen = await _miner(session_maker, salt="held-later")
        await _round(
            session_maker, index=500, scored_at=_T0 + timedelta(hours=2), subs=[gen]
        )
        # Recorded as paid while inside the embargo.
        await _sync(session_maker, _T0 + timedelta(hours=8))
        async with session_maker() as session, session.begin():
            sub = await session.get(GeneratorSubmission, gen.submission_id)
            assert sub is not None
            sub.copy_held_at = _T0 + timedelta(hours=9)
        assert await _sync(session_maker, _NOW) == []
        row = await _row(session_maker, gen)
        assert row is not None
        # The payment stays a fact; the paid clock is held.
        assert row.first_paid_at == _T0 + timedelta(hours=7)
        assert row.paid_release_at is None and row.release_at is None
        assert row.released_at is None
        assert release_status(row, now=_NOW) == "held"


class TestNoticeClock:
    """No source goes public less than the embargo after its countdown first
    appeared (owner decision on #3745: a 48h notice on every release row)."""

    async def test_backfilled_paid_generator_waits_a_full_notice(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        _install(app, session_maker)
        await _paid_lane(session_maker)
        gen = await _miner(session_maker, salt="backfill")
        await _round(
            session_maker, index=500, scored_at=_T0 + timedelta(hours=2), subs=[gen]
        )
        first_paid = _T0 + timedelta(hours=7)
        # Paid days ago; its row first appears at T (the deploy's first tick).
        t = _NOW - timedelta(hours=24)
        assert await _sync(session_maker, t) == []
        row = await _row(session_maker, gen)
        assert row is not None
        assert row.created_at == t
        assert row.paid_release_at == first_paid + _EMBARGO < t
        assert row.notice_release_at == t + _EMBARGO
        assert row.release_at == t + _EMBARGO
        assert row.released_at is None
        assert release_status(row, now=t) == "embargoed"

        public = (
            await client.get(f"{_BASE}/generator-sources/{gen.submission_id}")
        ).json()
        assert public["release_basis"] == "notice"
        assert public["available"] is False
        assert datetime.fromisoformat(public["notice_release_at"]) == t + _EMBARGO
        assert datetime.fromisoformat(public["release_at"]) == t + _EMBARGO
        [item] = (await client.get(_RELEASES, headers=_ADMIN)).json()["items"]
        assert item["release_basis"] == "notice"
        assert datetime.fromisoformat(item["created_at"]) == t

        # Not at T, not a minute before T + 48h; on the first tick after.
        assert await _sync(session_maker, t + _EMBARGO - timedelta(minutes=1)) == []
        assert await _sync(session_maker, t + _EMBARGO) == [
            f"generator {gen.submission_id}: source released (paid)"
        ]
        row = await _row(session_maker, gen)
        assert row is not None and row.released_at == t + _EMBARGO

    async def test_existing_pinned_row_is_unaffected(
        self, session_maker: async_sessionmaker[AsyncSession]
    ) -> None:
        gen = await _miner(session_maker, salt="pre-existing")
        closed = _NOW - timedelta(hours=60)
        await _reveal_pin(
            session_maker,
            gen,
            closed_at=closed,
            revealed_at=closed + timedelta(hours=7),
        )
        # A row the pre-notice code created while the season was open.
        created = closed - timedelta(hours=20)
        assert await _sync(session_maker, created) == []
        async with session_maker() as session, session.begin():
            # As the pre-notice schema left it, then the migration's backfill.
            await session.execute(
                text(
                    "UPDATE generator_source_releases SET notice_release_at = NULL "
                    "WHERE submission_id = :sid"
                ),
                {"sid": gen.submission_id},
            )
            await session.execute(
                text(
                    "UPDATE generator_source_releases SET notice_release_at = "
                    "created_at + make_interval(hours => embargo_hours) "
                    "WHERE submission_id = :sid"
                ),
                {"sid": gen.submission_id},
            )
        row = await _row(session_maker, gen)
        assert row is not None
        assert row.created_at == created
        assert row.notice_release_at == created + _EMBARGO
        assert row.release_at == row.pinned_release_at == closed + _EMBARGO

        # The pinned clock binds exactly as before: released on time.
        assert await _sync(session_maker, closed + _EMBARGO) == [
            f"generator {gen.submission_id}: source released (pinned)"
        ]
        row = await _row(session_maker, gen)
        assert row is not None
        assert row.released_at == closed + _EMBARGO
        assert row.release_at == closed + _EMBARGO
        assert releases_mod.release_basis(row) == "pinned"

    async def test_new_pinned_row_past_its_pinned_clock_waits_for_notice(
        self, session_maker: async_sessionmaker[AsyncSession]
    ) -> None:
        gen = await _miner(session_maker, salt="late-pinned")
        closed = _NOW - timedelta(hours=60)
        await _reveal_pin(
            session_maker,
            gen,
            closed_at=closed,
            revealed_at=closed + timedelta(hours=7),
        )
        # The pinned clock ran out 12h ago, but the row first appears now.
        assert await _sync(session_maker, _NOW) == []
        row = await _row(session_maker, gen)
        assert row is not None
        assert row.pinned_release_at == closed + _EMBARGO < _NOW
        assert row.release_at == _NOW + _EMBARGO
        assert releases_mod.release_basis(row) == "notice"
        assert release_status(row, now=_NOW) == "embargoed"

        assert await _sync(session_maker, _NOW + _EMBARGO) == [
            f"generator {gen.submission_id}: source released (pinned)"
        ]
        row = await _row(session_maker, gen)
        assert row is not None and row.released_at == _NOW + _EMBARGO
