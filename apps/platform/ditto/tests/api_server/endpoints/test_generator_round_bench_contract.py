"""Generator rounds freeze their bench contract when they open.

A round runs at the active benchmark version when that version has a round
contract (``GENERATOR_ROUND_BENCH_VERSIONS``) and a validator can run it, at
the newest round contract below it otherwise, and is void when no validator
can run any. The version is frozen on the round row: an activation mid-round
never moves its tickets, jobs or capability routing.

The round contracts are the pack grading policies v13 and v14
(``challenge.SupportedGradingBenchVersions``): a v14 round accepts v13 and v14
packs, each column graded at the policy its pack declares.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

import ditto.api_server.endpoints.validator_generator_round as lane_mod
import ditto.api_server.generator_rounds as rounds_mod
from ditto.api_models.generator_round_validator import (
    GENERATOR_ROUND_BENCH_VERSIONS,
    LEGACY_ROUND_BENCH_VERSION,
    MAX_ROUND_COLUMN_CASES,
)
from ditto.api_models.private_dataset import PrivateDatasetRequest
from ditto.api_server.generator_competition import load_settings
from ditto.api_server.generator_rounds import (
    OPEN_DEFERRED_KEY,
    ROUND_OPEN_CAPACITY_GRACE,
    advance_rounds,
    get_round,
    round_bench_version,
    round_capable_validators,
    round_column_capacity,
)
from ditto.db.models import GeneratorRound
from ditto.tests.api_server.endpoints.test_generator_rounds import (
    _ADMIN,
    _ROUNDS_URL,
    _SCORER,
    _VALIDATOR,
    _advance,
    _apply_settings,
    _install,
    _patch_lane,
    _patch_panel,
    _position,
    _qualify_all,
    _register_default,
    _seed_agent,
)
from ditto.tests.db.queries.test_benchmark_rollout import _heartbeat

_PREVIEW_URL = f"{_ROUNDS_URL}/preview"


class _Fleet:
    """The active version, which round versions a validator can run, how many
    validators can, and which grading policies the generator scorer grades
    (``scorer_versions``; the explicit advertisement is covered on its own
    below)."""

    def __init__(
        self,
        monkeypatch: pytest.MonkeyPatch,
        *,
        active: int,
        validators: int = 3,
        scorer_versions: tuple[int, ...] = (13, 14),
    ) -> None:
        self.active = active
        self.capable: set[int] = {13, 14}
        self.validators = validators
        self.scorer_versions = scorer_versions
        self.capacity_versions: list[int] = []
        self.pin_calls = 0

        async def _active(_session: AsyncSession, **_: Any) -> int:
            return self.active

        async def _capable(
            _session: AsyncSession, *, bench_version: int, **_: Any
        ) -> int:
            return self.validators if bench_version in self.capable else 0

        def _scorer_refusal(_scorer: Any, bench_version: int) -> str | None:
            if bench_version in self.scorer_versions:
                return None
            return f"generator scorer grades {self.scorer_versions}"

        monkeypatch.setattr(rounds_mod, "version_refusal", _scorer_refusal)
        monkeypatch.setattr(
            rounds_mod, "grading_versions", lambda _scorer: self.scorer_versions
        )

        def _capacity(_heartbeat: Any, *, now: datetime, bench_version: int) -> Any:
            del now
            self.capacity_versions.append(bench_version)
            return MAX_ROUND_COLUMN_CASES if bench_version in self.capable else None

        monkeypatch.setattr(rounds_mod, "active_bench_version", _active)
        monkeypatch.setattr(rounds_mod, "round_capable_validators", _capable)
        # After _patch_lane, which stubs the capacity without a version.
        self._capacity = _capacity

    def install_lane(self, monkeypatch: pytest.MonkeyPatch) -> None:
        import ditto.api_server.v13_scorer_cohort as cohort_mod

        _patch_lane(monkeypatch)
        monkeypatch.setattr(lane_mod, "_round_column_capacity", self._capacity)

        async def _pin(*_args: Any, **_kwargs: Any) -> bool:
            # The V13 scorer pin refuses this validator: a v13 round cannot
            # lease to it, a v14 round never consults the pin.
            self.pin_calls += 1
            return False

        monkeypatch.setattr(cohort_mod, "pinned_validator_allowed", _pin)


async def _open_round(
    client: httpx.AsyncClient,
    maker: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> list[UUID]:
    """Commit and open round 3 (epochs 12..15) with a three-agent panel."""
    await _apply_settings(client, validator_rounds_enabled=True)
    agents = [await _seed_agent(maker, rank) for rank in range(3)]
    _patch_panel(monkeypatch, agents)
    await _register_default(client)
    await _qualify_all(maker)
    await _advance(maker, 9)
    await _advance(maker, 12)
    return agents


async def _round(maker: async_sessionmaker[AsyncSession]) -> GeneratorRound:
    async with maker() as session:
        row = await get_round(session, 3)
    assert row is not None
    return row


def _download(job: dict[str, Any]) -> dict[str, Any]:
    request = PrivateDatasetRequest(
        validator_hotkey=_VALIDATOR.ss58_address,
        dataset_sha256=job["dataset_sha256"],
        deadline=datetime.fromisoformat(job["deadline"]),
        nonce=uuid4(),
        requested_at=datetime.now(UTC),
        signature="0" * 128,
    )
    request.signature = _VALIDATOR.sign(
        request.signing_message(UUID(job["agent_id"]))
    ).hex()
    return request.model_dump(mode="json")


class TestRoundBenchContract:
    async def test_active_version_without_a_round_contract_falls_back(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """A version with no pack grading policy (v21 today) keeps rounds on
        the newest round contract below it, and the round says why."""
        assert GENERATOR_ROUND_BENCH_VERSIONS == (13, 14, 15, 16, 17, 18, 19, 20)
        _install(app, session_maker)
        fleet = _Fleet(
            monkeypatch,
            active=21,
            scorer_versions=(13, 14, 15, 16, 17, 18, 19, 20),
        )
        fleet.capable = {13, 14, 15, 16, 17, 18, 19, 20}
        await _open_round(client, session_maker, monkeypatch)
        row = await _round(session_maker)
        assert row.status == "generating" and row.bench_version == 20
        contract = (row.generation or {})["bench_contract"]
        assert contract["active_version"] == 21 and contract["bench_version"] == 20
        assert "v21 has no generator-round contract" in contract["reason"]

    async def test_a_round_is_void_when_no_validator_can_run_any_contract(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Only once the capacity grace has run out: the round voids with an
        infra reason and never reaches the scorer."""
        _install(app, session_maker)
        fleet = _Fleet(monkeypatch, active=13)
        fleet.capable = set()
        await _commit_round(client, session_maker, monkeypatch)
        start = datetime.now(UTC)
        await _tick(session_maker, 12, start)
        await _tick(session_maker, 12, start + ROUND_OPEN_CAPACITY_GRACE)
        row = await _round(session_maker)
        assert row.status == "void" and row.bench_version is None
        assert row.void_reason is not None
        assert row.void_reason.startswith(
            "infra: no generator-round contract can run at active bench v13"
        )
        assert "no validator can run a" in row.void_reason
        assert "did not recover within 10 minutes" in row.void_reason
        # A void round never reaches the scorer.
        work = (
            await client.get("/api/v1/generator-scorer/round-work", headers=_SCORER)
        ).json()
        assert work.get("work") is None


async def _commit_round(
    client: httpx.AsyncClient,
    maker: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
    **settings: Any,
) -> list[UUID]:
    """Commit round 3 (epochs 12..15) with a three-agent panel, unopened."""
    await _apply_settings(client, validator_rounds_enabled=True, **settings)
    agents = [await _seed_agent(maker, rank) for rank in range(3)]
    _patch_panel(monkeypatch, agents)
    await _register_default(client)
    await _qualify_all(maker)
    await _advance(maker, 9)
    return agents


async def _tick(
    maker: async_sessionmaker[AsyncSession], epoch: int, now: datetime
) -> list[str]:
    async with maker() as session, session.begin():
        resolved = await load_settings(session)
        out = await advance_rounds(
            session, resolved=resolved, position=_position(epoch), now=now
        )
    return out.actions


class TestRoundOpenCapacityGrace:
    """Round 25984 voided the instant it opened because, at that one tick, no
    validator held a fresh heartbeat for the V13 cohort; the fleet was back
    seconds later. Validator capacity alone now defers the opening."""

    async def test_a_deferred_round_whose_epoch_ends_voids_as_infra(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The seed binds the opening epoch's boundary: a round still deferred
        when the next epoch fires cannot open, and that is a fleet failure."""
        _install(app, session_maker)
        fleet = _Fleet(monkeypatch, active=13)
        fleet.capable = set()
        await _commit_round(client, session_maker, monkeypatch)
        start = datetime.now(UTC)
        await _tick(session_maker, 12, start)
        fleet.capable = {13, 14}
        await _tick(session_maker, 13, start + timedelta(minutes=1))
        row = await _round(session_maker)
        assert row.status == "void" and row.seed is None
        assert (row.void_reason or "").startswith(
            "infra: round opening epoch was missed while waiting for validator "
            "capacity since " + start.isoformat()
        )

    async def test_a_scorer_that_grades_no_round_contract_still_voids_at_once(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Only validator capacity defers: a scorer refusal is not a fleet gap
        that a later tick of this epoch can be expected to close."""
        _install(app, session_maker)
        _Fleet(monkeypatch, active=13, scorer_versions=())
        await _commit_round(client, session_maker, monkeypatch)
        await _tick(session_maker, 12, datetime.now(UTC))
        row = await _round(session_maker)
        assert row.status == "void"
        assert OPEN_DEFERRED_KEY not in (row.generation or {})
        assert (row.void_reason or "").startswith(
            "no generator-round contract can run at active bench v13"
        )

    async def test_below_quorum_with_no_fallback_defers_too(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """A quorum shortfall is validator capacity as well; the quorum itself
        is unchanged, so the round opens only once enough validators can."""
        _install(app, session_maker)
        fleet = _Fleet(monkeypatch, active=14, validators=1)
        fleet.capable = {14}
        await _commit_round(client, session_maker, monkeypatch, min_round_validators=3)
        start = datetime.now(UTC)
        await _tick(session_maker, 12, start)
        row = await _round(session_maker)
        assert row.status == "committed"
        assert (
            "below min_round_validators 3"
            in ((row.generation or {})[OPEN_DEFERRED_KEY]["reason"])
        )
        fleet.validators = 3
        await _tick(session_maker, 12, start + timedelta(minutes=1))
        row = await _round(session_maker)
        assert row.status == "generating" and row.bench_version == 14


class TestRoundSwitchQuorum:
    """Rounds switch to a newer bench version only once
    ``min_round_validators`` validators can run it, mirroring the agent
    rollout's ``SCORING_QUORUM`` of distinct desired-version validators."""

    async def test_the_quorum_is_an_operator_setting(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _install(app, session_maker)
        _Fleet(monkeypatch, active=14, validators=1)
        await _apply_settings(
            client, validator_rounds_enabled=True, min_round_validators=1
        )
        preview = (await client.get(_PREVIEW_URL, headers=_ADMIN)).json()
        assert preview["bench_contract"]["bench_version"] == 14
        assert preview["bench_contract"]["min_round_validators"] == 1


class TestScorerGradingVersionLease:
    async def test_a_v14_round_voids_for_a_scorer_that_grades_only_v13(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """At lease, the polling scorer's own advertisement decides: one that
        lists no grading versions is v13-only, so a v14 round voids with an
        infra reason rather than being generated on the wrong policies."""
        _install(app, session_maker)
        _Fleet(monkeypatch, active=14)
        await _open_round(client, session_maker, monkeypatch)
        assert (await _round(session_maker)).bench_version == 14
        # Real matching at lease (the fleet stubbed it for the open).
        from ditto.api_server import generator_scorer_capability as capability_mod

        monkeypatch.setattr(
            rounds_mod, "version_refusal", capability_mod.version_refusal
        )
        resp = await client.get(
            "/api/v1/generator-scorer/round-work",
            headers=_SCORER,
            params={"scorer_id": "scorer-old", "scorer_version": "challenge-scorer/5"},
        )
        assert resp.status_code == 200 and resp.json()["work"] is None
        row = await _round(session_maker)
        assert row.status == "void"
        assert (row.void_reason or "").startswith("infra: generator scorer scorer-old")
        assert "treated as v13-only" in (row.void_reason or "")


def test_a_round_without_a_frozen_version_ran_at_v13() -> None:
    legacy = GeneratorRound(bench_version=None)
    assert round_bench_version(legacy) == LEGACY_ROUND_BENCH_VERSION == 13
    assert round_bench_version(GeneratorRound(bench_version=14)) == 14


def _round_heartbeat(hotkey: str, now: datetime, versions: list[int]) -> Any:
    heartbeat = _heartbeat(hotkey, now, versions=versions, protocol_version=18)
    assert heartbeat.capabilities is not None
    heartbeat.capabilities["sandbox_memory_limit"] = True
    scorer = heartbeat.capabilities["scorer_benchmarks"]
    scorer["generator_rounds"] = True
    scorer["generator_round_max_cases"] = 80
    return heartbeat


def test_round_capacity_requires_the_scorer_round_mode_for_the_version() -> None:
    """A scorer verified for v14 runs a v14 round only when its round mode
    advertises v14; one advertising no round versions runs only v13 rounds."""
    now = datetime.now(UTC).replace(microsecond=0)
    legacy_mode = _round_heartbeat("5" + "E" * 47, now, [7, 13, 14])
    assert round_column_capacity(legacy_mode, now=now, bench_version=14) is None
    assert round_column_capacity(legacy_mode, now=now, bench_version=13) == 80
    v14_mode = _round_heartbeat("5" + "E" * 47, now, [7, 13, 14])
    assert v14_mode.capabilities is not None
    v14_mode.capabilities["scorer_benchmarks"]["generator_round_bench_versions"] = [
        13,
        14,
    ]
    assert round_column_capacity(v14_mode, now=now, bench_version=13) == 80
    assert round_column_capacity(v14_mode, now=now, bench_version=14) == 80
    v13_mode = _round_heartbeat("5" + "E" * 47, now, [7, 13, 14])
    assert v13_mode.capabilities is not None
    v13_mode.capabilities["scorer_benchmarks"]["generator_round_bench_versions"] = [13]
    assert round_column_capacity(v13_mode, now=now, bench_version=14) is None


async def test_capable_validators_count_by_version_and_v13_pin(
    session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    import ditto.api_server.v13_scorer_cohort as cohort_mod

    now = datetime.now(UTC).replace(microsecond=0)
    session.add(_round_heartbeat("5" + "D" * 47, now, [7, 13]))
    await session.flush()
    assert (
        await round_capable_validators(
            session, bench_version=13, cases_per_column=40, now=now
        )
        == 1
    )
    assert (
        await round_capable_validators(
            session, bench_version=14, cases_per_column=40, now=now
        )
        == 0
    )
    # A column larger than the scorer runs does not count.
    assert (
        await round_capable_validators(
            session, bench_version=13, cases_per_column=81, now=now
        )
        == 0
    )

    async def _refuse(*_args: Any, **_kwargs: Any) -> bool:
        return False

    monkeypatch.setattr(cohort_mod, "pinned_validator_allowed", _refuse)
    assert (
        await round_capable_validators(
            session, bench_version=13, cases_per_column=40, now=now
        )
        == 0
    )
