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
from ditto.api_server.generator_competition import ResolvedSettings
from ditto.api_server.generator_rounds import SKIPPED_UNCHANGED, build_round_ledger
from ditto.api_server.generator_source_releases import (
    earliest_release,
    effective_release,
    first_paid_generators,
    notice_release_time,
    paid_release_time,
    release_basis,
    sync_generator_source_releases,
)
from ditto.db.models import (
    DuelingSeason,
    GeneratorCompetitionSettingsRevision,
    GeneratorPaymentReplayState,
    GeneratorRound,
    GeneratorSourceRelease,
    GeneratorSubmission,
    LedgerEpochSnapshot,
)
from ditto.db.queries.artifact_release_settings import (
    ArtifactReleasePolicy,
)
from ditto.db.queries.generator import (
    record_operator_action,
    restore_superseded,
    supersede_active,
)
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
from ditto.tests.api_server.test_generator_owner_ledger import _round as _ledger_round
from ditto.tests.api_server.test_generator_owner_ledger import _row as _ledger_row
from ditto.tests.api_server.test_generator_owner_ledger import _Sub
from ditto.tests.source_release_fixtures import set_release_policy_history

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

    async def test_clearing_an_older_qualification_drops_its_replayed_payment(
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
        """The "rc9 v8" case: superseded, never pinned, still paid -- while it
        was active, before the newer upload superseded it."""
        await _paid_lane(session_maker)
        newer = await _miner(
            session_maker, salt="superseding", submitted_at=_T0 + timedelta(hours=30)
        )
        gen = await _miner(
            session_maker,
            salt="superseded",
            status="superseded",
            status_reason=f"superseded by {newer.submission_id}",
        )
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

    async def test_never_shows_no_countdown_and_serves_nothing(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        """Under ``never`` a pending release has no clock, and source released
        before the change is no longer served but stays recorded as released.
        Resuming gives every pending row a full notice again."""
        _install(app, session_maker)
        await _paid_lane(session_maker)
        old = await _miner(session_maker, salt="old")
        await _round(
            session_maker, index=500, scored_at=_T0 + timedelta(hours=2), subs=[old]
        )
        # Its row predates the notice clock by enough to release at once.
        await _sync(session_maker, _T0 + timedelta(hours=8))
        await _sync(session_maker, _NOW - timedelta(days=2))
        new = await _miner(
            session_maker, hotkey=_WEAK_KEY, owner="coldkey:ferdie", salt="new"
        )
        await _round(
            session_maker, index=501, scored_at=_NOW - timedelta(days=2), subs=[new]
        )
        await _pin(session_maker, epoch=2, at=_NOW - timedelta(days=1))
        await _sync(session_maker, _NOW - timedelta(hours=20))

        withheld = (_NOW - timedelta(hours=10), "never", 48)

        async def _policy(*history: tuple[datetime, str, int]) -> None:
            async with session_maker() as session, session.begin():
                await set_release_policy_history(session, *history)

        async def _view(gen: GeneratorSubmission) -> dict[str, Any]:
            url = f"{_BASE}/generator-sources/{gen.submission_id}"
            response = await client.get(url)
            assert response.status_code == 200, response.text
            return response.json()

        pending = await _view(new)
        assert pending["release_at"] is not None and pending["withheld"] is False
        assert (await _view(old))["available"] is True

        await _policy(withheld)
        await _sync(session_maker, _NOW)
        for gen in (old, new):
            view = await _view(gen)
            assert view["withheld"] is True and view["available"] is False
            assert view["release_reason"] == "paid"
            for clock in (
                "release_basis",
                "release_at",
                "pinned_release_at",
                "paid_release_at",
                "notice_release_at",
            ):
                assert view[clock] is None, clock
            archive = await client.get(
                f"{_BASE}/generator-sources/{gen.submission_id}/archive"
            )
            assert archive.status_code == 403
        assert (await _view(old))["released_at"] is not None
        listed = (await client.get(f"{_BASE}/generator-sources")).json()
        assert listed["total"] == 2
        assert all(source["release_at"] is None for source in listed["sources"])
        row = await _row(session_maker, new)
        assert row is not None and release_status(row, now=_NOW) == "withheld"

        await _policy(withheld, (_NOW + timedelta(days=30), "public", 48))
        await _sync(session_maker, _NOW + timedelta(days=30))
        row = await _row(session_maker, new)
        assert row is not None and row.released_at is None
        assert row.release_at == _NOW + timedelta(days=32)
        assert release_basis(row) == "notice"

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


async def _skip(
    maker: async_sessionmaker[AsyncSession],
    *,
    index: int,
    carried_from: int,
    closed_at: datetime,
) -> None:
    async with maker() as session, session.begin():
        session.add(
            GeneratorRound(
                round_index=index,
                status="skipped",
                epochs_per_round=4,
                first_epoch_index=index * 4,
                secret=b"\x01" * 32,
                commitment="ab" * 32,
                committed_at=closed_at - timedelta(hours=4),
                committed_epoch_index=index * 4 - 4,
                commitment_publication="disabled",
                seed="cd" * 32,
                generation={SKIPPED_UNCHANGED: {"carried_from_round": carried_from}},
                closed_at=closed_at,
                lease_attempts=0,
            )
        )


async def _recorded(
    maker: async_sessionmaker[AsyncSession],
) -> dict[UUID, tuple[datetime | None, int | None]]:
    async with maker() as session:
        return {
            row.submission_id: (row.first_paid_at, row.first_paid_round_index)
            for row in await session.scalars(
                select(GeneratorSourceRelease).where(
                    GeneratorSourceRelease.first_paid_at.is_not(None)
                )
            )
        }


async def _review(
    maker: async_sessionmaker[AsyncSession],
    sub: GeneratorSubmission,
    action: str,
    *,
    hours: int,
) -> None:
    """Set or clear a review hold at T0 + ``hours``, as the endpoints do."""
    at = _T0 + timedelta(hours=hours)
    async with maker() as session, session.begin():
        row = await session.get(GeneratorSubmission, sub.submission_id)
        assert row is not None
        row.copy_held_at = at if action == "hold_for_review" else None
        record_operator_action(
            session,
            action=action,
            subject=str(sub.submission_id),
            actor="backroom:test",
            reason="a closer look",
            created_at=at,
        )


async def _full_replay(
    maker: async_sessionmaker[AsyncSession], now: datetime
) -> dict[UUID, tuple[datetime | None, int | None]]:
    async with maker() as session:
        return {
            sid: (first.paid_at, first.round_index)
            for sid, first in (await first_paid_generators(session, now=now)).items()
        }


async def _state(
    maker: async_sessionmaker[AsyncSession],
) -> GeneratorPaymentReplayState | None:
    async with maker() as session:
        return await session.get(GeneratorPaymentReplayState, 1)


@pytest.fixture
def replayed(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """How many paying pins each replay call was handed."""
    calls: list[int] = []
    real = releases_mod._replay_first_paid

    async def spy(
        session: AsyncSession, pins: list[datetime]
    ) -> dict[UUID, releases_mod.FirstPaid]:
        calls.append(len(pins))
        return await real(session, pins)

    monkeypatch.setattr(releases_mod, "_replay_first_paid", spy)
    return calls


class TestIncrementalReplay:
    """The season tick replays only new pins and matches the full replay."""

    async def test_ticks_record_exactly_what_the_full_replay_finds(
        self, session_maker: async_sessionmaker[AsyncSession], replayed: list[int]
    ) -> None:
        """Data arrives as time passes; after every tick, the recorded first
        payments equal a from-scratch replay of the same history."""
        await _paid_lane(session_maker)
        v1 = await _miner(session_maker, salt="eve-v1")
        v2 = await _miner(
            session_maker, salt="eve-v2", qualified_at=_T0 + timedelta(hours=30)
        )
        v3 = await _miner(session_maker, salt="eve-v3")
        held = await _miner(
            session_maker,
            hotkey=_WEAK_KEY,
            owner="coldkey:ferdie",
            salt="ferdie",
            copy_held_at=_T0 + timedelta(hours=40),
        )
        rejected = await _miner(
            session_maker,
            hotkey=_DEFAULT_KEY,
            owner="coldkey:dave",
            salt="dave",
            status="rejected",
        )
        late = await _miner(
            session_maker,
            owner="coldkey:bob",
            salt="bob",
            qualified_at=_T0 + timedelta(hours=50),
        )
        stale = await _miner(session_maker, owner="coldkey:carol", salt="carol")
        # (scored_at offset in hours, round index, seated, unscored)
        schedule: list[tuple[int, int, list[GeneratorSubmission], frozenset[UUID]]] = [
            (2, 500, [v1, held, rejected], frozenset()),
            (3, 501, [stale], frozenset()),
            (20, 502, [v2, late], frozenset()),
            (44, 503, [v3, held], frozenset({v3.submission_id})),
            (70, 504, [late, rejected], frozenset()),
            (130, 505, [v2, held], frozenset()),
            (190, 506, [stale], frozenset()),
        ]
        skip = (150, 507, 505)  # closed_at offset, index, carried round
        inserted: set[int] = set()
        skipped = False
        synced_pins = 0
        for tick in range(0, 240, 6):
            now = _T0 + timedelta(hours=tick)
            for offset, index, seated, unscored in schedule:
                if index not in inserted and _T0 + timedelta(hours=offset) <= now:
                    await _round(
                        session_maker,
                        index=index,
                        scored_at=_T0 + timedelta(hours=offset),
                        subs=seated,
                        unscored=unscored,
                    )
                    inserted.add(index)
            if not skipped and _T0 + timedelta(hours=skip[0]) <= now:
                await _skip(
                    session_maker,
                    index=skip[1],
                    carried_from=skip[2],
                    closed_at=_T0 + timedelta(hours=skip[0]),
                )
                skipped = True
            before = len(replayed)
            await _sync(session_maker, now)
            synced_pins += sum(replayed[before:])
            assert await _recorded(session_maker) == await _full_replay(
                session_maker, now
            ), f"tick at T0+{tick}h"
        recorded = await _recorded(session_maker)
        # ferdie was paid before its hold (T0+40h) was placed.
        assert set(recorded) == {
            v1.submission_id,
            v2.submission_id,
            held.submission_id,
            rejected.submission_id,
            late.submission_id,
            stale.submission_id,
        }
        # One initial full replay, then only new pins: never the whole lane.
        state = await _state(session_maker)
        assert state is not None and state.full_replays == 1
        assert state.last_full_replay_reason == "initial"
        assert state.paying_pins == 36
        assert synced_pins == 36

    async def test_an_unchanged_tick_replays_nothing_even_after_a_restart(
        self, session_maker: async_sessionmaker[AsyncSession], replayed: list[int]
    ) -> None:
        await _paid_lane(session_maker)
        gen = await _miner(session_maker, salt="steady")
        await _round(
            session_maker, index=500, scored_at=_T0 + timedelta(hours=2), subs=[gen]
        )
        await _sync(session_maker, _NOW)
        assert replayed == [36]
        # The watermark is in the database, so a new process (nothing in
        # memory) starts from it: no replay at all.
        await _sync(session_maker, _NOW)
        await _sync(session_maker, _NOW + timedelta(minutes=1))
        assert replayed == [36]
        await _pin(session_maker, epoch=2000, at=_NOW + timedelta(minutes=2))
        await _sync(session_maker, _NOW + timedelta(minutes=3))
        assert replayed == [36, 1]
        state = await _state(session_maker)
        assert state is not None
        assert state.processed_through == _NOW + timedelta(minutes=2)
        assert state.full_replays == 1 and state.paying_pins == 37
        assert state.last_advance_pins == 1
        row = await _row(session_maker, gen)
        assert row is not None and row.first_paid_at == _T0 + timedelta(hours=7)

    async def test_a_late_round_before_the_watermark_replays_history(
        self, session_maker: async_sessionmaker[AsyncSession], replayed: list[int]
    ) -> None:
        """A round committed after a tick processed later pins (its scored_at
        predates them) changes their ledgers: replay the history again."""
        await _paid_lane(session_maker)
        gen = await _miner(session_maker, salt="late-round")
        await _sync(session_maker, _NOW)
        assert await _recorded(session_maker) == {}
        await _round(
            session_maker, index=500, scored_at=_T0 + timedelta(hours=2), subs=[gen]
        )
        await _sync(session_maker, _NOW)
        assert replayed == [36, 36]
        assert await _recorded(session_maker) == await _full_replay(session_maker, _NOW)
        assert (await _recorded(session_maker))[gen.submission_id] == (
            _T0 + timedelta(hours=7),
            500,
        )
        state = await _state(session_maker)
        assert state is not None and state.full_replays == 2
        assert state.last_full_replay_reason == "history_changed"

    async def test_a_round_committed_during_a_replay_is_not_skipped(
        self,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The fingerprint is taken before the replay reads: a backdated round
        that commits mid-replay forces the next tick's full replay."""
        await _paid_lane(session_maker)
        gen = await _miner(session_maker, salt="mid-replay")
        await _sync(session_maker, _NOW)
        await _pin(session_maker, epoch=2000, at=_NOW + timedelta(minutes=1))
        real = releases_mod._replay_first_paid
        calls: list[int] = []

        async def racing(
            session: AsyncSession, pins: list[datetime]
        ) -> dict[UUID, releases_mod.FirstPaid]:
            calls.append(len(pins))
            if len(calls) == 1:
                await _round(
                    session_maker,
                    index=500,
                    scored_at=_T0 + timedelta(hours=2),
                    subs=[gen],
                )
            return await real(session, pins)

        monkeypatch.setattr(releases_mod, "_replay_first_paid", racing)
        await _sync(session_maker, _NOW + timedelta(minutes=2))
        assert await _recorded(session_maker) == {}
        await _sync(session_maker, _NOW + timedelta(minutes=3))
        assert calls == [1, 37]
        assert (await _recorded(session_maker))[gen.submission_id] == (
            _T0 + timedelta(hours=7),
            500,
        )
        state = await _state(session_maker)
        assert state is not None
        assert state.last_full_replay_reason == "history_changed"

    async def test_a_pin_committed_after_the_pin_scan_is_replayed(
        self,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """A backdated pin that commits right after the first pin scan, before
        the fingerprint, is read by the second scan and replayed."""
        await _settings_revision(
            session_maker, mode="enforce", at=_T0 - timedelta(days=1)
        )
        gen = await _miner(session_maker, salt="late-pin")
        await _round(
            session_maker, index=500, scored_at=_T0 + timedelta(hours=2), subs=[gen]
        )
        await _pin(session_maker, epoch=1, at=_T0)
        await _sync(session_maker, _T0 + timedelta(hours=1))
        await _pin(session_maker, epoch=3, at=_T0 + timedelta(hours=5))
        real = releases_mod._paying_pins
        scans: list[int] = []

        async def racing(
            session: AsyncSession, *, now: datetime, after: datetime | None = None
        ) -> tuple[list[datetime], datetime | None]:
            result = await real(session, now=now, after=after)
            scans.append(len(result[0]))
            if len(scans) == 1:
                await _pin(session_maker, epoch=2, at=_T0 + timedelta(hours=3))
            return result

        monkeypatch.setattr(releases_mod, "_paying_pins", racing)
        await _sync(session_maker, _T0 + timedelta(hours=6))
        assert scans == [1, 2]
        assert (await _recorded(session_maker))[gen.submission_id] == (
            _T0 + timedelta(hours=3),
            500,
        )

    async def test_a_round_re_dated_in_place_replays_history(
        self, session_maker: async_sessionmaker[AsyncSession], replayed: list[int]
    ) -> None:
        await _paid_lane(session_maker)
        gen = await _miner(session_maker, salt="re-dated")
        await _round(
            session_maker, index=500, scored_at=_T0 + timedelta(hours=20), subs=[gen]
        )
        await _sync(session_maker, _NOW)
        assert (await _recorded(session_maker))[gen.submission_id][0] == (
            _T0 + timedelta(hours=25)
        )
        # Same count and round index; only the timestamp moves.
        async with session_maker() as session, session.begin():
            rnd = await session.get(GeneratorRound, 500)
            assert rnd is not None
            rnd.scored_at = _T0 + timedelta(hours=2)
        await _sync(session_maker, _NOW)
        assert replayed == [36, 36]
        assert await _recorded(session_maker) == await _full_replay(session_maker, _NOW)
        assert (await _recorded(session_maker))[gen.submission_id][0] == (
            _T0 + timedelta(hours=7)
        )

    async def test_a_cleared_copy_hold_moves_first_paid_earlier(
        self, session_maker: async_sessionmaker[AsyncSession], replayed: list[int]
    ) -> None:
        await _paid_lane(session_maker)
        gen = await _miner(
            session_maker, salt="cleared", copy_held_at=_T0 + timedelta(hours=1)
        )
        await _round(
            session_maker, index=500, scored_at=_T0 + timedelta(hours=2), subs=[gen]
        )
        await _sync(session_maker, _NOW)
        assert await _recorded(session_maker) == {}
        async with session_maker() as session, session.begin():
            sub = await session.get(GeneratorSubmission, gen.submission_id)
            assert sub is not None
            sub.copy_held_at = None
        await _sync(session_maker, _NOW)
        assert replayed == [36, 36]
        assert (await _recorded(session_maker))[gen.submission_id] == (
            _T0 + timedelta(hours=7),
            500,
        )

    @pytest.mark.parametrize("seen_while_held", [False, True])
    async def test_a_review_hold_is_never_paid_time_whenever_ticks_ran(
        self,
        session_maker: async_sessionmaker[AsyncSession],
        replayed: list[int],
        seen_while_held: bool,
    ) -> None:
        """Held over the pins at T0+13h and T0+19h: a tick during the hold and
        one that sees it only afterwards record what a full replay finds."""
        await _paid_lane(session_maker)
        gen = await _miner(session_maker, salt="reviewed")
        await _round(
            session_maker, index=500, scored_at=_T0 + timedelta(hours=8), subs=[gen]
        )
        if not seen_while_held:
            await _sync(session_maker, _T0 + timedelta(hours=8, minutes=30))
        await _review(session_maker, gen, "hold_for_review", hours=9)
        if seen_while_held:
            await _sync(session_maker, _T0 + timedelta(hours=14))
            assert await _recorded(session_maker) == {}
        await _review(session_maker, gen, "clear_copy_hold", hours=20)
        await _sync(session_maker, _NOW)
        # Only a hold that a processed tick saw makes the history change.
        assert replayed[-1] == (36 if seen_while_held else 34)
        recorded = await _recorded(session_maker)
        assert recorded == {gen.submission_id: (_T0 + timedelta(hours=25), 500)}
        assert recorded == await _full_replay(session_maker, _NOW)

    async def test_a_held_replacement_gives_no_grace_even_once_cleared(
        self, session_maker: async_sessionmaker[AsyncSession]
    ) -> None:
        await _paid_lane(session_maker)
        old = await _miner(session_maker, salt="before")
        await _round(
            session_maker, index=500, scored_at=_T0 + timedelta(hours=8), subs=[old]
        )
        async with session_maker() as session, session.begin():
            row = await session.get(GeneratorSubmission, old.submission_id)
            assert row is not None
            row.status = "superseded"
        new = await _miner(
            session_maker, salt="after", submitted_at=_T0 + timedelta(hours=10)
        )
        await _review(session_maker, new, "hold_for_review", hours=11)
        await _review(session_maker, new, "clear_copy_hold", hours=20)
        assert await _full_replay(session_maker, _NOW) == {
            old.submission_id: (_T0 + timedelta(hours=25), 500)
        }

    async def test_a_hold_placed_after_the_watermark_needs_no_replay(
        self, session_maker: async_sessionmaker[AsyncSession], replayed: list[int]
    ) -> None:
        """A hold dated after every processed pin changes no past ledger."""
        await _paid_lane(session_maker)
        gen = await _miner(session_maker, salt="held-later")
        await _round(
            session_maker, index=500, scored_at=_T0 + timedelta(hours=2), subs=[gen]
        )
        await _sync(session_maker, _NOW)
        async with session_maker() as session, session.begin():
            sub = await session.get(GeneratorSubmission, gen.submission_id)
            assert sub is not None
            sub.copy_held_at = _NOW
        await _sync(session_maker, _NOW)
        assert replayed == [36]
        row = await _row(session_maker, gen)
        assert row is not None and row.first_paid_at == _T0 + timedelta(hours=7)
        assert row.paid_release_at is None  # the hold still stops its clock

    async def test_admin_view_shows_the_watermark(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        _install(app, session_maker)
        assert (await client.get(_RELEASES, headers=_ADMIN)).json()[
            "payment_replay"
        ] is None
        await _paid_lane(session_maker)
        await _sync(session_maker, _NOW)
        replay = (await client.get(_RELEASES, headers=_ADMIN)).json()["payment_replay"]
        assert replay["full_replays"] == 1
        assert replay["last_full_replay_reason"] == "initial"
        assert replay["last_full_replay_pins"] == 36 == replay["paying_pins"]
        assert replay["processed_through"] is not None


class TestSupersededGraceMatchesTheLedger:
    """#3747: a superseded generator stays paid only through a direct
    single-hop upgrade. The replay must agree with the real ledger."""

    async def test_replay_matches_build_round_ledger_at_every_pin(
        self, session_maker: async_sessionmaker[AsyncSession]
    ) -> None:
        """Uploads (which supersede), qualifications, rounds and a rejection
        happen in time order; at every paying pin the real
        ``build_round_ledger`` says who it paid. The incremental sync and the
        full replay must record exactly those first payments; a from-scratch
        replay may only miss one whose past state Platform cannot know (erin),
        the direction that never releases early."""
        await _paid_lane(session_maker)
        settings = GeneratorCompetitionSettings.model_validate(
            _settings(mode="enforce")
        )
        resolved = ResolvedSettings(
            settings=settings, revision=1, checksum="x", valid=True
        )
        h = lambda hours: _T0 + timedelta(hours=hours)  # noqa: E731
        subs: dict[str, tuple[_Sub, UUID]] = {}

        async def upload(key: str, owner: str, hotkey: str, at: datetime) -> None:
            sub = _Sub(key, f"coldkey:{owner}", hotkey, qualified=False)
            sid = uuid4()
            async with session_maker() as session, session.begin():
                row = _ledger_row(sub, sid)
                row.submitted_at = at
                session.add(row)
                await session.flush()
                await supersede_active(session, miner_hotkey=hotkey, keep=sid, now=at)
            subs[key] = (sub, sid)

        async def qualify(key: str, at: datetime) -> None:
            async with session_maker() as session, session.begin():
                row = await session.get(GeneratorSubmission, subs[key][1])
                assert row is not None
                row.qualified_at = at

        async def score(index: int, keys: list[str], at: datetime) -> None:
            rnd, verdicts = _ledger_round(
                index,
                at,
                [
                    (f"c{i}", subs[k][1], subs[k][0], 0.8, True)
                    for i, k in enumerate(keys)
                ],
            )
            async with session_maker() as session, session.begin():
                session.add(rnd)
                await session.flush()
                session.add_all(verdicts)

        async def reject(key: str, at: datetime) -> None:
            async with session_maker() as session, session.begin():
                row = await session.get(GeneratorSubmission, subs[key][1])
                assert row is not None
                row.status = "rejected"
                await restore_superseded(session, row, now=at)

        events: list[tuple[datetime, Any]] = [
            # alice: paid while active; superseded later.
            (h(-24), lambda: upload("S1", "alice", "5Alice", h(-24))),
            (h(0), lambda: qualify("S1", h(0))),
            (h(2), lambda: score(500, ["S1"], h(2))),
            (h(10), lambda: upload("A1", "alice", "5Alice", h(10))),
            # bob: first paid under single-hop grace (A2 uploaded mid-round).
            (h(-24), lambda: upload("S2", "bob", "5Bob", h(-24))),
            (h(0), lambda: qualify("S2", h(0))),
            (h(49), lambda: upload("A2", "bob", "5Bob", h(49))),
            (h(50), lambda: score(501, ["S2"], h(50))),
            # carol: two rounds finish after her upgrade before any pin: no grace.
            (h(-24), lambda: upload("S3", "carol", "5Carol", h(-24))),
            (h(0), lambda: qualify("S3", h(0))),
            (h(-24), lambda: upload("F", "filler", "5Filler", h(-24))),
            (h(0), lambda: qualify("F", h(0))),
            (h(58), lambda: upload("A3", "carol", "5Carol", h(58))),
            (h(60), lambda: score(502, ["S3"], h(60))),
            (h(61), lambda: score(503, ["F"], h(61))),
            (h(62), lambda: score(504, ["F"], h(62))),
            # dave: chained S4 -> A4 -> N4 before the first pin: no grace.
            (h(-24), lambda: upload("S4", "dave", "5Dave", h(-24))),
            (h(0), lambda: qualify("S4", h(0))),
            (h(68), lambda: upload("A4", "dave", "5Dave", h(68))),
            (h(70), lambda: score(505, ["S4"], h(70))),
            (h(71), lambda: upload("N4", "dave", "5Dave", h(71))),
            # erin: paid under grace at 85h, then A5 is rejected and S5
            # restored (re-qualifying from scratch): Platform keeps no status
            # history, so the replay cannot see that grace.
            (h(-24), lambda: upload("S5", "erin", "5Erin", h(-24))),
            (h(0), lambda: qualify("S5", h(0))),
            (h(78), lambda: upload("A5", "erin", "5Erin", h(78))),
            (h(80), lambda: score(506, ["S5"], h(80))),
            (h(88), lambda: reject("A5", h(88))),
        ]
        events.sort(key=lambda event: event[0])
        truth: dict[UUID, datetime] = {}
        pending = list(events)
        synced_now = _T0
        for i in range(36):
            pin_at = h(1 + 6 * i)
            while pending and pending[0][0] <= pin_at:
                await pending.pop(0)[1]()
            async with session_maker() as session:
                ledger = await build_round_ledger(
                    session, resolved=resolved, now=pin_at
                )
            for entry in ledger.entries:
                if entry.weight_eligible:
                    truth.setdefault(entry.submission_id, pin_at)
            await _sync(session_maker, pin_at)
            synced_now = pin_at
        assert not pending
        sid = {key: value[1] for key, value in subs.items()}
        assert truth == {
            sid["S1"]: h(7),
            sid["S2"]: h(55),
            sid["F"]: h(61),
            sid["S5"]: h(85),
        }
        recorded = {k: v[0] for k, v in (await _recorded(session_maker)).items()}
        full = {
            k: v[0] for k, v in (await _full_replay(session_maker, synced_now)).items()
        }
        # The tick-by-tick sync records exactly what the ledger paid, at the
        # same pins: each tick replays against the state as it stood then.
        assert recorded == truth
        # A from-scratch replay (the backfill, or after history changed) sees
        # only today's statuses: it misses erin's grace, and nothing else. A
        # recorded payment is never un-recorded, so a later full replay keeps
        # erin's on record.
        assert full == {k: v for k, v in truth.items() if k != sid["S5"]}

    async def test_a_stale_newer_owner_round_still_ends_the_grace(
        self, session_maker: async_sessionmaker[AsyncSession]
    ) -> None:
        """The ledger's owner-latest round counts every scored round from the
        window's ``first`` on, stale columns included: an old carried source
        pulls ``first`` back, so the owner's stale newer round ends a carried
        superseded column's grace in both the ledger and the replay."""
        await _settings_revision(
            session_maker, mode="enforce", at=_T0 - timedelta(days=30)
        )
        settings = GeneratorCompetitionSettings.model_validate(
            _settings(mode="enforce")
        )
        resolved = ResolvedSettings(
            settings=settings, revision=1, checksum="x", valid=True
        )
        owner = "coldkey:zed"
        old = _Sub("Z-old", owner, "5ZedOld", qualified=True)
        s6 = _Sub("Z-s6", owner, "5Zed", qualified=True)
        a6 = _Sub("Z-a6", owner, "5Zed", qualified=False)
        ids = {sub.key: uuid4() for sub in (old, s6, a6)}
        async with session_maker() as session, session.begin():
            for sub, hours_ago in ((old, 24 * 25), (s6, 24 * 25)):
                row = _ledger_row(sub, ids[sub.key])
                row.submitted_at = _T0 - timedelta(hours=hours_ago)
                row.qualified_at = _T0 - timedelta(days=24)
                session.add(row)
            replacement = _ledger_row(a6, ids["Z-a6"])
            replacement.submitted_at = _T0 - timedelta(hours=2)
            session.add(replacement)
            await session.flush()
            await supersede_active(
                session, miner_hotkey="5Zed", keep=ids["Z-a6"], now=_T0
            )
        rounds = [
            # s6's column, carried forward by a skip just before the pin.
            _ledger_round(
                300, _T0 - timedelta(days=20), [("c0", ids["Z-s6"], s6, 0.8, True)]
            ),
            # The owner's newer column on another hotkey: stale by the pin.
            _ledger_round(
                350, _T0 - timedelta(days=9), [("c0", ids["Z-old"], old, 0.8, True)]
            ),
        ]
        async with session_maker() as session, session.begin():
            for rnd, verdicts in rounds:
                session.add(rnd)
                await session.flush()
                session.add_all(verdicts)
        await _skip(
            session_maker,
            index=360,
            carried_from=300,
            closed_at=_T0 - timedelta(hours=1),
        )
        await _pin(session_maker, epoch=1, at=_T0)
        async with session_maker() as session:
            ledger = await build_round_ledger(session, resolved=resolved, now=_T0)
        live = {e.submission_id for e in ledger.entries if e.weight_eligible}
        replayed = set(await _full_replay(session_maker, _NOW))
        assert ids["Z-s6"] not in live
        assert replayed == live
