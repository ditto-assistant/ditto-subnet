"""Unit tests for :mod:`ditto.api_server.endpoints.scoring`.

Exercises ``GET /scoring/scores`` against a real Postgres with the chain
permit-check mocked. The ledger read + ordering is covered at the query level in
``tests/db/queries/test_scores.py``; here we assert the endpoint's auth gate and
wire shape.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID, uuid4

import bittensor
import httpx
import pytest
from fastapi import FastAPI, HTTPException
from sqlalchemy import select
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
)

import ditto.api_server.endpoints.scoring as scoring_mod
from ditto.api_models.agent_status import AgentStatus
from ditto.api_models.continual_retest_settings import ContinualRetestSettings
from ditto.api_models.validator import CrownGateMarker, LedgerResponse
from ditto.api_server.dependencies import get_chain_client, get_session
from ditto.api_server.middleware.error_envelope import ERROR_CODE_VALIDATOR_AUTH
from ditto.api_server.validator_nonce_janitor import ValidatorNonceJanitor
from ditto.chain.errors import ChainConnectionError
from ditto.chain.models import EpochSchedule, NeuronInfo
from ditto.db.models import (
    Agent,
    BenchmarkRollout,
    ContinualRetestSettingsRevision,
    Score,
    ValidatorHeartbeat,
)
from ditto.db.queries.confirmation_scores import (
    ConfirmationSeedScore,
    append_confirmation_scores,
)
from ditto.db.queries.scores import upsert_score
from ditto.db.queries.validator_auth import VALIDATOR_NONCE_EXPIRY_MARGIN

_KEYPAIR = bittensor.Keypair.create_from_uri("//Alice")
_BOB = bittensor.Keypair.create_from_uri("//Bob")
_VALIDATOR_HOTKEY = _KEYPAIR.ss58_address
# SS58-shaped witnesses that sort below and above every fixture hotkey, so the
# fixture validator stays the lower-median row of a full quorum.
_QUORUM_WITNESSES = ("5" + "1" * 47, "5" + "z" * 47)

_MINER = "5DhaT8U7LVwnnJNUU8VL1XEipicatoaDVVq7cHo227gogVZm"
_MINER_B = "5FHneW46xGXgs5mUiveU4sbTyGBzmstUspZC92UhjJM694ty"
_AUTH_HEADER = {"X-Validator-Hotkey": _VALIDATOR_HOTKEY}
# The era the ledger serves. It used to be left implicit: the fixtures took
# ``upsert_score``'s old default of 2 and an empty database resolves its active
# version to the same number, so the two agreed by accident. Neither is true
# now -- the floor refuses a v2 score outright -- so the era is written down,
# and the activated rollout that makes it the answer to "which version is
# authoritative" is planted below.
_BENCH_VERSION = 7


@pytest.mark.asyncio
async def test_protocol_28_requester_cannot_read_capped_pin() -> None:
    now = datetime.now(UTC)
    heartbeat_get = AsyncMock(
        return_value=SimpleNamespace(protocol_version=28, seen_at=now)
    )
    session = cast(AsyncSession, SimpleNamespace(get=heartbeat_get))
    ledger = LedgerResponse(entries=[], count=0, statistical_band_mode="capped")

    with pytest.raises(HTTPException) as rejected:
        await scoring_mod._require_statistical_cap_requester(
            session, _VALIDATOR_HOTKEY, ledger, now=now
        )
    assert rejected.value.status_code == 428

    heartbeat_get.return_value.protocol_version = 29
    assert (
        await scoring_mod._require_statistical_cap_requester(
            session, _VALIDATOR_HOTKEY, ledger, now=now
        )
        is ledger
    )


@pytest.mark.asyncio
async def test_protocol_33_requester_cannot_read_gated_pin() -> None:
    now = datetime.now(UTC)
    heartbeat_get = AsyncMock(
        return_value=SimpleNamespace(protocol_version=33, seen_at=now)
    )
    session = cast(AsyncSession, SimpleNamespace(get=heartbeat_get))
    ledger = LedgerResponse(
        entries=[],
        count=0,
        crown_gate=CrownGateMarker(
            min_dethrone_confirmations=3, champion_standing_rank=3
        ),
    )

    with pytest.raises(HTTPException) as rejected:
        await scoring_mod._require_statistical_cap_requester(
            session, _VALIDATOR_HOTKEY, ledger, now=now
        )
    assert rejected.value.status_code == 428

    heartbeat_get.return_value.protocol_version = 34
    assert (
        await scoring_mod._require_statistical_cap_requester(
            session, _VALIDATOR_HOTKEY, ledger, now=now
        )
        is ledger
    )


@pytest.mark.asyncio
async def test_protocol_34_requester_cannot_read_a_title_duel_pin() -> None:
    now = datetime.now(UTC)
    heartbeat_get = AsyncMock(
        return_value=SimpleNamespace(protocol_version=34, seen_at=now)
    )
    session = cast(AsyncSession, SimpleNamespace(get=heartbeat_get))
    ledger = LedgerResponse(
        entries=[],
        count=0,
        crown_gate=CrownGateMarker(
            min_dethrone_confirmations=3,
            champion_standing_rank=3,
            duel_window_pairs=15,
        ),
    )

    with pytest.raises(HTTPException) as rejected:
        await scoring_mod._require_statistical_cap_requester(
            session, _VALIDATOR_HOTKEY, ledger, now=now
        )
    assert rejected.value.status_code == 428

    heartbeat_get.return_value.protocol_version = 35
    assert (
        await scoring_mod._require_statistical_cap_requester(
            session, _VALIDATOR_HOTKEY, ledger, now=now
        )
        is ledger
    )


@pytest.fixture(autouse=True)
async def _live_era_has_activated(
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    """Make the ledger read resolve to the era these tests write.

    ``active_bench_version`` falls back to ``DEFAULT_BENCH_VERSION`` (2) when no
    rollout has ever activated, which is a state production left long ago and
    can never return to. Without the activated v6 -> v7 row the endpoint would
    select a version the floor forbids writing, and every ledger assertion here
    would be made against an empty result.
    """
    async with session_maker() as session, session.begin():
        session.add(
            BenchmarkRollout(
                rollout_id=uuid4(),
                from_version=_BENCH_VERSION - 1,
                desired_version=_BENCH_VERSION,
                status="activated",
                cohort_size=5,
                activated_at=datetime(2026, 6, 1, tzinfo=UTC),
            )
        )


def _scorer_capabilities(now: datetime, *, versions: list[int]) -> dict:
    return {
        "screened_images": True,
        "require_screened_image": True,
        "source_build_fallback": False,
        "full_stack_managed": True,
        "stack_updater": True,
        "sandbox_egress_restricted": True,
        "ticket_inference": False,
        "signed_score_quorum": False,
        "executor_isolation": "ephemeral_vm",
        "scorer_benchmarks": {
            "status": "fresh_verified",
            "supported_bench_versions": versions,
            "observed_at": int(now.timestamp()),
            "software_version": "1.0.0",
            "source_revision": "a" * 40,
        },
    }


def _ledger_headers(
    *,
    nonce: UUID | None = None,
    requested_at: datetime | None = None,
    signing_keypair: bittensor.Keypair = _KEYPAIR,
    validator_hotkey: str = _VALIDATOR_HOTKEY,
) -> dict[str, str]:
    nonce = nonce or uuid4()
    requested_at = requested_at or datetime.now(UTC)
    requested = requested_at.astimezone(UTC).isoformat(timespec="microseconds")
    signed = (f"validator-ledger:v1:{validator_hotkey}:{nonce}:{requested}").encode()
    return {
        "X-Validator-Hotkey": validator_hotkey,
        "X-Validator-Ledger-Nonce": str(nonce),
        "X-Validator-Ledger-Requested-At": requested_at.isoformat(),
        "X-Validator-Ledger-Signature": signing_keypair.sign(signed).hex(),
    }


def _install_db(app: FastAPI, maker: async_sessionmaker[AsyncSession]) -> None:
    async def _session() -> AsyncIterator[AsyncSession]:
        async with maker() as s:
            yield s

    app.dependency_overrides[get_session] = _session


def _install_chain(
    app: FastAPI,
    *,
    permitted: bool = True,
    validator_hotkeys: tuple[str, ...] = (_VALIDATOR_HOTKEY,),
) -> None:
    async def _chain() -> MagicMock:
        c = MagicMock()
        c.get_recent_neurons = AsyncMock(
            return_value=[
                NeuronInfo(
                    hotkey=hotkey,
                    coldkey="5GReceiverColdkeyPlaceholderXXXXXXXXXXXXXXXXXXX",
                    uid=index,
                    stake=1000.0,
                    validator_permit=permitted,
                )
                for index, hotkey in enumerate(validator_hotkeys, start=1)
            ]
        )
        return c

    app.dependency_overrides[get_chain_client] = _chain


def test_v9_score_proof_publishes_signature_bound_base_evidence_digest() -> None:
    proof = scoring_mod._score_proof(
        cast(
            Score,
            SimpleNamespace(
                validator_hotkey=_VALIDATOR_HOTKEY,
                run_id="run-v9",
                composite=0.75,
                seed=42,
                bench_version=9,
                signature="ab" * 64,
                n=114,
                payout_signature=None,
                details={
                    "ticket_deadline": "2026-08-08T12:00:00+00:00",
                    "transcript_sha256": "cd" * 32,
                    "base_evidence_sha256": "ef" * 32,
                },
            ),
        )
    )
    assert proof.transcript_sha256 == "cd" * 32
    assert proof.base_evidence_sha256 == "ef" * 32


async def test_failed_registration_read_is_not_an_empty_metagraph() -> None:
    hotkey = "5" + "A" * 47
    state = SimpleNamespace(
        config=SimpleNamespace(chain=SimpleNamespace(netuid=118)),
        chain=SimpleNamespace(
            get_recent_neurons=AsyncMock(side_effect=RuntimeError("rpc down"))
        ),
    )

    assert await scoring_mod._registered_miner_hotkeys(state) is None
    assert await scoring_mod._registered_miner_hotkeys(SimpleNamespace()) is None

    state.chain.get_recent_neurons = AsyncMock(
        return_value=[SimpleNamespace(hotkey=hotkey), SimpleNamespace(hotkey="")]
    )
    assert await scoring_mod._registered_miner_hotkeys(state) == {hotkey}

    state.chain.get_recent_neurons = AsyncMock(return_value=[])
    assert await scoring_mod._registered_miner_hotkeys(state) == set()


async def _seed_scored(
    maker: async_sessionmaker[AsyncSession],
    *,
    miner: str,
    composite: float,
    status: AgentStatus = AgentStatus.SCORED,
    created_at: datetime | None = None,
    n: int = 20,
) -> None:
    async with maker() as s, s.begin():
        agent = Agent(
            agent_id=uuid4(),
            miner_hotkey=miner,
            name="agent",
            sha256="ab" * 32,
            size_bytes=524288,
            status=status,
            created_at=created_at or datetime.now(UTC),
        )
        s.add(agent)
        await s.flush()
        # A full quorum: authority ledger reads omit sub-quorum rows.
        for quorum_hotkey in (_VALIDATOR_HOTKEY, *_QUORUM_WITNESSES):
            await upsert_score(
                s,
                agent_id=agent.agent_id,
                validator_hotkey=quorum_hotkey,
                bench_version=_BENCH_VERSION,
                run_id="run_1",
                seed=42,
                composite=composite,
                tool_mean=composite,
                memory_mean=composite,
                median_ms=500,
                n=n,
                generated_at=datetime(2026, 6, 8, 12, 0, 0, tzinfo=UTC),
                signature="ab" * 64,
                details={
                    "ticket_deadline": "2026-06-08T13:00:00+00:00",
                    "transcript_sha256": "cd" * 32,
                },
            )


class TestScoringLedger:
    async def test_title_duel_requires_operator_gate_and_protocol_35(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        """A v34 weight setter would fold one season's capped test: the duel
        window rides the gate only once every weight setter reports v35."""
        await _seed_scored(session_maker, miner=_MINER, composite=0.9)
        now = datetime.now(UTC)
        async with session_maker() as session, session.begin():
            session.add(
                ValidatorHeartbeat(
                    validator_hotkey=_VALIDATOR_HOTKEY,
                    software_version="0.449.0",
                    protocol_version=34,
                    code_digest="ab" * 32,
                    state="idle",
                    reported_at=now,
                    seen_at=now,
                    signature="cd" * 64,
                    capabilities=_scorer_capabilities(now, versions=[_BENCH_VERSION]),
                )
            )
            session.add(
                ContinualRetestSettingsRevision(
                    parent_revision=0,
                    scope="*",
                    settings=ContinualRetestSettings(
                        crown_gate_mode="fleet_ready", crown_duel_mode="fleet_ready"
                    ).model_dump(mode="json"),
                    checksum="ab" * 32,
                    reason="decide the crown by title duel",
                    actor="operator@example.com",
                )
            )
        _install_db(app, session_maker)
        _install_chain(app)
        app.state.session_maker = session_maker

        mixed = await client.get("/api/v1/scoring/scores", headers=_ledger_headers())
        assert mixed.status_code == 200
        assert mixed.json()["crown_gate"] == {
            "min_dethrone_confirmations": 3,
            "champion_standing_rank": 3,
        }

        async with session_maker() as session, session.begin():
            heartbeat = await session.get(ValidatorHeartbeat, _VALIDATOR_HOTKEY)
            assert heartbeat is not None
            heartbeat.protocol_version = 35
        app.state.continual_retest_settings.invalidate()

        ready = await client.get("/api/v1/scoring/scores", headers=_ledger_headers())
        assert ready.status_code == 200
        assert ready.json()["crown_gate"] == {
            "min_dethrone_confirmations": 3,
            "champion_standing_rank": 3,
            "duel_window_pairs": 15,
        }

    async def test_missing_auth_returns_401(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        _install_db(app, session_maker)
        _install_chain(app)
        resp = await client.get("/api/v1/scoring/scores")
        assert resp.status_code == 401
        assert resp.json()["error_code"] == ERROR_CODE_VALIDATOR_AUTH

    async def test_public_validator_identity_without_signature_returns_401(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        _install_db(app, session_maker)
        _install_chain(app)
        resp = await client.get("/api/v1/scoring/scores", headers=_AUTH_HEADER)
        assert resp.status_code == 401
        assert resp.json()["error_code"] == ERROR_CODE_VALIDATOR_AUTH

    async def test_malformed_validator_hotkey_returns_401(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        _install_db(app, session_maker)
        _install_chain(app)
        headers = _ledger_headers()
        headers["X-Validator-Hotkey"] = "not-an-ss58-hotkey"
        resp = await client.get("/api/v1/scoring/scores", headers=headers)
        assert resp.status_code == 401
        assert resp.json()["error_code"] == ERROR_CODE_VALIDATOR_AUTH

    async def test_replayed_ledger_proof_returns_409(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        _install_db(app, session_maker)
        _install_chain(app)
        headers = _ledger_headers()
        first = await client.get("/api/v1/scoring/scores", headers=headers)
        replay = await client.get("/api/v1/scoring/scores", headers=headers)
        assert first.status_code == 200
        assert replay.status_code == 409

    async def test_future_dated_ledger_nonce_survives_the_janitor(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # A stamp at the future edge stays acceptable until requested_at +
        # MAX_AGE. Sweep just after a wrongly anchored expiry (receipt +
        # MAX_AGE + margin). That deletes a nonce stored from ``now`` and
        # leaves one stored from ``requested_at``. The replay is still inside
        # the signature window, so only the surviving row answers 409.
        receipt = datetime(2026, 10, 16, 12, tzinfo=UTC)
        clock = {"now": receipt}

        class _Clock(datetime):
            @classmethod
            def now(cls, _tz: object = None) -> _Clock:
                return cls.fromtimestamp(clock["now"].timestamp(), UTC)

        _install_db(app, session_maker)
        _install_chain(app)
        # FastAPI resolves a route's annotations on its first request, and must
        # find the real ``datetime`` there rather than the clock below.
        assert (await client.get("/api/v1/scoring/scores")).status_code >= 400
        monkeypatch.setattr(scoring_mod, "datetime", _Clock)
        requested_at = receipt + scoring_mod._LEDGER_REQUEST_MAX_AGE
        headers = _ledger_headers(requested_at=requested_at)

        first = await client.get("/api/v1/scoring/scores", headers=headers)
        assert first.status_code == 200, first.text

        clock["now"] = (
            receipt
            + scoring_mod._LEDGER_REQUEST_MAX_AGE
            + VALIDATOR_NONCE_EXPIRY_MARGIN
            + timedelta(seconds=1)
        )
        deleted = await ValidatorNonceJanitor(session_maker=session_maker).sweep(
            now=clock["now"]
        )
        assert deleted == 0
        replay = await client.get("/api/v1/scoring/scores", headers=headers)
        assert replay.status_code == 409
        assert "already been used" in replay.json()["message"]

    # The offset, not the timestamp. Parametrize arguments are evaluated once
    # at collection time, so a literal `datetime.now(UTC) + timedelta(minutes=3)`
    # here is three minutes past *collection*, and the endpoint's window
    # (`_LEDGER_REQUEST_MAX_AGE`) is two minutes wide. Any run that reached this
    # test more than a minute after collection -- i.e. the full suite, always --
    # saw the future case drift back inside the window and get a 200. The stale
    # case only ever got staler, which is why the bug presented as one
    # perpetually-red parametrization rather than two.
    @pytest.mark.parametrize(
        "skew",
        [timedelta(minutes=-3), timedelta(minutes=3)],
        ids=["stale", "too-far-in-future"],
    )
    async def test_out_of_window_ledger_proof_returns_409(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
        skew: timedelta,
    ) -> None:
        _install_db(app, session_maker)
        _install_chain(app)
        resp = await client.get(
            "/api/v1/scoring/scores",
            headers=_ledger_headers(requested_at=datetime.now(UTC) + skew),
        )
        assert resp.status_code == 409

    async def test_ledger_proof_signed_by_different_key_returns_401(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        _install_db(app, session_maker)
        _install_chain(app)
        resp = await client.get(
            "/api/v1/scoring/scores",
            headers=_ledger_headers(
                signing_keypair=bittensor.Keypair.create_from_uri("//Bob")
            ),
        )
        assert resp.status_code == 401
        assert resp.json()["error_code"] == ERROR_CODE_VALIDATOR_AUTH

    async def test_unpermitted_returns_401(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        _install_db(app, session_maker)
        _install_chain(app, permitted=False)
        resp = await client.get("/api/v1/scoring/scores", headers=_ledger_headers())
        assert resp.status_code == 401
        assert resp.json()["error_code"] == ERROR_CODE_VALIDATOR_AUTH

    async def test_ledger_proof_serves_a_payout_receipt_with_its_own_n(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        """#2661: a stored receipt rides its proof with that score's n; a proof
        without one serves neither key, exactly as before receipts."""
        await _seed_scored(session_maker, miner=_MINER, composite=0.9)
        async with session_maker() as session, session.begin():
            score = (
                await session.scalars(
                    select(Score).where(Score.validator_hotkey == _VALIDATOR_HOTKEY)
                )
            ).one()
            score.payout_signature = "ef" * 64
            score.n = 19
        _install_db(app, session_maker)
        _install_chain(app)

        resp = await client.get("/api/v1/scoring/scores", headers=_ledger_headers())

        assert resp.status_code == 200, resp.text
        proofs = {
            proof["validator_hotkey"]: proof
            for proof in resp.json()["entries"][0]["score_proofs"]
        }
        assert proofs[_VALIDATOR_HOTKEY]["payout_signature"] == "ef" * 64
        assert proofs[_VALIDATOR_HOTKEY]["n"] == 19
        for witness in _QUORUM_WITNESSES[:2]:
            assert "payout_signature" not in proofs[witness]
            assert "n" not in proofs[witness]


def _schedule(epoch_index: int, *, block: int) -> EpochSchedule:
    """SN118's real shape: tempo 360, boundary two blocks before ``block``."""
    return EpochSchedule(
        netuid=118,
        subnet_epoch_index=epoch_index,
        last_epoch_block=block - 2,
        pending_epoch_at=0,
        tempo=360,
        blocks_since_last_step=2,
        block=block,
        block_hash="0x" + "ab" * 32,
        block_timestamp=1_789_000_000,
        next_epoch_block=block - 2 + 360,
    )


def _install_epoch_chain(app: FastAPI, schedule: EpochSchedule | None) -> AsyncMock:
    """The pin reads the chain through app.state, not the request dependency."""
    read = (
        AsyncMock(return_value=schedule)
        if schedule is not None
        else AsyncMock(side_effect=ChainConnectionError("archive node down"))
    )
    app.state.chain = SimpleNamespace(read_epoch_schedule=read)
    return read


class TestEpochPinnedLedger:
    """One frozen ledger per chain epoch; every validator gets the same bytes."""

    async def test_unreadable_chain_serves_the_previous_pin_flagged_stale(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        await _seed_scored(session_maker, miner=_MINER, composite=0.8)
        _install_db(app, session_maker)
        _install_chain(app)
        app.state.session_maker = session_maker
        _install_epoch_chain(app, _schedule(25_028, block=9_033_471))
        pinned = await client.get("/api/v1/scoring/scores", headers=_ledger_headers())
        assert pinned.status_code == 200 and pinned.json()["epoch_index"] == 25_028

        _install_epoch_chain(app, None)
        fallback = await client.get("/api/v1/scoring/scores", headers=_ledger_headers())
        assert fallback.status_code == 200
        body = fallback.json()
        assert body["epoch_index"] == 25_028
        assert body["stale"] is True
        assert body["ledger_digest"] == pinned.json()["ledger_digest"]
        # Every validator gets that same answer, never a live read for some.
        again = await client.get("/api/v1/scoring/scores", headers=_ledger_headers())
        assert again.json()["ledger_digest"] == body["ledger_digest"]

    async def test_live_mode_bypasses_the_pin(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        await _seed_scored(session_maker, miner=_MINER, composite=0.8)
        settings = ContinualRetestSettings(ledger_pin_mode="live").model_dump(
            mode="json"
        )
        async with session_maker() as session, session.begin():
            session.add(
                ContinualRetestSettingsRevision(
                    parent_revision=0,
                    scope="*",
                    settings=settings,
                    checksum="ab" * 32,
                    reason="roll the ledger back to the live read",
                    actor="operator@example.com",
                )
            )
        _install_db(app, session_maker)
        _install_chain(app)
        app.state.session_maker = session_maker
        app.state.continual_retest_settings.invalidate()
        read = _install_epoch_chain(app, _schedule(25_028, block=9_033_471))
        live = await client.get("/api/v1/scoring/scores", headers=_ledger_headers())
        assert live.status_code == 200
        assert "epoch_index" not in live.json()
        read.assert_not_awaited()

    async def test_policy_flip_lands_at_the_next_pin_not_mid_epoch(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        await _seed_scored(session_maker, miner=_MINER, composite=0.8)
        _install_db(app, session_maker)
        _install_chain(app)
        app.state.session_maker = session_maker
        read = _install_epoch_chain(app, _schedule(25_028, block=9_033_471))
        initial = app.state.config.efficiency_bonus
        resolve = AsyncMock(return_value=initial)
        monkeypatch.setattr(app.state.efficiency_settings, "resolve", resolve)

        first = await client.get("/api/v1/scoring/scores", headers=_ledger_headers())
        assert first.status_code == 200
        resolve.return_value = replace(initial, cap=initial.cap + 0.01)
        same_epoch = await client.get(
            "/api/v1/scoring/scores", headers=_ledger_headers()
        )
        assert same_epoch.json()["ledger_digest"] == first.json()["ledger_digest"]

        read.return_value = _schedule(25_029, block=9_033_831)
        next_epoch = await client.get(
            "/api/v1/scoring/scores", headers=_ledger_headers()
        )
        assert next_epoch.json()["epoch_index"] == 25_029
        # The context stored on the new pin reflects the flipped policy.
        async with session_maker() as session:
            from ditto.db.queries.ledger_epochs import get_pin

            pin = await get_pin(session, netuid=118, epoch_index=25_029)
        assert pin is not None
        assert pin.champion_agent_id is not None


class TestCrownIncumbencyMarker:
    """The marker rides the pin and is withheld until protocol 27 is fleet-wide."""

    async def _enable(
        self,
        app: FastAPI,
        session_maker: async_sessionmaker[AsyncSession],
        *,
        protocol_version: int,
    ) -> None:
        now = datetime.now(UTC)
        settings = ContinualRetestSettings(
            crown_incumbent_mode="fleet_ready"
        ).model_dump(mode="json")
        async with session_maker() as session, session.begin():
            session.add(
                ContinualRetestSettingsRevision(
                    parent_revision=0,
                    scope="*",
                    settings=settings,
                    checksum="ab" * 32,
                    reason="defend the crown from the served incumbent",
                    actor="operator@example.com",
                )
            )
            session.add(
                ValidatorHeartbeat(
                    validator_hotkey=_VALIDATOR_HOTKEY,
                    software_version="0.250.0",
                    protocol_version=protocol_version,
                    code_digest="ab" * 32,
                    state="idle",
                    reported_at=now,
                    seen_at=now,
                    signature="cd" * 64,
                    capabilities=_scorer_capabilities(now, versions=[_BENCH_VERSION]),
                )
            )
        _install_db(app, session_maker)
        _install_chain(app)
        app.state.session_maker = session_maker
        app.state.continual_retest_settings.invalidate()


class TestScoringLiveness:
    """Serve-last-known + staleness policy on a transient DB failure."""

    @staticmethod
    def _break_db(monkeypatch: pytest.MonkeyPatch) -> None:
        async def _boom(_session: object, **_kwargs: object) -> list:
            raise OperationalError("SELECT ...", {}, Exception("db down"))

        monkeypatch.setattr(scoring_mod, "list_eligible_ledger", _boom)

    async def test_db_failure_with_no_cache_returns_503(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _install_db(app, session_maker)
        _install_chain(app)
        self._break_db(monkeypatch)
        resp = await client.get("/api/v1/scoring/scores", headers=_ledger_headers())
        assert resp.status_code == 503

    async def test_reads_share_one_bounded_fresh_materialization(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        await _seed_scored(session_maker, miner=_MINER, composite=0.7)
        _install_db(app, session_maker)
        _install_chain(app)

        real_list = scoring_mod.list_eligible_ledger
        first_read_started = asyncio.Event()
        release_first_read = asyncio.Event()
        calls = 0

        async def _gated_list(*args: Any, **kwargs: Any) -> Any:
            nonlocal calls
            calls += 1
            if calls == 1:
                first_read_started.set()
                await release_first_read.wait()
            return await real_list(*args, **kwargs)

        monkeypatch.setattr(scoring_mod, "list_eligible_ledger", _gated_list)
        first = asyncio.create_task(
            client.get("/api/v1/scoring/scores", headers=_ledger_headers())
        )
        await asyncio.wait_for(first_read_started.wait(), timeout=2)
        second = asyncio.create_task(
            client.get("/api/v1/scoring/scores", headers=_ledger_headers())
        )
        await asyncio.sleep(0.05)
        assert calls == 1

        release_first_read.set()
        first_response, second_response = await asyncio.gather(first, second)
        assert first_response.status_code == 200
        assert second_response.status_code == 200
        assert calls == 1
        assert second_response.json() == first_response.json()

        # A later non-overlapping read in the same validator sweep reuses the
        # successful snapshot instead of rebuilding the full ledger.
        third_response = await client.get(
            "/api/v1/scoring/scores", headers=_ledger_headers()
        )
        assert third_response.status_code == 200
        assert third_response.json() == first_response.json()
        assert calls == 1

        # The cache is bounded. Once the materialization ages past one sweep,
        # the next authenticated request owns a new live read.
        app.state.ledger_snapshot.generated_at -= timedelta(
            seconds=scoring_mod._FRESH_SNAPSHOT_SECONDS + 1
        )
        fourth_response = await client.get(
            "/api/v1/scoring/scores", headers=_ledger_headers()
        )
        assert fourth_response.status_code == 200
        assert calls == 2

    async def test_factor_ready_validators_share_inflight_materialization(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        await _seed_scored(session_maker, miner=_MINER, composite=0.7)
        now = datetime.now(UTC)
        async with session_maker() as session, session.begin():
            session.add_all(
                [
                    ValidatorHeartbeat(
                        validator_hotkey=keypair.ss58_address,
                        software_version="0.28.0",
                        protocol_version=21,
                        code_digest="ab" * 32,
                        state="idle",
                        reported_at=now,
                        seen_at=now,
                        signature="cd" * 64,
                        capabilities=_scorer_capabilities(
                            now, versions=[_BENCH_VERSION]
                        ),
                    )
                    for keypair in (_KEYPAIR, _BOB)
                ]
            )
        _install_db(app, session_maker)
        app.state.session_maker = session_maker
        _install_chain(
            app,
            validator_hotkeys=(_VALIDATOR_HOTKEY, _BOB.ss58_address),
        )

        real_list = scoring_mod.list_eligible_ledger
        first_read_started = asyncio.Event()
        release_first_read = asyncio.Event()
        calls = 0

        async def _gated_list(*args: Any, **kwargs: Any) -> Any:
            nonlocal calls
            calls += 1
            if calls == 1:
                first_read_started.set()
                await release_first_read.wait()
            return await real_list(*args, **kwargs)

        async def _factor_adjustments(*_args: Any, **kwargs: Any) -> Any:
            factors = {row.agent_id: 1.05 for row in kwargs["rows"]}
            return {}, factors, dict.fromkeys(factors, 3)

        def _stable_tiebreaks(
            rows: Any, *, official: Any, efficiency_factors: Any, **_kwargs: Any
        ) -> Any:
            assert efficiency_factors
            return {row.agent_id: official[row.agent_id] for row in rows}

        monkeypatch.setattr(scoring_mod, "list_eligible_ledger", _gated_list)
        monkeypatch.setattr(
            scoring_mod, "resolve_efficiency_adjustments", _factor_adjustments
        )
        monkeypatch.setattr(
            scoring_mod,
            "efficiency_tiebreak_composites",
            _stable_tiebreaks,
        )
        first = asyncio.create_task(
            client.get("/api/v1/scoring/scores", headers=_ledger_headers())
        )
        await asyncio.wait_for(first_read_started.wait(), timeout=2)
        second = asyncio.create_task(
            client.get(
                "/api/v1/scoring/scores",
                headers=_ledger_headers(
                    signing_keypair=_BOB,
                    validator_hotkey=_BOB.ss58_address,
                ),
            )
        )
        await asyncio.sleep(0.05)
        assert calls == 1

        release_first_read.set()
        first_response, second_response = await asyncio.gather(first, second)
        assert first_response.status_code == 200, first_response.text
        assert second_response.status_code == 200, second_response.text
        assert calls == 1
        assert first_response.json()["entries"][0]["efficiency_factor"] == 1.05
        assert second_response.json() == first_response.json()

        # A waiter outside the factor-capable protocol cohort must still take
        # the normal materialization path, where the resolver can return its
        # neutral or fail-closed response instead of inheriting these factors.
        async with session_maker() as session, session.begin():
            bob = await session.get(ValidatorHeartbeat, _BOB.ss58_address)
            assert bob is not None
            bob.protocol_version = 20
        assert not await scoring_mod._snapshot_can_be_shared(
            cast(Any, SimpleNamespace(app=app)),
            app.state.ledger_snapshot,
            _BOB.ss58_address,
            now=datetime.now(UTC),
        )

    async def test_nonce_db_failure_returns_503_without_serving_cache(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        await _seed_scored(session_maker, miner=_MINER, composite=0.7)
        _install_db(app, session_maker)
        _install_chain(app)

        # Prime a snapshot that the normal ledger-read fallback could serve.
        ok = await client.get("/api/v1/scoring/scores", headers=_ledger_headers())
        assert ok.status_code == 200

        async def _break_nonce(*_args: object, **_kwargs: object) -> None:
            raise OperationalError("INSERT ...", {}, Exception("db down"))

        monkeypatch.setattr(scoring_mod, "consume_validator_nonce", _break_nonce)
        resp = await client.get("/api/v1/scoring/scores", headers=_ledger_headers())
        assert resp.status_code == 503
        assert resp.json()["message"] == (
            "scoring ledger authorization temporarily unavailable"
        )

    async def test_db_failure_serves_last_known_good(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        await _seed_scored(session_maker, miner=_MINER, composite=0.7)
        _install_db(app, session_maker)
        _install_chain(app)

        # First read succeeds and caches the snapshot.
        ok = await client.get("/api/v1/scoring/scores", headers=_ledger_headers())
        assert ok.status_code == 200
        assert ok.json()["stale"] is False

        # A later read fails: the cached ledger is served, flagged stale.
        app.state.ledger_snapshot.generated_at -= timedelta(
            seconds=scoring_mod._FRESH_SNAPSHOT_SECONDS + 1
        )
        self._break_db(monkeypatch)
        stale = await client.get("/api/v1/scoring/scores", headers=_ledger_headers())
        assert stale.status_code == 200
        body = stale.json()
        assert body["stale"] is True
        assert body["active_bench_version"] == _BENCH_VERSION
        assert body["count"] == 1
        assert body["entries"][0]["miner_hotkey"] == _MINER
        assert body["age_seconds"] >= 0

    async def test_cache_too_stale_returns_503(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        await _seed_scored(session_maker, miner=_MINER, composite=0.7)
        _install_db(app, session_maker)
        _install_chain(app)

        # Prime the cache, then age it past the staleness limit.
        assert (
            await client.get("/api/v1/scoring/scores", headers=_ledger_headers())
        ).status_code == 200
        snap = app.state.ledger_snapshot
        snap.generated_at = snap.generated_at - timedelta(
            seconds=scoring_mod._MAX_STALE_SECONDS + 60
        )

        self._break_db(monkeypatch)
        resp = await client.get("/api/v1/scoring/scores", headers=_ledger_headers())
        assert resp.status_code == 503
        assert "staleness limit" in resp.json()["message"]


def test_composite_stderr_reads_details() -> None:
    """The ledger surfaces composite_stderr from the score details blob, and
    degrades to None for absent or malformed values (flat-margin fold)."""
    from ditto.api_server.endpoints.scoring import _composite_stderr

    assert _composite_stderr({"composite_stderr": 0.031}) == 0.031
    assert _composite_stderr({"composite_stderr": 0}) == 0.0
    assert _composite_stderr({}) is None
    assert _composite_stderr(None) is None
    assert _composite_stderr({"composite_stderr": -1.0}) is None
    assert _composite_stderr({"composite_stderr": "0.5"}) is None
    assert _composite_stderr({"composite_stderr": True}) is None
    assert _composite_stderr({"composite_stderr": float("inf")}) is None


def test_confirmation_composites_reads_details() -> None:
    """The ledger surfaces the P4 per-seed confirmation composites from the score
    details blob, and degrades to None for absent or malformed values so the
    validator's fold falls back to the raw composite."""
    from ditto.api_server.endpoints.scoring import _confirmation_composites

    assert _confirmation_composites({"confirmation_composites": [0.7, 0.8, 0.9]}) == [
        0.7,
        0.8,
        0.9,
    ]
    assert _confirmation_composites({"confirmation_composites": [0.5]}) == [0.5]
    assert _confirmation_composites({}) is None
    assert _confirmation_composites(None) is None
    assert _confirmation_composites({"confirmation_composites": []}) is None
    assert _confirmation_composites({"confirmation_composites": "x"}) is None
    # Any out-of-range, non-numeric, boolean, or non-finite element voids the list.
    assert _confirmation_composites({"confirmation_composites": [0.5, 1.5]}) is None
    assert _confirmation_composites({"confirmation_composites": [0.5, -0.1]}) is None
    assert _confirmation_composites({"confirmation_composites": [0.5, "0.6"]}) is None
    assert _confirmation_composites({"confirmation_composites": [0.5, True]}) is None
    assert (
        _confirmation_composites({"confirmation_composites": [0.5, float("nan")]})
        is None
    )


def test_confirmation_seeds_reads_details() -> None:
    """The ledger surfaces the P4 confirmation CRN seeds (aligned 1:1 with the
    composites) from the score details blob, and degrades to None for absent or
    malformed values so the validator's fold falls back to the unpaired band."""
    from ditto.api_server.endpoints.scoring import _confirmation_seeds

    assert _confirmation_seeds({"confirmation_seeds": [10, 20, 30]}) == [10, 20, 30]
    assert _confirmation_seeds({"confirmation_seeds": [0]}) == [0]
    assert _confirmation_seeds({}) is None
    assert _confirmation_seeds(None) is None
    assert _confirmation_seeds({"confirmation_seeds": []}) is None
    assert _confirmation_seeds({"confirmation_seeds": "x"}) is None
    # Any negative, non-int, boolean, or float element voids the list.
    assert _confirmation_seeds({"confirmation_seeds": [10, -1]}) is None
    assert _confirmation_seeds({"confirmation_seeds": [10, 2.5]}) is None
    assert _confirmation_seeds({"confirmation_seeds": [10, "20"]}) is None
    assert _confirmation_seeds({"confirmation_seeds": [10, True]}) is None


class TestScoringLedgerConfirmationHistory:
    async def test_exposes_raw_append_only_confirmation_records(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        from datetime import UTC, datetime
        from uuid import uuid4

        aid = uuid4()
        async with session_maker() as s, s.begin():
            now = datetime.now(UTC)
            s.add(
                ValidatorHeartbeat(
                    validator_hotkey=_VALIDATOR_HOTKEY,
                    software_version="0.28.0",
                    protocol_version=14,
                    code_digest="ab" * 32,
                    state="idle",
                    reported_at=now,
                    seen_at=now,
                    signature="cd" * 64,
                    capabilities=_scorer_capabilities(now, versions=[_BENCH_VERSION]),
                )
            )
            s.add(
                Agent(
                    agent_id=aid,
                    miner_hotkey=_MINER,
                    name="agent",
                    sha256="ab" * 32,
                    size_bytes=524288,
                    status=AgentStatus.SCORED,
                    created_at=datetime.now(UTC),
                )
            )
            await s.flush()
            for quorum_hotkey in (_VALIDATOR_HOTKEY, *_QUORUM_WITNESSES):
                await upsert_score(
                    s,
                    agent_id=aid,
                    validator_hotkey=quorum_hotkey,
                    bench_version=_BENCH_VERSION,
                    run_id="run_1",
                    seed=42,
                    composite=0.9,
                    tool_mean=0.9,
                    memory_mean=0.9,
                    median_ms=500,
                    n=20,
                    generated_at=datetime(2026, 6, 8, tzinfo=UTC),
                    signature="ab" * 64,
                )
            # Two validators on seed 100, one on seed 200, all on the active era.
            await append_confirmation_scores(
                s,
                rows=[
                    ConfirmationSeedScore(aid, "5V1", 100, 0.80, "r1", "ab" * 64),
                    ConfirmationSeedScore(aid, "5V2", 100, 0.84, "r2", "cd" * 64),
                    ConfirmationSeedScore(aid, "5V1", 200, 0.70, "r3", None),
                ],
                bench_version=_BENCH_VERSION,
                created_at=datetime.now(UTC),
            )
        _install_db(app, session_maker)
        _install_chain(app)

        resp = await client.get("/api/v1/scoring/scores", headers=_ledger_headers())
        assert resp.status_code == 200
        entry = resp.json()["entries"][0]
        history = entry["confirmation_history"]
        # Raw per-(validator, seed) records, NOT pre-aggregated (3 rows, not 2).
        assert len(history) == 3
        assert {(h["seed"], h["validator_hotkey"]) for h in history} == {
            (100, "5V1"),
            (100, "5V2"),
            (200, "5V1"),
        }
        assert {h["bench_version"] for h in history} == {_BENCH_VERSION}


class TestLedgerBurnShare:
    """The operator-owned miner/burn split rides the ledger to the fleet."""

    @staticmethod
    async def _set_burn(
        app: FastAPI, maker: async_sessionmaker[AsyncSession], share: float
    ) -> None:
        from ditto.db.models import BurnSettingsRevision

        async with maker() as session, session.begin():
            session.add(
                BurnSettingsRevision(
                    parent_revision=0,
                    scope="*",
                    settings={"burn_share": share},
                    checksum="ab" * 32,
                    reason="operator burn policy for the test",
                    actor="operator@example.com",
                )
            )
        app.state.session_maker = maker
        app.state.burn_settings.invalidate()


class TestLedgerConfirmationSeedAnchors:
    """Bench v13+ pinned reign anchors ride the ledger to the whole fleet.

    Every validator's ``reign_seed_planning`` / ``version_seed_planning`` keys
    off this field, so a bug here (an unpinned row leaking, the snapshot
    dropping the tuple) would silently defer every validator-derived lane.
    """

    @staticmethod
    async def _seed_anchor(
        maker: async_sessionmaker[AsyncSession],
        *,
        name: str,
        bench_version: int,
        ready_block: int,
        block_hash: str | None,
    ) -> UUID:
        from ditto.api_server.crn import CRN_ANCHOR_BLOCK_DELTA
        from ditto.db.models import ConfirmationSeedAnchor

        agent_id = uuid4()
        async with maker() as s, s.begin():
            s.add(
                Agent(
                    agent_id=agent_id,
                    miner_hotkey=f"5Anchor{name}",
                    name=name,
                    sha256=f"{len(name):02d}" * 32,
                    size_bytes=524288,
                    status=AgentStatus.SCORED,
                    created_at=datetime.now(UTC),
                )
            )
            await s.flush()
            s.add(
                ConfirmationSeedAnchor(
                    champion_agent_id=agent_id,
                    bench_version=bench_version,
                    ready_block=ready_block,
                    anchor_block=ready_block + CRN_ANCHOR_BLOCK_DELTA,
                    anchor_block_hash=block_hash,
                    pinned_at=datetime.now(UTC) if block_hash else None,
                )
            )
        return agent_id

    async def _seed_reigns(
        self, maker: async_sessionmaker[AsyncSession]
    ) -> tuple[UUID, UUID]:
        """Two pinned reigns of the active version (younger first, to prove the
        order is by anchor block), one waiting reign, one other-version reign."""
        later = await self._seed_anchor(
            maker,
            name="later",
            bench_version=_BENCH_VERSION,
            ready_block=500,
            block_hash="0x" + "cd" * 32,
        )
        earlier = await self._seed_anchor(
            maker,
            name="earlier",
            bench_version=_BENCH_VERSION,
            ready_block=100,
            block_hash="0x" + "ab" * 32,
        )
        await self._seed_anchor(
            maker,
            name="waiting",
            bench_version=_BENCH_VERSION,
            ready_block=1,
            block_hash=None,
        )
        await self._seed_anchor(
            maker,
            name="other",
            bench_version=_BENCH_VERSION + 1,
            ready_block=2,
            block_hash="0x" + "ef" * 32,
        )
        return earlier, later

    async def test_pinned_anchors_of_the_active_version_are_served_oldest_first(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from ditto.api_server import crn as crn_mod
        from ditto.api_server.crn import CRN_ANCHOR_BLOCK_DELTA

        # The fixture era is v7; the floor is read at call time.
        monkeypatch.setattr(
            crn_mod, "CRN_BLOCK_BINDING_MIN_BENCH_VERSION", _BENCH_VERSION
        )
        await _seed_scored(session_maker, miner=_MINER, composite=0.7)
        earlier, later = await self._seed_reigns(session_maker)
        _install_db(app, session_maker)
        _install_chain(app)

        resp = await client.get("/api/v1/scoring/scores", headers=_ledger_headers())
        assert resp.status_code == 200, resp.text
        # Pinned rows of the active version only, oldest anchor block first: no
        # waiting row (it would carry an empty hash), no other-version row.
        assert resp.json()["confirmation_seed_anchors"] == [
            {
                "champion_agent_id": str(earlier),
                "bench_version": _BENCH_VERSION,
                "anchor_block": 100 + CRN_ANCHOR_BLOCK_DELTA,
                "anchor_block_hash": "0x" + "ab" * 32,
            },
            {
                "champion_agent_id": str(later),
                "bench_version": _BENCH_VERSION,
                "anchor_block": 500 + CRN_ANCHOR_BLOCK_DELTA,
                "anchor_block_hash": "0x" + "cd" * 32,
            },
        ]


class TestLedgerRankShares:
    """The operator payout curve rides the ledger only to a protocol-31 fleet."""

    @pytest.mark.parametrize(
        ("protocol", "refused"), [(None, True), (30, True), (31, False)]
    )
    async def test_a_pinned_curve_refuses_a_sub_31_requester(
        self,
        session_maker: async_sessionmaker[AsyncSession],
        protocol: int | None,
        refused: bool,
    ) -> None:
        """A v30 rejoiner mid-epoch must not fold the frozen curve beside v31."""
        from fastapi import HTTPException

        from ditto.api_models.validator import LedgerResponse
        from ditto.api_server.endpoints.scoring import (
            _require_statistical_cap_requester,
        )

        now = datetime.now(UTC)
        if protocol is not None:
            async with session_maker() as session, session.begin():
                session.add(
                    ValidatorHeartbeat(
                        validator_hotkey=_VALIDATOR_HOTKEY,
                        software_version="0.55.0",
                        protocol_version=protocol,
                        code_digest="ab" * 32,
                        state="idle",
                        reported_at=now,
                        seen_at=now,
                        signature="cd" * 64,
                        capabilities=_scorer_capabilities(
                            now, versions=[_BENCH_VERSION]
                        ),
                    )
                )
        ledger = LedgerResponse(
            entries=[], count=0, rank_shares=[0.5, 0.2, 0.13, 0.1, 0.07]
        )
        async with session_maker() as session:
            if refused:
                with pytest.raises(HTTPException) as caught:
                    await _require_statistical_cap_requester(
                        session, _VALIDATOR_HOTKEY, ledger, now=now
                    )
                assert caught.value.status_code == 428
                assert "protocol 31" in str(caught.value.detail)
            else:
                served = await _require_statistical_cap_requester(
                    session, _VALIDATOR_HOTKEY, ledger, now=now
                )
                assert served.rank_shares == [0.5, 0.2, 0.13, 0.1, 0.07]


class TestLedgerTrackShares:
    """The governed track split rides the ledger only to a protocol-33 fleet."""

    async def test_split_is_unset_by_default_and_withheld_until_v33(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        from ditto.db.models import TrackShareSettingsRevision

        await _seed_scored(session_maker, miner=_MINER, composite=0.9)
        now = datetime.now(UTC)
        async with session_maker() as session, session.begin():
            session.add(
                ValidatorHeartbeat(
                    validator_hotkey=_VALIDATOR_HOTKEY,
                    software_version="0.55.0",
                    protocol_version=33,
                    code_digest="ab" * 32,
                    state="idle",
                    reported_at=now,
                    seen_at=now,
                    signature="cd" * 64,
                    capabilities=_scorer_capabilities(now, versions=[_BENCH_VERSION]),
                )
            )
        _install_db(app, session_maker)
        _install_chain(app)
        app.state.session_maker = session_maker
        app.state.track_share_settings.invalidate()

        # Unset: the field is empty even to a v33 fleet, so validators fold
        # their compiled memory-only split byte for byte.
        default = await client.get("/api/v1/scoring/scores", headers=_ledger_headers())
        assert default.status_code == 200
        assert default.json()["track_shares_bps"] == {}

        async with session_maker() as session, session.begin():
            heartbeat = await session.get(ValidatorHeartbeat, _VALIDATOR_HOTKEY)
            assert heartbeat is not None
            heartbeat.protocol_version = 32
            session.add(
                TrackShareSettingsRevision(
                    parent_revision=0,
                    scope="*",
                    settings={"track_shares_bps": {"memory": 9000, "generator": 1000}},
                    checksum="ab" * 32,
                    reason="pay the generator competition",
                    actor="operator@example.com",
                )
            )
        app.state.track_share_settings.invalidate()

        # A v32 weight setter folds the generator in shadow and would burn it.
        mixed = await client.get("/api/v1/scoring/scores", headers=_ledger_headers())
        assert mixed.status_code == 200
        assert mixed.json()["track_shares_bps"] == {}

        async with session_maker() as session, session.begin():
            heartbeat = await session.get(ValidatorHeartbeat, _VALIDATOR_HOTKEY)
            assert heartbeat is not None
            heartbeat.protocol_version = 33

        ready = await client.get("/api/v1/scoring/scores", headers=_ledger_headers())
        assert ready.status_code == 200
        assert ready.json()["track_shares_bps"] == {"memory": 9000, "generator": 1000}

    @pytest.mark.parametrize(
        ("protocol", "refused"), [(None, True), (32, True), (33, False)]
    )
    async def test_a_served_split_refuses_a_sub_33_requester(
        self,
        session_maker: async_sessionmaker[AsyncSession],
        protocol: int | None,
        refused: bool,
    ) -> None:
        from fastapi import HTTPException

        from ditto.api_models.validator import LedgerResponse
        from ditto.api_server.endpoints.scoring import (
            _require_statistical_cap_requester,
        )

        now = datetime.now(UTC)
        if protocol is not None:
            async with session_maker() as session, session.begin():
                session.add(
                    ValidatorHeartbeat(
                        validator_hotkey=_VALIDATOR_HOTKEY,
                        software_version="0.55.0",
                        protocol_version=protocol,
                        code_digest="ab" * 32,
                        state="idle",
                        reported_at=now,
                        seen_at=now,
                        signature="cd" * 64,
                        capabilities=_scorer_capabilities(
                            now, versions=[_BENCH_VERSION]
                        ),
                    )
                )
        split = {"memory": 9000, "generator": 1000}
        ledger = LedgerResponse(entries=[], count=0, track_shares_bps=split)
        async with session_maker() as session:
            if refused:
                with pytest.raises(HTTPException) as caught:
                    await _require_statistical_cap_requester(
                        session, _VALIDATOR_HOTKEY, ledger, now=now
                    )
                assert caught.value.status_code == 428
                assert "protocol 33" in str(caught.value.detail)
            else:
                served = await _require_statistical_cap_requester(
                    session, _VALIDATOR_HOTKEY, ledger, now=now
                )
                assert served.track_shares_bps == split
