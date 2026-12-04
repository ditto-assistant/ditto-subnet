"""Generator-competition rounds: the chain-epoch agent x generator matrix.

Real Postgres end to end: the epoch-driven lifecycle (commit ahead, open on the
chain epoch with a seed bound to the committed secret and the open block,
generate, run, close, score, reveal), the scorer's round work, the validator
lane that runs panel agents on ``generator_round`` tickets, the round ledger,
and the operator and public views. The derivations are pinned against the Go
contract's golden vectors (``challenge/testdata/round_vectors.json``).
"""

from __future__ import annotations

import base64
import hashlib
import json
from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID, uuid4

import bittensor
import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

import ditto.api_server.endpoints.validator_generator_round as lane_mod
import ditto.api_server.generator_competition as competition_mod
import ditto.db.queries.tickets as tickets_mod
from ditto.api_models.agent_status import AgentStatus
from ditto.api_models.generator import generator_settings_confirmation
from ditto.api_models.generator_round_validator import (
    MAX_ROUND_COLUMN_CASES,
    GeneratorRoundCaseResult,
    GeneratorRoundFailRequest,
    GeneratorRoundJobRequest,
    GeneratorRoundScoreRequest,
)
from ditto.api_models.generator_rounds import (
    REGISTER_DEFAULT_GENERATOR_CONFIRMATION,
    RELEASE_ROUND_LEASE_CONFIRMATION,
    onchain_commitment_payload,
    void_round_confirmation,
)
from ditto.api_models.private_dataset import PrivateDatasetRequest
from ditto.api_models.screener import SCREENING_POLICY_VERSION
from ditto.api_models.ticket_status import TicketPurpose, TicketStatus
from ditto.api_server.dependencies import get_chain_client, get_session
from ditto.api_server.generator_competition import load_settings
from ditto.api_server.generator_rounds import (
    ROUND_LEASE_CUTOFF,
    ChainPosition,
    GeneratorRoundLoop,
    RoundClock,
    advance_rounds,
    derive_round_clock,
    get_round,
    round_column_seed,
    round_commitment,
    round_lease_cutoff,
    round_seconds_left,
    round_seed,
)
from ditto.chain.models import EpochSchedule, NeuronInfo
from ditto.db.models import (
    Agent,
    BannedHotkey,
    GeneratorOperatorAction,
    GeneratorProbeResult,
    GeneratorRound,
    GeneratorRoundAttempt,
    GeneratorRoundCaseVerdict,
    GeneratorRun,
    GeneratorSubmission,
    ProviderOutageCircuit,
    ValidatorTicket,
)
from ditto.db.queries.generator import claimed_fingerprints, current_probe_epoch
from ditto.db.queries.provider_outages import park_scoring_leases
from ditto.tests.api_server.conftest import answer_registration_from_neurons
from ditto.tests.api_server.endpoints.test_generator_competition import (
    _ADMIN,
    _ADMIN_TOKEN,
    _SCORER,
    _SCORER_TOKEN,
    _archive,
    _settings,
)

_REPO = Path(__file__).resolve().parents[6]
_VECTORS = _REPO / "research/dittobench-datagen/challenge/testdata/round_vectors.json"
_VALIDATOR = bittensor.Keypair.create_from_uri("//Alice")
_SETTINGS_URL = "/api/v1/admin/generator-competition/settings"
_ROUNDS_URL = "/api/v1/admin/generator-competition/rounds"
_BLOCK = "0x" + "5a" * 32


def _install(app: FastAPI, maker: async_sessionmaker[AsyncSession]) -> MagicMock:
    app.state.config = replace(
        app.state.config,
        admin_api_token=_ADMIN_TOKEN,
        generator_scorer_token=_SCORER_TOKEN,
    )
    app.state.session_maker = maker
    _LOOP_EPOCH["epoch"] = 0

    async def _session() -> AsyncIterator[AsyncSession]:
        async with maker() as session:
            yield session

    chain = MagicMock()
    chain.get_recent_neurons = AsyncMock(
        return_value=[
            NeuronInfo(
                hotkey=_VALIDATOR.ss58_address,
                coldkey="5GReceiverColdkeyPlaceholderXXXXXXXXXXXXXXXXXXX",
                uid=1,
                stake=1000.0,
                validator_permit=True,
            )
        ]
    )
    # The lease endpoint reads the head at lease time. By default it is the
    # position the test last advanced the round loop to, five blocks into
    # that epoch, as on chain. Tests that need another head override this.
    chain.read_epoch_schedule = AsyncMock(
        side_effect=lambda _netuid: _head_at(_LOOP_EPOCH["epoch"])
    )
    answer_registration_from_neurons(chain)

    async def _chain() -> MagicMock:
        return chain

    app.dependency_overrides[get_session] = _session
    app.dependency_overrides[get_chain_client] = _chain
    app.state.chain = chain
    return chain


async def _apply_settings(
    client: httpx.AsyncClient, *, status: int = 200, **overrides: Any
) -> httpx.Response:
    current = (await client.get(_SETTINGS_URL, headers=_ADMIN)).json()
    settings = _settings(**{"min_panel": 3, "panel_size": 3, **overrides})
    resp = await client.post(
        _SETTINGS_URL,
        headers=_ADMIN,
        json={
            "expected_revision": current["effective"]["revision"],
            "settings": settings,
            "reason": "run generator rounds in shadow",
            "actor": "backroom:test",
            "confirmation": generator_settings_confirmation(settings["mode"]),
        },
    )
    assert resp.status_code == status, resp.text
    return resp


async def _seed_agent(maker: async_sessionmaker[AsyncSession], rank: int) -> UUID:
    agent_id = uuid4()
    now = datetime.now(UTC)
    async with maker() as session, session.begin():
        session.add(
            Agent(
                agent_id=agent_id,
                miner_hotkey=f"5PanelMiner{rank}",
                name=f"panel-{rank}",
                sha256=f"{rank + 10:02d}" * 32,
                size_bytes=1024,
                status=AgentStatus.SCORED,
                screening_policy_version=SCREENING_POLICY_VERSION,
                created_at=now,
                screened_image_sha256="12" * 32,
                screened_image_size_bytes=123,
                screened_image_id="sha256:" + "34" * 32,
                screened_image_ref=f"ditto-screen/{agent_id}:latest",
                screened_image_upload_id=uuid4(),
                screened_image_verified_at=now,
            )
        )
    return agent_id


async def _seed_generator(
    maker: async_sessionmaker[AsyncSession],
    *,
    hotkey: str,
    owner: str,
    salt: str,
    qualified: bool = True,
    name: str | None = None,
) -> UUID:
    raw = _archive(salt)
    now = datetime.now(UTC)
    row = GeneratorSubmission(
        submission_id=uuid4(),
        miner_hotkey=hotkey,
        owner_key=owner,
        source_sha256=hashlib.sha256(raw).hexdigest(),
        tree_sha256=hashlib.sha256(salt.encode()).hexdigest(),
        source_bytes=raw,
        size_bytes=len(raw),
        module="example.com/gen",
        go_version="1.23",
        file_count=2,
        status="active",
        attempts=0,
        next_run_at=now,
        submitted_at=now - timedelta(hours=1),
        updated_at=now,
        qualified_at=now if qualified else None,
        name=name,
    )
    async with maker() as session, session.begin():
        session.add(row)
    return row.submission_id


async def _register_default(client: httpx.AsyncClient) -> str:
    raw = _archive("public-default")
    resp = await client.post(
        "/api/v1/admin/generator-competition/default-generator",
        headers=_ADMIN,
        json={
            "miner_hotkey": _VALIDATOR.ss58_address,
            "source_sha256": hashlib.sha256(raw).hexdigest(),
            "source_base64": base64.b64encode(raw).decode(),
            "reason": "the public default generator",
            "actor": "backroom:test",
            "confirmation": REGISTER_DEFAULT_GENERATOR_CONFIRMATION,
        },
    )
    assert resp.status_code == 200, resp.text
    return resp.json()["submission_id"]


async def _qualify_all(maker: async_sessionmaker[AsyncSession]) -> None:
    async with maker() as session, session.begin():
        for row in await session.scalars(select(GeneratorSubmission)):
            row.qualified_at = row.qualified_at or datetime.now(UTC)


@pytest.fixture(autouse=True)
def round_capable_fleet(monkeypatch: pytest.MonkeyPatch) -> None:
    """One validator can run every round contract, unless a test says not.

    Opening a round needs a validator able to run its contract; the tests
    below that exercise that gate replace this stand-in themselves.
    """
    import ditto.api_server.generator_rounds as rounds_mod

    async def _capable(*_args: Any, **_kwargs: Any) -> int:
        return 1

    monkeypatch.setattr(rounds_mod, "round_capable_validators", _capable)


_LOOP_EPOCH = {"epoch": 0}


def _head_at(epoch: int) -> EpochSchedule:
    last = 1000 + epoch * 360
    return EpochSchedule(
        netuid=118,
        subnet_epoch_index=epoch,
        last_epoch_block=last,
        pending_epoch_at=0,
        tempo=360,
        blocks_since_last_step=5,
        block=last + 5,
        block_hash=_BLOCK,
        block_timestamp=None,
        next_epoch_block=last + 360,
    )


def _position(epoch: int, *, block_hash: str = _BLOCK) -> ChainPosition:
    return ChainPosition(
        subnet_epoch_index=epoch,
        last_epoch_block=1000 + epoch * 360,
        last_epoch_block_hash=block_hash,
        tempo=360,
        block=1000 + epoch * 360 + 5,
    )


async def _advance(
    maker: async_sessionmaker[AsyncSession], epoch: int, **kwargs: Any
) -> list[str]:
    _LOOP_EPOCH["epoch"] = epoch
    async with maker() as session, session.begin():
        resolved = await load_settings(session)
        out = await advance_rounds(
            session,
            resolved=resolved,
            position=_position(epoch, **kwargs),
            now=datetime.now(UTC),
        )
    return out.actions


def _patch_panel(monkeypatch: pytest.MonkeyPatch, agents: list[UUID]) -> None:
    async def _select(_session: AsyncSession, *, size: int) -> list[dict[str, Any]]:
        return [
            {
                "agent_id": str(agent),
                "owner_key": f"coldkey:{index}",
                "miner_hotkey": f"5PanelMiner{index}",
                "champion": index == 0,
            }
            for index, agent in enumerate(agents[:size])
        ]

    monkeypatch.setattr(competition_mod, "select_panel", _select)


def _patch_lane(monkeypatch: pytest.MonkeyPatch) -> None:
    """Stand in for the fleet gates the canonical lanes already test."""

    async def _allowed(*_args: Any, **_kwargs: Any) -> bool:
        return True

    async def _compatible(*_args: Any, **_kwargs: Any) -> None:
        return None

    async def _slot(*_args: Any, **_kwargs: Any) -> str:
        return "slot-0"

    async def _grant(_session: AsyncSession, *, ticket: ValidatorTicket, **_: Any):
        return SimpleNamespace(
            grant_id=uuid4(),
            allowed_models=["model"],
            request_budget=100,
            token_budget=1000,
            expires_at=ticket.deadline,
            route_provider=None,
            route_profile=None,
        )

    async def _revoke(*_args: Any, **_kwargs: Any) -> None:
        return None

    import ditto.api_server.v13_scorer_cohort as cohort_mod

    monkeypatch.setattr(cohort_mod, "pinned_validator_allowed", _allowed)
    monkeypatch.setattr(
        lane_mod, "_round_column_capacity", lambda *_a, **_k: MAX_ROUND_COLUMN_CASES
    )
    monkeypatch.setattr(lane_mod.v, "_assert_validator_compatible", _compatible)
    monkeypatch.setattr(lane_mod.v, "_idle_retest_slot", _slot)
    monkeypatch.setattr(lane_mod, "ensure_inference_grant", _grant)
    monkeypatch.setattr(lane_mod, "revoke_ticket_inference", _revoke)
    import ditto.api_server.generator_rounds as rounds_mod
    import ditto.db.queries.inference as inference_mod

    monkeypatch.setattr(inference_mod, "revoke_ticket_inference", _revoke)
    del rounds_mod


def _generation(work: dict[str, Any], *, failing: frozenset[str] = frozenset()) -> dict:
    columns, packs = [], {}
    for column in work["columns"]:
        cid = column["column_id"]
        seed = round_column_seed(work["seed"], cid)
        refs = [
            {
                "case_id": f"k{i}",
                "fingerprint": hashlib.sha256(f"{seed}:{i}".encode()).hexdigest(),
            }
            for i in range(work["cases_per_column"])
        ]
        ok = cid not in failing
        columns.append(
            {
                "column_id": cid,
                "submission_id": column["submission_id"],
                "ok": ok,
                "build": {"ok": True, "duration_ms": 5},
                "seed": {
                    "seed": seed,
                    "validation": {
                        "valid": ok,
                        "case_count": len(refs),
                        "cases": refs,
                    },
                    "error": None if ok else "generator generate: exit",
                    "duration_ms": 7,
                },
                "error": None if ok else "generator generate: exit",
            }
        )
        if ok:
            packs[cid] = refs
    dataset = json.dumps(
        {"round": work["round_index"], "packs": packs}, sort_keys=True
    ).encode()
    return {
        "lease_id": work["lease_id"],
        "round_index": work["round_index"],
        "scorer_version": "challenge-scorer/3",
        "sandbox": "docker",
        "columns": columns,
        "dataset_sha256": hashlib.sha256(dataset).hexdigest(),
        "dataset_base64": base64.b64encode(dataset).decode(),
    }


def _signed_job() -> dict[str, Any]:
    payload = GeneratorRoundJobRequest(
        validator_hotkey=_VALIDATOR.ss58_address,
        slot_id="slot-0",
        nonce=uuid4(),
        requested_at=datetime.now(UTC),
    )
    payload.signature = _VALIDATOR.sign(payload.signing_message()).hex()
    return payload.model_dump(mode="json")


def _signed_score(
    job: dict[str, Any], case_ids: list[str], score: float, *, fault: bool = False
) -> dict:
    payload = GeneratorRoundScoreRequest(
        validator_hotkey=_VALIDATOR.ss58_address,
        round_index=job["round_index"],
        ticket_deadline=datetime.fromisoformat(job["deadline"]),
        dataset_sha256=job["dataset_sha256"],
        run_id=f"run-{job['agent_id']}",
        results=[
            GeneratorRoundCaseResult(
                case_id=cid, score=0.0 if fault else score, fault=fault
            )
            for cid in case_ids
        ],
    )
    payload.signature = _VALIDATOR.sign(
        payload.signing_message(UUID(job["agent_id"]))
    ).hex()
    return payload.model_dump(mode="json")


def _signed_fail(job: dict[str, Any], *, round_index: int | None = None) -> dict:
    payload = GeneratorRoundFailRequest(
        validator_hotkey=_VALIDATOR.ss58_address,
        round_index=job["round_index"] if round_index is None else round_index,
        ticket_deadline=datetime.fromisoformat(job["deadline"]),
        reason="scoring_error",
        nonce=uuid4(),
        requested_at=datetime.now(UTC),
    )
    payload.signature = _VALIDATOR.sign(
        payload.signing_message(UUID(job["agent_id"]))
    ).hex()
    return payload.model_dump(mode="json")


def _matrix_score(work: dict[str, Any]) -> dict[str, Any]:
    """A ScoreRound-shaped result for the leased matrix (Go computes the real
    one; this test pins what Platform persists from it)."""
    columns = []
    for index, column in enumerate(work["matrix"]["columns"]):
        cases = [
            {
                "case_id": ref["case_id"],
                "fingerprint": ref["fingerprint"],
                "status": "discriminating",
                "panel_size": 3,
                "solvers": 2,
                "solver_owners": 2,
                "mean_score": 0.5,
                "champion_failed": False,
                "credit": 0.5,
            }
            for ref in column["cases"]
        ]
        columns.append(
            {
                "column_id": column["column_id"],
                "pack": {
                    "status": "scored",
                    "score": 0.1 * (index + 1),
                    "raw_credit": 0.5 * len(cases),
                    "discriminating": len(cases),
                    "trivial": 0,
                    "unsolved": 0,
                    "duplicate": 0,
                    "unsolved_rate": 0,
                    "cases": cases,
                },
            }
        )
    agents = [
        {
            "agent_id": agent["agent_id"],
            "rank": rank + 1,
            "pairwise_score": 1 - rank / 2,
            "wins": 2 - rank,
            "ties": 0,
            "losses": rank,
            "opponents": 2,
            "common_mean": 0.5,
            "common_cases": 8,
        }
        for rank, agent in enumerate(work["matrix"]["agents"])
    ]
    return {
        "lease_id": work["lease_id"],
        "round_index": work["round_index"],
        "scorer_version": "challenge-scorer/3",
        "score": {"columns": columns, "agents": agents},
    }


_JOB_URL = "/api/v1/validator/generator-round-job"


async def _generate_round(client: httpx.AsyncClient) -> list[str]:
    """Generate the leased round's dataset; returns its case ids."""
    work = (
        await client.get("/api/v1/generator-scorer/round-work", headers=_SCORER)
    ).json()["work"]
    assert work["kind"] == "generate"
    generated = _generation(work)
    resp = await client.post(
        "/api/v1/generator-scorer/round-results", headers=_SCORER, json=generated
    )
    assert resp.status_code == 200 and resp.json()["status"] == "running", resp.text
    return [
        f"{column['column_id']}/{ref['case_id']}"
        for column in generated["columns"]
        for ref in column["seed"]["validation"]["cases"]
    ]


async def _lease_job(client: httpx.AsyncClient) -> dict[str, Any] | None:
    resp = await client.post(
        _JOB_URL,
        headers={"X-Validator-Hotkey": _VALIDATOR.ss58_address},
        json=_signed_job(),
    )
    if resp.status_code == 204:
        return None
    assert resp.status_code == 200, resp.text
    return resp.json()


async def _report(
    client: httpx.AsyncClient,
    job: dict[str, Any],
    case_ids: list[str],
    *,
    fault: bool = False,
) -> None:
    resp = await client.post(
        f"/api/v1/validator/agent/{job['agent_id']}/generator-round-score",
        json=_signed_score(job, case_ids, 0.75, fault=fault),
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["accepted"] is True


async def _ban_agent(maker: async_sessionmaker[AsyncSession], agent_id: UUID) -> None:
    async with maker() as session, session.begin():
        agent = await session.get(Agent, agent_id)
        assert agent is not None
        agent.status = AgentStatus.BANNED


async def _ban_hotkey(maker: async_sessionmaker[AsyncSession], hotkey: str) -> None:
    async with maker() as session, session.begin():
        session.add(BannedHotkey(hotkey=hotkey, reason="test ban"))


def test_derivations_match_the_go_contract() -> None:
    vectors = json.loads(_VECTORS.read_text())
    assert vectors["derivations"]
    for v in vectors["derivations"]:
        secret = bytes.fromhex(v["secret_hex"])
        assert round_commitment(v["round"], secret) == v["commitment"]
        seed = round_seed(v["round"], secret, v["open_block_hash"])
        assert seed == v["seed"]
        for column_id, column_seed in v["column_seeds"].items():
            assert round_column_seed(seed, column_id) == column_seed
    assert onchain_commitment_payload(7, "ab" * 32) == b"dgr1:7:" + b"ab" * 32
    assert len(onchain_commitment_payload(2**40, "ab" * 32)) <= 128


class TestRoundLifecycle:
    async def test_full_round(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        chain = _install(app, session_maker)
        # Round 4 reruns round 3's matrix on purpose (fingerprint claims).
        await _apply_settings(
            client, validator_rounds_enabled=True, skip_unchanged_rounds=False
        )
        agents = [await _seed_agent(session_maker, rank) for rank in range(3)]
        _patch_panel(monkeypatch, agents)
        _patch_lane(monkeypatch)
        default_id = await _register_default(client)
        miner_a = await _seed_generator(
            session_maker,
            hotkey="5GenMinerA",
            owner="coldkey:ga",
            salt="a",
            name="Alpha gen",
        )
        miner_b = await _seed_generator(
            session_maker, hotkey="5GenMinerB", owner="coldkey:gb", salt="b"
        )
        await _qualify_all(session_maker)

        # First tick: round 2 (epochs 8..11) was never committed, so it is
        # void; round 3 is committed a round ahead.
        actions = await _advance(session_maker, 9)
        assert "round 2: void (not committed in time)" in actions
        assert "round 3: committed" in actions
        async with session_maker() as session:
            committed = await get_round(session, 3)
            assert committed is not None and committed.status == "committed"
            assert committed.commitment == round_commitment(3, committed.secret)
            secret = committed.secret
        # Ticking again at the same position changes nothing.
        assert await _advance(session_maker, 9) == []

        # Round 3 opens on its first epoch: the seed binds the committed
        # secret to the block the epoch fired at.
        await _advance(session_maker, 12)
        async with session_maker() as session:
            row = await get_round(session, 3)
            assert row is not None and row.status == "generating"
            assert row.seed == round_seed(3, secret, _BLOCK)
            assert row.open_epoch_index == 12 and row.open_block_hash == _BLOCK
            columns = row.columns or []
            assert [c["counted"] for c in columns] == [True] * 5
            ids = [c["submission_id"] for c in columns]
            assert ids[:2] == sorted([str(miner_a), str(miner_b)], key=ids.index)
            assert {ids[0], ids[1]} == {str(miner_a), str(miner_b)}
            assert ids[2:] == [default_id] * 3
            assert [c["owner_key"] for c in columns[2:]] == [""] * 3
            assert len(row.panel or []) == 3
            assert (await get_round(session, 4)) is not None

        # Public: no secret or seed before the reveal.
        public = (await client.get("/api/v1/generator/rounds/3")).json()
        assert public["summary"]["secret_hex"] is None
        assert public["summary"]["seed"] is None
        assert public["summary"]["commitment"] == round_commitment(3, secret)

        # Scorer generates the dataset.
        work = (
            await client.get("/api/v1/generator-scorer/round-work", headers=_SCORER)
        ).json()["work"]
        assert work["kind"] == "generate" and work["round_index"] == 3
        assert len(work["columns"]) == 5
        assert base64.b64decode(work["columns"][0]["source_base64"])[:2] == b"\x1f\x8b"
        assert (
            await client.get("/api/v1/generator-scorer/round-work", headers=_SCORER)
        ).json()["work"] is None
        generated = _generation(work)
        resp = await client.post(
            "/api/v1/generator-scorer/round-results", headers=_SCORER, json=generated
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["status"] == "running"
        replay = await client.post(
            "/api/v1/generator-scorer/round-results", headers=_SCORER, json=generated
        )
        assert replay.status_code == 409

        # No lease too close to the round's close: closing revokes the run's
        # inference grant mid-seed, so the run could only fault every case.
        # The head is read at lease time; an unreadable chain declines too.
        async with session_maker() as session:
            row = await get_round(session, 3)
            assert row is not None and row.open_block is not None
            close_block = row.open_block + row.epochs_per_round * 360
        first = row.round_index * row.epochs_per_round
        last_epoch = first + row.epochs_per_round - 1
        for read in (
            AsyncMock(
                return_value=_head(
                    epoch=last_epoch,
                    last_epoch_block=close_block - 360,
                    block=close_block - 10,
                )
            ),
            AsyncMock(side_effect=RuntimeError("rpc down")),
        ):
            chain.read_epoch_schedule = read
            declined = await client.post(
                "/api/v1/validator/generator-round-job",
                headers={"X-Validator-Hotkey": _VALIDATOR.ss58_address},
                json=_signed_job(),
            )
            assert declined.status_code == 204, declined.text
        chain.read_epoch_schedule = AsyncMock(
            return_value=_head(
                epoch=first, last_epoch_block=row.open_block, block=row.open_block + 5
            )
        )

        # Validators run every panel agent on round tickets.
        case_ids: list[str] = []
        for column in generated["columns"]:
            case_ids += [
                f"{column['column_id']}/{ref['case_id']}"
                for ref in column["seed"]["validation"]["cases"]
            ]
        seen: set[str] = set()
        for index in range(3):
            job_resp = await client.post(
                "/api/v1/validator/generator-round-job",
                headers={"X-Validator-Hotkey": _VALIDATOR.ss58_address},
                json=_signed_job(),
            )
            assert job_resp.status_code == 200, job_resp.text
            job = job_resp.json()
            assert job["dataset_sha256"] == generated["dataset_sha256"]
            assert job["case_count"] == 40 and job["seed"] >= 1
            assert job["agent_id"] not in seen
            seen.add(job["agent_id"])
            async with session_maker() as session:
                ticket = await session.get(
                    ValidatorTicket,
                    (UUID(job["agent_id"]), 13, _VALIDATOR.ss58_address),
                )
                assert ticket is not None
                assert ticket.purpose == TicketPurpose.GENERATOR_ROUND
                # A round-created row has had no scoring lease (SN-334).
                assert ticket.attempt_count == 0
            if index == 0:
                download = PrivateDatasetRequest(
                    validator_hotkey=_VALIDATOR.ss58_address,
                    dataset_sha256=job["dataset_sha256"],
                    deadline=datetime.fromisoformat(job["deadline"]),
                    nonce=uuid4(),
                    requested_at=datetime.now(UTC),
                    signature="0" * 128,
                )
                download.signature = _VALIDATOR.sign(
                    download.signing_message(UUID(job["agent_id"]))
                ).hex()
                body = await client.post(
                    f"/api/v1/validator/agent/{job['agent_id']}/private-dataset",
                    json=download.model_dump(mode="json"),
                )
                assert body.status_code == 200, body.text
                assert body.content == base64.b64decode(generated["dataset_base64"])
                # Results must cover exactly the round's cases.
                partial = _signed_score(job, case_ids[:-1], 1.0)
                assert (
                    await client.post(
                        f"/api/v1/validator/agent/{job['agent_id']}/generator-round-score",
                        json=partial,
                    )
                ).status_code == 422
            scored = await client.post(
                f"/api/v1/validator/agent/{job['agent_id']}/generator-round-score",
                json=_signed_score(job, case_ids, 1.0 - index * 0.4),
            )
            assert scored.status_code == 200, scored.text
            assert scored.json()["accepted"] is True
        # Every panel agent reported, so the round closed early.
        async with session_maker() as session:
            row = await get_round(session, 3)
            assert row is not None and row.status == "scoring"
        assert (
            await client.post(
                "/api/v1/validator/generator-round-job",
                headers={"X-Validator-Hotkey": _VALIDATOR.ss58_address},
                json=_signed_job(),
            )
        ).status_code == 204

        detail = (await client.get(f"{_ROUNDS_URL}/3", headers=_ADMIN)).json()
        assert len(detail["results"]) == 3 and detail["pending_agents"] == []
        assert {a["status"] for a in detail["attempts"]} == {"completed"}
        assert detail["seed"] == round_seed(3, secret, _BLOCK)
        assert detail["summary"]["dataset_sha256"] == generated["dataset_sha256"]

        # Scorer scores the matrix.
        work = (
            await client.get("/api/v1/generator-scorer/round-work", headers=_SCORER)
        ).json()["work"]
        assert work["kind"] == "score"
        assert len(work["matrix"]["agents"]) == 3
        assert len(work["matrix"]["columns"]) == 5
        assert work["matrix"]["claimed_fingerprints"] == []
        assert work["params"]["target_cases"] == 8
        resp = await client.post(
            "/api/v1/generator-scorer/round-score",
            headers=_SCORER,
            json=_matrix_score(work),
        )
        assert resp.status_code == 200, resp.text
        async with session_maker() as session:
            row = await get_round(session, 3)
            assert row is not None and row.status == "scored"
            a = await session.get(GeneratorSubmission, miner_a)
            assert a is not None and a.round_scored_index == 3
            assert a.round_score is not None

        ledger = (await client.get("/api/v1/generator/board")).json()
        assert {e["miner_hotkey"] for e in ledger["entries"]} == {
            "5GenMinerA",
            "5GenMinerB",
        }
        assert all(e["round_index"] == 3 for e in ledger["entries"])
        assert all(e["weight_eligible"] is False for e in ledger["entries"])
        # The public board adds identity and recent form; the validator
        # ledger keeps its plain shape.
        board = {e["miner_hotkey"]: e for e in ledger["entries"]}
        assert board["5GenMinerA"]["name"] == "Alpha gen"
        assert board["5GenMinerA"]["version"] == 1
        assert board["5GenMinerB"]["name"] is None
        for entry in board.values():
            assert entry["rounds_in_window"] == 1
            assert [p["round_index"] for p in entry["recent"]] == [3]
            assert entry["recent"][0]["score"] == entry["score"]
            assert 1 <= entry["recent"][0]["rank"] <= entry["recent"][0]["columns"]
        detail_a = (await client.get(f"/api/v1/generator/submissions/{miner_a}")).json()
        assert detail_a["submission"]["name"] == "Alpha gen"
        [held] = detail_a["rounds"]
        assert held["round_index"] == 3 and held["counted"] is True
        assert held["score"] == board["5GenMinerA"]["score"]
        assert held["columns"] == 5 and held["panel_size"] == 3
        assert held["discriminating"] == board["5GenMinerA"]["discriminating_cases"]
        # A v13 round's packs declare no policy: each column graded at v13.
        assert held["grading_bench_version"] == 13
        # ``enforce`` marks the same qualified miner generators eligible and
        # changes nothing else about the ledger.
        await _apply_settings(client, mode="enforce", skip_unchanged_rounds=False)
        enforced = (await client.get("/api/v1/generator/board")).json()
        assert enforced["mode"] == "enforce"
        assert [(e["miner_hotkey"], e["score"]) for e in enforced["entries"]] == [
            (e["miner_hotkey"], e["score"]) for e in ledger["entries"]
        ]
        assert all(e["weight_eligible"] is True for e in enforced["entries"])
        # An unqualified generator is never paid, even with a scored column.
        async with session_maker() as session:
            a = await session.get(GeneratorSubmission, miner_a)
            assert a is not None
            qualified_at, a.qualified_at = a.qualified_at, None
            await session.commit()
        unqualified = (await client.get("/api/v1/generator/board")).json()
        assert {
            e["miner_hotkey"]: e["weight_eligible"] for e in unqualified["entries"]
        } == {"5GenMinerA": False, "5GenMinerB": True}
        async with session_maker() as session:
            a = await session.get(GeneratorSubmission, miner_a)
            assert a is not None
            a.qualified_at = qualified_at
            await session.commit()
        # A round scored before the freshness window stops counting.
        async with session_maker() as session:
            row = await get_round(session, 3)
            assert row is not None and row.scored_at is not None
            scored_at = row.scored_at
            row.scored_at = scored_at - timedelta(days=ledger["window_days"] + 1)
            await session.commit()
        stale = (await client.get("/api/v1/generator/board")).json()
        assert stale["entries"] == [] and stale["count"] == 0
        async with session_maker() as session:
            row = await get_round(session, 3)
            assert row is not None
            row.scored_at = scored_at
            await session.commit()
        await _apply_settings(client, mode="shadow", skip_unchanged_rounds=False)
        public = (await client.get("/api/v1/generator/rounds/3")).json()
        assert len(public["standings"]) == 3
        assert public["columns"][2]["miner_hotkey"] is None
        named = {c["miner_hotkey"]: c["name"] for c in public["columns"]}
        assert named["5GenMinerA"] == "Alpha gen" and named[None] is None
        assert {s["agent_name"] for s in public["standings"]} == {
            "panel-0",
            "panel-1",
            "panel-2",
        }
        assert all(s["miner_hotkey"] for s in public["standings"])
        candidates = (
            await client.get(
                "/api/v1/admin/generator-competition/promotion-candidates",
                headers=_ADMIN,
            )
        ).json()["candidates"]
        assert len(candidates) == 40 and candidates[0]["round_index"] == 3

        # A rejected generator's round cases stop claiming their fingerprints.
        async with session_maker() as session:
            held = list(
                await session.scalars(
                    select(GeneratorRoundCaseVerdict.fingerprint).where(
                        GeneratorRoundCaseVerdict.submission_id == miner_a,
                        GeneratorRoundCaseVerdict.status == "discriminating",
                    )
                )
            )
            assert held
            assert await claimed_fingerprints(session, fingerprints=held) == sorted(
                set(held)
            )
            a = await session.get(GeneratorSubmission, miner_a)
            assert a is not None
            a.status = "rejected"
            await session.flush()
            assert await claimed_fingerprints(session, fingerprints=held) == []
            await session.rollback()

        # A later round claims round 3's fingerprints as duplicates.
        await _advance(session_maker, 16)
        async with session_maker() as session:
            nxt = await get_round(session, 4)
            assert nxt is not None and nxt.status == "generating"
            # Scored generators fill counted columns first, best score first.
            assert [c["submission_id"] for c in nxt.columns or []][:2] == [
                str(miner_b),
                str(miner_a),
            ] or [c["submission_id"] for c in nxt.columns or []][:2] == [
                str(miner_a),
                str(miner_b),
            ]

        # Reveal after the privacy window (6 subnet epochs from its first).
        await _advance(session_maker, 36)
        public = (await client.get("/api/v1/generator/rounds/3")).json()
        assert public["summary"]["secret_hex"] == secret.hex()
        assert public["summary"]["seed"] == round_seed(3, secret, _BLOCK)
        listing = (await client.get("/api/v1/generator/rounds")).json()
        assert listing["rounds"][0]["round_index"] >= 9

    async def test_round_generation_failure_rejects_miner_columns_only(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _install(app, session_maker)
        await _apply_settings(client, counted_columns=2, challenger_columns=0)
        agents = [await _seed_agent(session_maker, rank) for rank in range(3)]
        _patch_panel(monkeypatch, agents)
        default_id = await _register_default(client)
        miner = await _seed_generator(
            session_maker, hotkey="5GenMinerA", owner="coldkey:ga", salt="a"
        )
        # The generator the miner's upload superseded on the same hotkey.
        prior = await _seed_generator(
            session_maker, hotkey="5GenMinerA", owner="coldkey:ga", salt="a0"
        )
        async with session_maker() as session, session.begin():
            row = await session.get(GeneratorSubmission, prior)
            assert row is not None
            row.status = "superseded"
            row.status_reason = f"superseded by {miner}"
            row.submitted_at -= timedelta(hours=2)
        await _qualify_all(session_maker)
        await _advance(session_maker, 3)
        await _advance(session_maker, 4)
        work = (
            await client.get("/api/v1/generator-scorer/round-work", headers=_SCORER)
        ).json()["work"]
        assert [c["submission_id"] for c in work["columns"]] == [
            str(miner),
            default_id,
        ]
        generated = _generation(work, failing=frozenset({"c0"}))
        resp = await client.post(
            "/api/v1/generator-scorer/round-results", headers=_SCORER, json=generated
        )
        assert resp.status_code == 200 and resp.json()["status"] == "running"
        async with session_maker() as session:
            row = await session.get(GeneratorSubmission, miner)
            assert row is not None and row.status == "rejected"
            assert (row.status_reason or "").startswith("round_generation_failed")
            # SN-487: the failed upload cannot freeze the generator it
            # superseded; that one is back, to qualify and be re-measured.
            restored = await session.get(GeneratorSubmission, prior)
            assert restored is not None and restored.status == "active"
            assert restored.qualified_at is None
            default = await session.get(GeneratorSubmission, UUID(default_id))
            assert default is not None and default.status == "active"
            rnd = await get_round(session, 1)
            assert rnd is not None and set(rnd.column_cases or {}) == {"c1"}

    async def test_a_stale_scorer_refusing_the_case_count_never_rejects(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Round 25968: a scorer older than cases_per_column refused every
        column. That is an infrastructure fault: the round voids with an infra
        reason and no miner generator is rejected, whether the scorer reports
        it as a fault or (legacy) as each column's error."""
        _install(app, session_maker)
        await _apply_settings(client, counted_columns=2, challenger_columns=0)
        agents = [await _seed_agent(session_maker, rank) for rank in range(3)]
        _patch_panel(monkeypatch, agents)
        await _register_default(client)
        miner = await _seed_generator(
            session_maker, hotkey="5GenMinerA", owner="coldkey:ga", salt="a"
        )
        await _qualify_all(session_maker)
        await _advance(session_maker, 3)
        await _advance(session_maker, 4)
        work = (
            await client.get("/api/v1/generator-scorer/round-work", headers=_SCORER)
        ).json()["work"]
        generated = _generation(work, failing=frozenset({"c0", "c1"}))
        refusal = "request cases must be in 8..64"
        for column in generated["columns"]:
            column["error"] = refusal
            column["seed"]["error"] = refusal
        resp = await client.post(
            "/api/v1/generator-scorer/round-results", headers=_SCORER, json=generated
        )
        assert resp.status_code == 200 and resp.json()["status"] == "void"
        async with session_maker() as session:
            row = await session.get(GeneratorSubmission, miner)
            assert row is not None and row.status == "active"
            assert row.status_reason is None
            rnd = await get_round(session, 1)
            assert rnd is not None and rnd.status == "void"
            assert (rnd.void_reason or "").startswith("infra: scorer")
            assert refusal in (rnd.void_reason or "")
            assert (rnd.generation or {})["scorer_fault"]["error_kind"] == (
                "unsupported_request"
            )

    async def test_scorer_round_faults_void_or_release(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _install(app, session_maker)
        await _apply_settings(client, counted_columns=2, challenger_columns=0)
        agents = [await _seed_agent(session_maker, rank) for rank in range(3)]
        _patch_panel(monkeypatch, agents)
        await _register_default(client)
        miner = await _seed_generator(
            session_maker, hotkey="5GenMinerA", owner="coldkey:ga", salt="a"
        )
        await _qualify_all(session_maker)
        await _advance(session_maker, 3)
        await _advance(session_maker, 4)
        work = (
            await client.get("/api/v1/generator-scorer/round-work", headers=_SCORER)
        ).json()["work"]
        fault = {
            "work": "round",
            "lease_id": work["lease_id"],
            "round_index": work["round_index"],
            "error_kind": "sandbox",
            "detail": "generator sandbox failure: docker daemon unavailable",
            "scorer_version": "challenge-scorer/4",
        }
        stale = {**fault, "lease_id": str(uuid4())}
        assert (
            await client.post(
                "/api/v1/generator-scorer/fault", headers=_SCORER, json=stale
            )
        ).status_code == 409
        resp = await client.post(
            "/api/v1/generator-scorer/fault", headers=_SCORER, json=fault
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["action"] == "released"
        # Released, so the round re-leases at once rather than after the TTL.
        again = (
            await client.get("/api/v1/generator-scorer/round-work", headers=_SCORER)
        ).json()["work"]
        assert again is not None and again["round_index"] == work["round_index"]
        resp = await client.post(
            "/api/v1/generator-scorer/fault",
            headers=_SCORER,
            json={
                **fault,
                "lease_id": again["lease_id"],
                "error_kind": "unsupported_request",
                "detail": "generator request outside this scorer's contract: "
                "request cases must be in 8..64",
            },
        )
        assert resp.status_code == 200, resp.text
        assert resp.json() == {
            "work": "round",
            "action": "voided",
            "submission_status": None,
            "round_status": "void",
        }
        async with session_maker() as session:
            row = await session.get(GeneratorSubmission, miner)
            assert row is not None and row.status == "active"
            rnd = await get_round(session, work["round_index"])
            assert rnd is not None and (rnd.void_reason or "").startswith("infra:")
            assert len((rnd.generation or {})["scorer_faults"]) == 1

    async def test_rounds_the_scorer_cannot_run_void_as_infra(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """A 70-case round is voided with an infra reason when the polling
        scorer advertises MaxCases 64 (at lease) and when the live scorer does
        (at open), and no generator is rejected."""
        _install(app, session_maker)
        await _apply_settings(
            client, counted_columns=2, challenger_columns=0, cases_per_seed=70
        )
        agents = [await _seed_agent(session_maker, rank) for rank in range(3)]
        _patch_panel(monkeypatch, agents)
        await _register_default(client)
        miner = await _seed_generator(
            session_maker, hotkey="5GenMinerA", owner="coldkey:ga", salt="a"
        )
        await _qualify_all(session_maker)
        await _advance(session_maker, 3)
        await _advance(session_maker, 4)
        stale: dict[str, str | int] = {
            "scorer_id": "scorer-1",
            "scorer_version": "challenge-scorer/4",
            "min_cases": 8,
            "max_cases": 64,
        }
        resp = await client.get(
            "/api/v1/generator-scorer/round-work", headers=_SCORER, params=stale
        )
        assert resp.status_code == 200 and resp.json()["work"] is None
        async with session_maker() as session:
            rnd = await get_round(session, 1)
            assert rnd is not None and rnd.status == "void"
            assert (rnd.void_reason or "").startswith("infra: generator scorer")
            assert "8..64" in (rnd.void_reason or "")
            row = await session.get(GeneratorSubmission, miner)
            assert row is not None and row.status == "active"

        # The heartbeat is now live, so the next round voids at open.
        await _advance(session_maker, 7)
        await _advance(session_maker, 8)
        async with session_maker() as session:
            rnd = await get_round(session, 2)
            assert rnd is not None and rnd.status == "void"
            assert (rnd.void_reason or "").startswith("infra: generator scorer")

    async def test_round_end_without_enough_results_voids_and_frees_leases(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _install(app, session_maker)
        await _apply_settings(client, validator_rounds_enabled=True)
        agents = [await _seed_agent(session_maker, rank) for rank in range(3)]
        _patch_panel(monkeypatch, agents)
        _patch_lane(monkeypatch)
        await _register_default(client)
        await _qualify_all(session_maker)
        await _advance(session_maker, 3)
        await _advance(session_maker, 4)
        work = (
            await client.get("/api/v1/generator-scorer/round-work", headers=_SCORER)
        ).json()["work"]
        await client.post(
            "/api/v1/generator-scorer/round-results",
            headers=_SCORER,
            json=_generation(work),
        )
        job = (
            await client.post(
                "/api/v1/validator/generator-round-job",
                headers={"X-Validator-Hotkey": _VALIDATOR.ss58_address},
                json=_signed_job(),
            )
        ).json()

        # A failure that names another round changes nothing.
        misnamed = await client.post(
            f"/api/v1/validator/agent/{job['agent_id']}/generator-round-fail",
            headers={"X-Validator-Hotkey": _VALIDATOR.ss58_address},
            json=_signed_fail(job, round_index=99),
        )
        assert misnamed.status_code == 409, misnamed.text
        async with session_maker() as session:
            attempt = await session.scalar(
                select(GeneratorRoundAttempt).where(
                    GeneratorRoundAttempt.agent_id == UUID(job["agent_id"])
                )
            )
            assert attempt is not None and attempt.status == "leased"

        # Operator releases the quiet validator's lease.
        released = await client.post(
            f"{_ROUNDS_URL}/1/release-lease",
            headers=_ADMIN,
            json={
                "agent_id": job["agent_id"],
                "validator_hotkey": _VALIDATOR.ss58_address,
                "reason": "validator went quiet mid-run",
                "actor": "backroom:test",
                "confirmation": RELEASE_ROUND_LEASE_CONFIRMATION,
            },
        )
        assert released.status_code == 200, released.text
        assert job["agent_id"] in released.json()["pending_agents"]
        async with session_maker() as session:
            audit = (
                await session.scalars(
                    select(GeneratorOperatorAction).order_by(GeneratorOperatorAction.id)
                )
            ).all()
            assert [(a.action, a.subject, a.actor) for a in audit][1:] == [
                ("release_lease", "round:1", "backroom:test")
            ]
            assert audit[0].action == "register_default_generator"
        relet = (
            await client.post(
                "/api/v1/validator/generator-round-job",
                headers={"X-Validator-Hotkey": _VALIDATOR.ss58_address},
                json=_signed_job(),
            )
        ).json()

        # The round ends with no results: void, and the live lease is expired.
        await _advance(session_maker, 8)
        async with session_maker() as session:
            row = await get_round(session, 1)
            assert row is not None and row.status == "void"
            assert (row.void_reason or "").startswith("insufficient_panel: 0 ")
            ticket = await session.get(
                ValidatorTicket, (UUID(relet["agent_id"]), 13, _VALIDATOR.ss58_address)
            )
            assert ticket is not None and ticket.status == TicketStatus.EXPIRED
            attempts = (
                await session.scalars(
                    select(GeneratorRoundAttempt).where(
                        GeneratorRoundAttempt.round_index == 1
                    )
                )
            ).all()
            assert {a.status for a in attempts} == {"failed"}

    async def test_a_seventy_case_column_round_leases_only_where_it_fits(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """At 70 cases per column a round is 350 cases: it is leased only to a
        validator whose scorer runs 70-case columns, and only while the round
        has the scaled cutoff (~28 minutes) left."""
        chain = _install(app, session_maker)
        await _apply_settings(client, validator_rounds_enabled=True, cases_per_seed=70)
        agents = [await _seed_agent(session_maker, rank) for rank in range(3)]
        _patch_panel(monkeypatch, agents)
        _patch_lane(monkeypatch)
        await _register_default(client)
        await _qualify_all(session_maker)
        await _advance(session_maker, 9)
        await _advance(session_maker, 12)
        work = (
            await client.get("/api/v1/generator-scorer/round-work", headers=_SCORER)
        ).json()["work"]
        assert work["cases_per_column"] == 70 and len(work["columns"]) == 5
        resp = await client.post(
            "/api/v1/generator-scorer/round-results",
            headers=_SCORER,
            json=_generation(work),
        )
        assert resp.status_code == 200, resp.text
        async with session_maker() as session:
            row = await get_round(session, 3)
            assert row is not None and row.open_block is not None
        close_block = row.open_block + row.epochs_per_round * 360
        last_epoch = row.round_index * row.epochs_per_round + row.epochs_per_round - 1

        def _left(minutes: int) -> AsyncMock:
            return AsyncMock(
                return_value=_head(
                    epoch=last_epoch,
                    last_epoch_block=close_block - 360,
                    block=close_block - minutes * 60 // 12,
                )
            )

        async def _request() -> httpx.Response:
            return await client.post(
                "/api/v1/validator/generator-round-job",
                headers={"X-Validator-Hotkey": _VALIDATOR.ss58_address},
                json=_signed_job(),
            )

        # A validator released with the 32-case column gets nothing.
        chain.read_epoch_schedule = _left(60)
        monkeypatch.setattr(lane_mod, "_round_column_capacity", lambda *_a, **_k: 32)
        assert (await _request()).status_code == 204
        monkeypatch.setattr(
            lane_mod,
            "_round_column_capacity",
            lambda *_a, **_k: MAX_ROUND_COLUMN_CASES,
        )
        # 25 minutes clears the 20-minute floor but not this round's cutoff.
        chain.read_epoch_schedule = _left(25)
        assert (await _request()).status_code == 204
        chain.read_epoch_schedule = _left(30)
        job = await _request()
        assert job.status_code == 200, job.text
        assert job.json()["case_count"] == 350

    async def test_a_round_reached_after_its_first_epoch_is_void(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _install(app, session_maker)
        await _apply_settings(client)
        agents = [await _seed_agent(session_maker, rank) for rank in range(3)]
        _patch_panel(monkeypatch, agents)
        await _register_default(client)
        await _qualify_all(session_maker)
        await _advance(session_maker, 3)  # commits round 1 (epochs 4..7)
        actions = await _advance(session_maker, 5)  # the loop missed epoch 4
        assert "round 1: void (opening epoch missed)" in actions
        async with session_maker() as session:
            row = await get_round(session, 1)
            assert row is not None and row.status == "void" and row.seed is None
            assert row.void_reason == "round opening epoch was missed"

    async def test_an_interval_change_never_remaps_an_open_round(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _install(app, session_maker)
        await _apply_settings(client)
        agents = [await _seed_agent(session_maker, rank) for rank in range(3)]
        _patch_panel(monkeypatch, agents)
        await _register_default(client)
        await _qualify_all(session_maker)
        await _advance(session_maker, 3)  # commits round 1 (epochs 4..7)

        # A committed round never opened, so it is voided with the change.
        await _apply_settings(client, epochs_per_round=5)
        async with session_maker() as session:
            row = await get_round(session, 1)
            assert row is not None and row.status == "void"
            assert row.void_reason == "round interval changed from 4 to 5"

        # The voided index keeps its span and is never reused: the next round
        # is round 2, opening where round 1 ends (epochs 8..12 under 5), and
        # once it opens it blocks the change.
        assert "round 2: committed" in await _advance(session_maker, 4)
        await _advance(session_maker, 8)  # opens it
        async with session_maker() as session:
            opened = await get_round(session, 2)
            assert opened is not None
            assert opened.status in ("generating", "running")
            assert (opened.first_epoch_index, opened.epochs_per_round) == (8, 5)
            nxt = await get_round(session, 3)
            assert nxt is not None and nxt.first_epoch_index == 13
        refused = await _apply_settings(client, status=409, epochs_per_round=4)
        assert "are open" in refused.text

    async def test_a_longer_interval_keeps_indexes_and_reveals_on_schedule(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """1 -> 4 epochs per round, the way production moves at epoch ~26k.

        ``epoch // 4`` would put the current round far below rounds that
        already ran; they would never close or reveal, and the next round
        would land on an index below them. Indexes must keep increasing and
        every earlier round must reveal ``privacy_window_rounds`` epochs after
        its own first epoch, exactly as it would have without the change."""
        _install(app, session_maker)
        await _apply_settings(client, epochs_per_round=1, privacy_window_rounds=6)
        agents = [await _seed_agent(session_maker, rank) for rank in range(3)]
        _patch_panel(monkeypatch, agents)
        await _register_default(client)
        await _qualify_all(session_maker)
        base = 26_040
        await _advance(session_maker, base - 1)  # commits round base
        for epoch in range(base, base + 3):
            await _advance(session_maker, epoch)
        # Every earlier round is finished and none is open, as the
        # settings write requires: void the opened ones directly.
        async with session_maker() as session, session.begin():
            for index in range(base, base + 3):
                row = await get_round(session, index, for_update=True)
                assert row is not None and row.first_epoch_index == index
                if row.status != "void":
                    row.status = "void"
                    row.void_reason = "test: finished"
                    row.closed_at = datetime.now(UTC)
                    row.lease_id = None
                    row.lease_expires_at = None

        await _apply_settings(client, epochs_per_round=4, privacy_window_rounds=6)
        async with session_maker() as session:
            ahead = await get_round(session, base + 3)
            assert ahead is not None and ahead.status == "void"
            assert (ahead.first_epoch_index, ahead.epochs_per_round) == (base + 3, 1)

        # Still inside round base+2's epoch: nothing renumbers and no round
        # below base+2 is created.
        await _advance(session_maker, base + 2)
        async with session_maker() as session:
            assert await get_round(session, (base + 2) // 4) is None
        # The voided round's epoch: the first 4-epoch round is committed
        # right after it, one index later.
        assert f"round {base + 4}: committed" in await _advance(session_maker, base + 3)
        async with session_maker() as session:
            first_long = await get_round(session, base + 4)
            assert first_long is not None
            assert (first_long.first_epoch_index, first_long.epochs_per_round) == (
                base + 4,
                4,
            )
        # It opens on its first epoch and spans four; the next follows it.
        actions = await _advance(session_maker, base + 4)
        assert f"round {base + 4}: void (opening epoch missed)" not in actions
        assert f"round {base + 5}: committed" in actions
        async with session_maker() as session:
            opened = await get_round(session, base + 4)
            assert opened is not None and opened.open_epoch_index == base + 4
            nxt = await get_round(session, base + 5)
            assert nxt is not None and nxt.first_epoch_index == base + 8
        for epoch in range(base + 5, base + 8):
            assert f"round {base + 5}" not in " ".join(
                await _advance(session_maker, epoch)
            )

        # Reveals stay on each round's original schedule: round r at epoch
        # r + 6, whatever the cadence is now.
        async with session_maker() as session:
            revealed = {
                row.round_index: row.revealed_at is not None
                for row in await session.scalars(
                    select(GeneratorRound).where(GeneratorRound.round_index >= base)
                )
            }
        assert revealed[base] and revealed[base + 1]
        assert not revealed[base + 2] and not revealed[base + 3]
        await _advance(session_maker, base + 8)
        async with session_maker() as session:
            row = await get_round(session, base + 2)
            assert row is not None and row.revealed_at is not None

    async def test_mode_off_and_missing_generators(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _install(app, session_maker)
        assert await _advance(session_maker, 5) == []  # mode off: nothing
        await _apply_settings(client)
        agents = [await _seed_agent(session_maker, rank) for rank in range(3)]
        _patch_panel(monkeypatch, agents)
        preview = (await client.get(f"{_ROUNDS_URL}/preview", headers=_ADMIN)).json()
        assert any("no public default generator" in b for b in preview["blockers"])
        assert any("validator_rounds_enabled" in b for b in preview["blockers"])
        await _advance(session_maker, 5)
        await _advance(session_maker, 8)
        async with session_maker() as session:
            row = await get_round(session, 2)
            assert row is not None and row.status == "void"
            assert "no counted generator columns" in (row.void_reason or "")

        # An unqualified default generator does not fill columns yet.
        await _register_default(client)
        preview = (await client.get(f"{_ROUNDS_URL}/preview", headers=_ADMIN)).json()
        assert any("not qualified yet" in b for b in preview["blockers"])
        assert preview["awaiting_qualification"] == 1
        await _qualify_all(session_maker)
        preview = (await client.get(f"{_ROUNDS_URL}/preview", headers=_ADMIN)).json()
        assert len(preview["columns"]) == 5 and len(preview["panel"]) == 3


class TestChallengerColumns:
    async def test_three_challengers_fill_an_eight_column_round(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Five counted columns plus three challengers freeze an 8-column
        round; a ninth column is refused when the settings are written."""
        _install(app, session_maker)
        await _apply_settings(
            client, counted_columns=5, challenger_columns=4, status=422
        )
        await _apply_settings(client, counted_columns=5, challenger_columns=3)
        for index in range(9):
            await _seed_generator(
                session_maker,
                hotkey=f"5ChallengerMiner{index}",
                owner=f"coldkey:challenger-owner-{index}",
                salt=f"challenger-{index}",
            )
        agents = [await _seed_agent(session_maker, rank) for rank in range(3)]
        _patch_panel(monkeypatch, agents)
        preview = (await client.get(f"{_ROUNDS_URL}/preview", headers=_ADMIN)).json()
        columns = preview["columns"]
        assert [column["counted"] for column in columns] == [True] * 5 + [False] * 3
        assert len({column["owner_key"] for column in columns}) == 8


class TestChallengerQueue:
    async def test_a_challenger_still_in_flight_is_not_picked_again(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """A never-scored generator whose round has not finished is already
        being measured there. The next round's challenger column goes to the
        next generator in the queue instead of re-running it (round 26100
        re-ran 6208f7cc because 26099 scored seven minutes after 26100 opened).
        A void round measured nothing, so it puts the generator back first.
        Both generators are one miner's, so the family takes one column a
        round."""
        _install(app, session_maker)
        await _apply_settings(
            client,
            counted_columns=1,
            challenger_columns=1,
            validator_rounds_enabled=True,
            skip_unchanged_rounds=False,
        )
        agents = [await _seed_agent(session_maker, rank) for rank in range(3)]
        _patch_panel(monkeypatch, agents)
        scored = await _seed_generator(
            session_maker, hotkey="5GenScored", owner="coldkey:scored", salt="scored"
        )
        first = await _seed_generator(
            session_maker, hotkey="5GenFirst", owner="coldkey:first", salt="first"
        )
        second = await _seed_generator(
            session_maker, hotkey="5GenSecond", owner="coldkey:first", salt="second"
        )
        now = datetime.now(UTC)
        async with session_maker() as session, session.begin():
            for submission_id, age, score in (
                (scored, 3, 0.4),
                (first, 2, None),
                (second, 1, None),
            ):
                row = await session.get(GeneratorSubmission, submission_id)
                assert row is not None
                row.qualified_at = now - timedelta(hours=age)
                row.round_score = score
                row.round_scored_index = 1 if score is not None else None

        async def challenger() -> list[str]:
            preview = await client.get(f"{_ROUNDS_URL}/preview", headers=_ADMIN)
            assert preview.status_code == 200, preview.text
            return [
                column["submission_id"]
                for column in preview.json()["columns"]
                if not column["counted"]
            ]

        assert await challenger() == [str(first)]
        await _advance(session_maker, 9)  # commits round 3
        await _advance(session_maker, 12)  # opens round 3
        async with session_maker() as session:
            opened = await get_round(session, 3)
            assert opened is not None and opened.status == "generating"
            assert [
                (column["submission_id"], column["counted"])
                for column in opened.columns or []
            ] == [(str(scored), True), (str(first), False)]

        # Round 3 is still measuring the first generator: the next challenger
        # is the second one.
        assert await challenger() == [str(second)]

        voided = await client.post(
            f"{_ROUNDS_URL}/3/void",
            headers=_ADMIN,
            json={
                "expected_status": "generating",
                "reason": "operator test void",
                "actor": "backroom:test",
                "confirmation": void_round_confirmation(3),
            },
        )
        assert voided.status_code == 200, voided.text
        assert await challenger() == [str(first)]

    async def test_a_scored_challenger_still_in_flight_is_not_picked_again(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """With no never-scored generator left, challenger columns re-measure
        the next-best scored generators. One whose challenger round is still
        in flight is skipped there too, so the column goes to the next one."""
        _install(app, session_maker)
        await _apply_settings(
            client,
            counted_columns=1,
            challenger_columns=1,
            validator_rounds_enabled=True,
            skip_unchanged_rounds=False,
        )
        agents = [await _seed_agent(session_maker, rank) for rank in range(3)]
        _patch_panel(monkeypatch, agents)
        ids = {
            name: await _seed_generator(
                session_maker, hotkey=f"5Gen-{name}", owner=f"coldkey:{name}", salt=name
            )
            for name in ("top", "middle", "low")
        }
        async with session_maker() as session, session.begin():
            for name, score in (("top", 0.6), ("middle", 0.4), ("low", 0.2)):
                row = await session.get(GeneratorSubmission, ids[name])
                assert row is not None
                row.round_score = score
                row.round_scored_index = 1

        await _advance(session_maker, 9)  # commits round 3
        await _advance(session_maker, 12)  # opens round 3
        async with session_maker() as session:
            opened = await get_round(session, 3)
            assert opened is not None and opened.status == "generating"
            assert [
                (column["submission_id"], column["counted"])
                for column in opened.columns or []
            ] == [(str(ids["top"]), True), (str(ids["middle"]), False)]

        preview = (await client.get(f"{_ROUNDS_URL}/preview", headers=_ADMIN)).json()
        assert [
            (column["submission_id"], column["counted"])
            for column in preview["columns"]
        ] == [(str(ids["top"]), True), (str(ids["low"]), False)]

    async def test_template_families_share_the_challenger_queue(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Three owners' builds of one template no longer take both challenger
        columns ahead of a distinct generator, and the preview shows the whole
        queue with what a round would do with each entry."""
        _install(app, session_maker)
        await _apply_settings(client, counted_columns=1, challenger_columns=2)
        agents = [await _seed_agent(session_maker, rank) for rank in range(3)]
        _patch_panel(monkeypatch, agents)
        layout = [
            # name, owner, module, hours before now, scored
            ("scored", "s", "example.com/scored", 6, True),
            ("clone-a", "a", "example.com/clone", 5, False),
            ("clone-b", "b", "example.com/clone", 4, False),
            ("clone-c", "c", "example.com/clone", 3, False),
            ("distinct", "x", "example.com/distinct", 2, False),
            # Owner a's second generator: its family through the owner key.
            ("second-a", "a", "example.com/other", 1, False),
        ]
        ids: dict[str, UUID] = {}
        for name, owner, _, _, _ in layout:
            ids[name] = await _seed_generator(
                session_maker,
                hotkey=f"5Gen-{name}",
                owner=f"coldkey:{owner}",
                salt=name,
            )
        now = datetime.now(UTC)
        async with session_maker() as session, session.begin():
            for name, _, module, age, scored in layout:
                row = await session.get(GeneratorSubmission, ids[name])
                assert row is not None
                row.module = module
                row.qualified_at = now - timedelta(hours=age)
                row.round_score = 0.3 if scored else None
                row.round_scored_index = 1 if scored else None

        preview = (await client.get(f"{_ROUNDS_URL}/preview", headers=_ADMIN)).json()
        assert [
            (column["submission_id"], column["counted"])
            for column in preview["columns"]
        ] == [
            (str(ids["scored"]), True),
            (str(ids["clone-a"]), False),
            (str(ids["distinct"]), False),
        ]
        queue = preview["challenger_queue"]
        assert [
            (
                entry["submission_id"],
                entry["queue_position"],
                entry["status"],
                entry["family_position"],
            )
            for entry in queue
        ] == [
            (str(ids["clone-a"]), 1, "challenger", 0),
            (str(ids["distinct"]), 2, "challenger", 0),
            (str(ids["clone-b"]), 3, "waiting", 1),
            (str(ids["clone-c"]), 4, "waiting", 2),
            (str(ids["second-a"]), 5, "owner_has_column", 3),
        ]
        clone_family = {
            entry["family"]
            for entry in queue
            if entry["module"] != "example.com/distinct"
        }
        assert clone_family == {str(ids["clone-a"])}
        assert {
            entry["family_size"] for entry in queue if entry["family"] in clone_family
        } == {4}
        # The scored generator and the public default are never in the queue.
        assert str(ids["scored"]) not in {entry["submission_id"] for entry in queue}

    async def test_every_waiting_family_gets_a_column_next_round(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """A generator qualified before a round opens is measured in it: each
        waiting template family takes one challenger column past
        challenger_columns, up to the round's eight columns. A family's other
        builds wait for spare challenger room, an owner never holds two
        columns, and challenger_columns 0 still seats none."""
        _install(app, session_maker)
        await _apply_settings(client, counted_columns=1, challenger_columns=1)
        agents = [await _seed_agent(session_maker, rank) for rank in range(3)]
        _patch_panel(monkeypatch, agents)
        layout = [
            # name, owner, module, hours before now, scored
            ("scored", "s", "example.com/scored", 7, True),
            ("clone-a", "a", "example.com/clone", 6, False),
            ("clone-b", "b", "example.com/clone", 5, False),
            ("distinct", "x", "example.com/distinct", 4, False),
            ("solo", "y", "example.com/solo", 3, False),
            ("batch-1", "z", "example.com/batch-1", 2, False),
            ("batch-2", "z", "example.com/batch-2", 1, False),
        ]
        ids: dict[str, UUID] = {}
        for name, owner, _, _, _ in layout:
            ids[name] = await _seed_generator(
                session_maker,
                hotkey=f"5Gen-{name}",
                owner=f"coldkey:{owner}",
                salt=name,
            )
        now = datetime.now(UTC)
        async with session_maker() as session, session.begin():
            for name, _, module, age, scored in layout:
                row = await session.get(GeneratorSubmission, ids[name])
                assert row is not None
                row.module = module
                row.qualified_at = now - timedelta(hours=age)
                row.round_score = 0.3 if scored else None
                row.round_scored_index = 1 if scored else None

        async def columns() -> list[tuple[str, bool]]:
            preview = await client.get(f"{_ROUNDS_URL}/preview", headers=_ADMIN)
            assert preview.status_code == 200, preview.text
            return [
                (column["submission_id"], column["counted"])
                for column in preview.json()["columns"]
            ]

        assert await columns() == [
            (str(ids["scored"]), True),
            (str(ids["clone-a"]), False),
            (str(ids["distinct"]), False),
            (str(ids["solo"]), False),
            (str(ids["batch-1"]), False),
        ]

        # A spare challenger column goes on down the queue: the clone family's
        # second build, under another owner, is seated; batch-2 is owner z's.
        await _apply_settings(client, counted_columns=1, challenger_columns=5)
        assert await columns() == [
            (str(ids["scored"]), True),
            (str(ids["clone-a"]), False),
            (str(ids["distinct"]), False),
            (str(ids["solo"]), False),
            (str(ids["batch-1"]), False),
            (str(ids["clone-b"]), False),
        ]

        # Five counted columns leave room for three challengers: the fourth
        # waiting family is measured next round.
        await _apply_settings(client, counted_columns=5, challenger_columns=1)
        for index in range(4):
            extra = await _seed_generator(
                session_maker,
                hotkey=f"5Gen-top-{index}",
                owner=f"coldkey:top-{index}",
                salt=f"top-{index}",
            )
            async with session_maker() as session, session.begin():
                row = await session.get(GeneratorSubmission, extra)
                assert row is not None
                row.module = f"example.com/top-{index}"
                row.qualified_at = now - timedelta(hours=8)
                row.round_score = 0.5
                row.round_scored_index = 1
        assert [counted for _, counted in await columns()] == [True] * 5 + [False] * 3

        await _apply_settings(client, counted_columns=1, challenger_columns=0)
        assert [counted for _, counted in await columns()] == [True]

    async def test_exploration_slot_prevents_non_top5_starvation(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Scored generators outside the counted top-N rotate back in via the
        reserved exploration slot (stalest owner first), even while fresh
        challengers are waiting, and an owner with multiple hotkeys cannot jump
        ahead using an older hotkey."""
        _install(app, session_maker)
        await _apply_settings(client, counted_columns=5, challenger_columns=3)
        agents = [await _seed_agent(session_maker, rank) for rank in range(3)]
        _patch_panel(monkeypatch, agents)
        now = datetime.now(UTC)

        # 5 top counted owners (scored recently in round 26176), 2 non-top-5
        # scored owners (one stale from 26138 like d9ca2ce6, one from 26152
        # like ae6f499b), one multi-hotkey owner with an old hotkey at 26130
        # and a recent hotkey at 26175, plus 3 waiting fresh challengers.
        specs = [
            # name, owner, score, scored_index
            ("top-1", "top1", 0.50, 26176),
            ("top-2", "top2", 0.45, 26176),
            ("top-3", "top3", 0.40, 26176),
            ("top-4", "top4", 0.35, 26176),
            ("top-5", "top5", 0.30, 26176),
            ("stale-old", "stale1", 0.09, 26138),
            ("stale-mid", "stale2", 0.001, 26152),
            ("multi-old", "multi", 0.05, 26130),
            ("multi-new", "multi", 0.25, 26175),
            ("fresh-1", "fresh1", None, None),
            ("fresh-2", "fresh2", None, None),
            ("fresh-3", "fresh3", None, None),
        ]
        ids: dict[str, UUID] = {}
        for index, (name, owner, _, _) in enumerate(specs):
            ids[name] = await _seed_generator(
                session_maker,
                hotkey=f"5Gen-{name}",
                owner=f"coldkey:{owner}",
                salt=f"{name}-{index}",
            )
        async with session_maker() as session, session.begin():
            for index, (name, _, score, scored_index) in enumerate(specs):
                row = await session.get(GeneratorSubmission, ids[name])
                assert row is not None
                row.module = f"example.com/{name}"
                row.qualified_at = now - timedelta(hours=len(specs) - index)
                row.round_score = score
                row.round_scored_index = scored_index

        preview = (await client.get(f"{_ROUNDS_URL}/preview", headers=_ADMIN)).json()
        columns = preview["columns"]
        assert len(columns) == 8
        counted_ids = [c["submission_id"] for c in columns if c["counted"]]
        challenger_ids = [c["submission_id"] for c in columns if not c["counted"]]
        assert counted_ids == [str(ids[f"top-{i}"]) for i in range(1, 6)]
        # Exploration slot picks stale-old (26138), NOT multi-old (owner's
        # latest scored round is 26175); remaining 2 slots go to waiting fresh
        # challengers.
        assert challenger_ids == [
            str(ids["stale-old"]),
            str(ids["fresh-1"]),
            str(ids["fresh-2"]),
        ]

        # Once stale-old is re-scored in round 26177, the exploration slot
        # advances to stale-mid (26152).
        async with session_maker() as session, session.begin():
            row = await session.get(GeneratorSubmission, ids["stale-old"])
            assert row is not None
            row.round_scored_index = 26177
        preview2 = (await client.get(f"{_ROUNDS_URL}/preview", headers=_ADMIN)).json()
        challenger_ids_2 = [
            c["submission_id"] for c in preview2["columns"] if not c["counted"]
        ]
        assert challenger_ids_2 == [
            str(ids["stale-mid"]),
            str(ids["fresh-1"]),
            str(ids["fresh-2"]),
        ]

        # Once fresh challengers drain, all spare challenger slots rotate
        # stalest-owner-first (stale-mid 26152, then multi-new 26175 — picking
        # multi's best active submission rather than multi-old — then stale-old
        # 26177).
        async with session_maker() as session, session.begin():
            for name in ("fresh-1", "fresh-2", "fresh-3"):
                row = await session.get(GeneratorSubmission, ids[name])
                assert row is not None
                row.status = "superseded"
        preview3 = (await client.get(f"{_ROUNDS_URL}/preview", headers=_ADMIN)).json()
        challenger_ids_3 = [
            c["submission_id"] for c in preview3["columns"] if not c["counted"]
        ]
        assert challenger_ids_3 == [
            str(ids["stale-mid"]),
            str(ids["multi-new"]),
            str(ids["stale-old"]),
        ]

    async def test_default_challenger_columns_still_reserves_exploration_slot(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Under the shipped default (counted_columns=5, challenger_columns=1),
        three slots remain below MAX_COLUMNS=8: one exploration slot is still
        reserved for the stalest non-top-5 owner so datasets dropped during a
        broken-oracle window are never permanently starved behind fresh uploads.
        Setting challenger_columns=0 still seats zero challengers."""
        _install(app, session_maker)
        await _apply_settings(client, counted_columns=5, challenger_columns=1)
        agents = [await _seed_agent(session_maker, rank) for rank in range(3)]
        _patch_panel(monkeypatch, agents)
        now = datetime.now(UTC)

        specs = [
            ("top-1", "s-top1", 0.55, 200),
            ("top-2", "s-top2", 0.50, 200),
            ("top-3", "s-top3", 0.45, 200),
            ("top-4", "s-top4", 0.40, 200),
            ("top-5", "s-top5", 0.35, 200),
            ("dropped-broken", "s-drop1", 0.04, 150),
            ("dropped-newer", "s-drop2", 0.08, 175),
            ("fresh-1", "s-fresh1", None, None),
            ("fresh-2", "s-fresh2", None, None),
            ("fresh-3", "s-fresh3", None, None),
        ]
        ids: dict[str, UUID] = {}
        for index, (name, owner, _, _) in enumerate(specs):
            ids[name] = await _seed_generator(
                session_maker,
                hotkey=f"5Synth-{name}",
                owner=f"owner:{owner}",
                salt=f"synth-default-{name}-{index}",
            )
        async with session_maker() as session, session.begin():
            for index, (name, _, score, scored_index) in enumerate(specs):
                row = await session.get(GeneratorSubmission, ids[name])
                assert row is not None
                row.module = f"example.com/synth-{name}"
                row.qualified_at = now - timedelta(hours=len(specs) - index)
                row.round_score = score
                row.round_scored_index = scored_index

        preview = (await client.get(f"{_ROUNDS_URL}/preview", headers=_ADMIN)).json()
        columns = preview["columns"]
        assert len(columns) == 8
        counted_ids = [c["submission_id"] for c in columns if c["counted"]]
        challenger_ids = [c["submission_id"] for c in columns if not c["counted"]]
        assert counted_ids == [str(ids[f"top-{i}"]) for i in range(1, 6)]
        assert challenger_ids == [
            str(ids["dropped-broken"]),
            str(ids["fresh-1"]),
            str(ids["fresh-2"]),
        ]

        await _apply_settings(client, counted_columns=5, challenger_columns=0)
        off_preview = (
            await client.get(f"{_ROUNDS_URL}/preview", headers=_ADMIN)
        ).json()
        assert [c["submission_id"] for c in off_preview["columns"]] == counted_ids

    async def test_unchanged_round_not_skipped_when_source_frontier_broken(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """A scored round whose frontier lane settled with zero credit and zero
        oracle attestations (broken-oracle window) must not be carried forward
        as skipped_unchanged while frontier scoring is enabled."""
        _install(app, session_maker)
        oracle = await _seed_agent(session_maker, 9)
        await _apply_settings(
            client,
            validator_rounds_enabled=True,
            skip_unchanged_rounds=True,
            frontier_weight=1.0,
            frontier_oracle_agent_id=str(oracle),
        )
        agents = [await _seed_agent(session_maker, rank) for rank in range(3)]
        _patch_panel(monkeypatch, agents)
        _patch_lane(monkeypatch)
        await _register_default(client)
        await _seed_generator(
            session_maker, hotkey="5SynthUnchanged", owner="owner:su", salt="su-1"
        )
        await _qualify_all(session_maker)

        await _advance(session_maker, 3)
        await _advance(session_maker, 4)
        await _run_and_score_round(client)

        # Simulate a broken-oracle zero-credit settled frontier lane on round 1.
        async with session_maker() as session, session.begin():
            rnd = await get_round(session, 1, for_update=True)
            assert rnd is not None
            rnd.frontier = {
                "version": 1,
                "state": "settled",
                "oracle_agent_id": str(oracle),
                "frontier_weight": 1.0,
                "audit_cases": 3,
                "audit_grace_hours": 24,
                "oracle_timeout_hours": 12,
                "solve_threshold": 0.5,
                "candidates": ["c0/case-0"],
                "created_at": datetime.now(UTC).isoformat(),
                "oracle_attempts": 1,
                "oracle": None,
                "attested": {},
                "audits": {},
                "applied": {},
                "settle_reason": "no audit required",
                "settled_at": datetime.now(UTC).isoformat(),
            }

        # Round 2 must run (generating), NOT skip as unchanged.
        await _advance(session_maker, 8)
        async with session_maker() as session:
            row = await get_round(session, 2)
            assert row is not None and row.status == "generating"

    async def test_a_partial_probe_copy_waits_behind_new_cases(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Within one family position the queue takes the generator whose
        current-epoch probe cases are new over one that half copies a scored
        generator's, though the copy qualified first. Both families are
        seated; the novel one takes the first challenger column."""
        _install(app, session_maker)
        await _apply_settings(client, counted_columns=1, challenger_columns=1)
        agents = [await _seed_agent(session_maker, rank) for rank in range(3)]
        _patch_panel(monkeypatch, agents)
        names = ("scored", "partial", "novel")
        ids = {
            name: await _seed_generator(
                session_maker, hotkey=f"5Gen-{name}", owner=f"coldkey:{name}", salt=name
            )
            for name in names
        }
        probes = {
            "scored": ["m1", "m2", "m3", "m4"],
            "partial": ["m1", "m2", "p3", "p4"],
            "novel": ["n1", "n2", "n3", "n4"],
        }
        now = datetime.now(UTC)
        async with session_maker() as session, session.begin():
            epoch = await current_probe_epoch(session)
            assert epoch is not None
            for age, name in enumerate(reversed(names)):
                row = await session.get(GeneratorSubmission, ids[name])
                assert row is not None
                row.module = f"example.com/{name}"
                row.qualified_at = now - timedelta(hours=age + 1)
                if name == "scored":
                    row.round_score = 0.4
                    row.round_scored_index = 1
                run = GeneratorRun(
                    run_id=uuid4(),
                    submission_id=ids[name],
                    attempt=1,
                    seeds=["ab" * 32],
                    probe_epoch=epoch.epoch,
                    cases_per_seed=8,
                    panel=[],
                    settings_revision=1,
                    status="qualified",
                    outcome="qualified",
                    leased_at=now,
                    finished_at=now,
                )
                session.add(run)
                await session.flush()
                session.add(
                    GeneratorProbeResult(
                        submission_id=ids[name],
                        epoch=epoch.epoch,
                        run_id=run.run_id,
                        fingerprints=[
                            hashlib.sha256(tag.encode()).hexdigest()
                            for tag in probes[name]
                        ],
                        recorded_at=now,
                    )
                )

        preview = (await client.get(f"{_ROUNDS_URL}/preview", headers=_ADMIN)).json()
        assert [
            column["submission_id"]
            for column in preview["columns"]
            if not column["counted"]
        ] == [str(ids["novel"]), str(ids["partial"])]
        assert [
            (entry["submission_id"], entry["status"], entry["novelty"])
            for entry in preview["challenger_queue"]
        ] == [
            (str(ids["novel"]), "challenger", 1.0),
            (str(ids["partial"]), "challenger", 0.5),
        ]


class TestPanelFreshness:
    async def test_ineligible_ranked_agents_are_skipped_and_refilled_at_freeze(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _install(app, session_maker)
        await _apply_settings(client)
        agents = [await _seed_agent(session_maker, rank) for rank in range(5)]
        _patch_panel(monkeypatch, agents)
        await _register_default(client)
        await _qualify_all(session_maker)
        # Banned after ranking but before the panel freezes: the champion's
        # agent, and a miner whose hotkey is banned.
        await _ban_agent(session_maker, agents[0])
        await _ban_hotkey(session_maker, "5PanelMiner2")

        preview = (await client.get(f"{_ROUNDS_URL}/preview", headers=_ADMIN)).json()
        assert [p["agent_id"] for p in preview["panel"]] == [
            str(agents[i]) for i in (1, 3, 4)
        ]
        assert not any("panel has" in b for b in preview["blockers"])
        assert {s["agent_id"] for s in preview["skipped_panel_agents"]} == {
            str(agents[0]),
            str(agents[2]),
        }

        await _advance(session_maker, 3)
        await _advance(session_maker, 4)
        async with session_maker() as session:
            row = await get_round(session, 1)
            assert row is not None and row.status == "generating"
            panel = row.panel or []
            # Refilled from the next eligible owners, still one per owner.
            assert [slot["agent_id"] for slot in panel] == [
                str(agents[i]) for i in (1, 3, 4)
            ]
            assert len({slot["owner_key"] for slot in panel}) == 3
            # The ledger champion cannot run, so nobody seated is champion.
            assert not any(slot["champion"] for slot in panel)

        detail = (await client.get(f"{_ROUNDS_URL}/1", headers=_ADMIN)).json()
        skipped = {s["agent_id"]: s["reason"] for s in detail["skipped_panel_agents"]}
        assert skipped == {
            str(agents[0]): "agent status is banned",
            str(agents[2]): "miner hotkey is banned",
        }

    async def test_an_undersized_frozen_panel_voids_and_keeps_its_skips(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _install(app, session_maker)
        await _apply_settings(client)
        agents = [await _seed_agent(session_maker, rank) for rank in range(3)]
        _patch_panel(monkeypatch, agents)
        await _register_default(client)
        await _qualify_all(session_maker)
        await _ban_agent(session_maker, agents[1])

        await _advance(session_maker, 3)
        await _advance(session_maker, 4)
        detail = (await client.get(f"{_ROUNDS_URL}/1", headers=_ADMIN)).json()
        assert detail["summary"]["status"] == "void"
        assert detail["summary"]["void_reason"].startswith(
            "panel has 2 agent(s), min_panel 3"
        )
        assert detail["skipped_panel_agents"] == [
            {
                "agent_id": str(agents[1]),
                "owner_key": "coldkey:1",
                "miner_hotkey": "5PanelMiner1",
                "reason": "agent status is banned",
            }
        ]

    async def test_agents_banned_mid_round_are_dropped_without_voiding(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _install(app, session_maker)
        await _apply_settings(client, panel_size=5, validator_rounds_enabled=True)
        agents = [await _seed_agent(session_maker, rank) for rank in range(6)]
        _patch_panel(monkeypatch, agents)
        _patch_lane(monkeypatch)
        await _register_default(client)
        await _qualify_all(session_maker)
        await _advance(session_maker, 3)
        await _advance(session_maker, 4)
        case_ids = await _generate_round(client)

        # The first agent reports, then is banned: its result must not count.
        first = await _lease_job(client)
        assert first is not None and first["agent_id"] == str(agents[0])
        await _report(client, first, case_ids)
        await _ban_agent(session_maker, agents[0])
        # The lane drops it on its next poll and leases the second agent,
        # whose miner's hotkey is then banned mid-run.
        second = await _lease_job(client)
        assert second is not None and second["agent_id"] == str(agents[1])
        await _ban_hotkey(session_maker, "5PanelMiner1")

        actions = await _advance(session_maker, 5)
        assert any(f"dropped panel agent {agents[1]}" in a for a in actions)
        async with session_maker() as session:
            row = await get_round(session, 1)
            # Three seated agents remain (>= min_panel 3): still running.
            assert row is not None and row.status == "running"
            ticket = await session.get(
                ValidatorTicket, (agents[1], 13, _VALIDATOR.ss58_address)
            )
            assert ticket is not None and ticket.status == TicketStatus.EXPIRED
        # Ticking again changes nothing.
        assert await _advance(session_maker, 5) == []

        # Only the seated agents are leased (the sixth ranked agent never
        # takes a dropped seat), and their reports close the round.
        seen = []
        while (job := await _lease_job(client)) is not None:
            seen.append(job["agent_id"])
            await _report(client, job, case_ids)
        assert seen == [str(agents[i]) for i in (2, 3, 4)]

        detail = (await client.get(f"{_ROUNDS_URL}/1", headers=_ADMIN)).json()
        assert detail["summary"]["status"] == "scoring"
        assert detail["summary"]["panel_size"] == 5
        assert detail["summary"]["panel_dropped"] == 2
        assert detail["summary"]["results"] == 4
        assert detail["summary"]["answered_results"] == 3
        dropped = {
            p["agent_id"]: p["dropped_reason"]
            for p in detail["panel"]
            if p["dropped_reason"]
        }
        assert dropped == {
            str(agents[0]): "agent status is banned",
            str(agents[1]): "miner hotkey is banned",
        }
        excluded = {r["agent_id"]: r["excluded_reason"] for r in detail["results"]}
        assert excluded[str(agents[0])].startswith("agent dropped from the panel")
        assert excluded[str(agents[2])] is None

        # The dropped agent's result never reaches the scored matrix.
        work = (
            await client.get("/api/v1/generator-scorer/round-work", headers=_SCORER)
        ).json()["work"]
        assert work["kind"] == "score"
        assert [a["agent_id"] for a in work["matrix"]["agents"]] == [
            str(agents[i]) for i in (2, 3, 4)
        ]
        listing = (await client.get(_ROUNDS_URL, headers=_ADMIN)).json()
        summary = next(r for r in listing["rounds"] if r["round_index"] == 1)
        assert summary["panel_dropped"] == 2

    async def test_too_few_eligible_agents_left_voids_the_round(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _install(app, session_maker)
        await _apply_settings(client, validator_rounds_enabled=True)
        agents = [await _seed_agent(session_maker, rank) for rank in range(3)]
        _patch_panel(monkeypatch, agents)
        _patch_lane(monkeypatch)
        await _register_default(client)
        await _qualify_all(session_maker)
        await _advance(session_maker, 3)
        await _advance(session_maker, 4)
        await _generate_round(client)
        job = await _lease_job(client)
        assert job is not None and job["agent_id"] == str(agents[0])
        await _ban_hotkey(session_maker, "5PanelMiner0")

        actions = await _advance(session_maker, 5)
        assert "round 1: void after panel drops" in actions
        async with session_maker() as session:
            row = await get_round(session, 1)
            assert row is not None and row.status == "void"
            assert (row.void_reason or "").startswith("insufficient_panel: 0 ")
            assert "1 panel agent(s) dropped" in (row.void_reason or "")
            ticket = await session.get(
                ValidatorTicket, (agents[0], 13, _VALIDATOR.ss58_address)
            )
            assert ticket is not None and ticket.status == TicketStatus.EXPIRED
            attempts = (
                await session.scalars(
                    select(GeneratorRoundAttempt).where(
                        GeneratorRoundAttempt.round_index == 1
                    )
                )
            ).all()
            assert {a.status for a in attempts} == {"failed"}
        assert await _lease_job(client) is None


class TestFaultOnlyRounds:
    async def test_all_faulted_round_is_void_and_never_touches_the_ledger(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _install(app, session_maker)
        # Round 2 reruns round 1's matrix on purpose (an infra-faulted rerun).
        await _apply_settings(
            client, validator_rounds_enabled=True, skip_unchanged_rounds=False
        )
        agents = [await _seed_agent(session_maker, rank) for rank in range(3)]
        _patch_panel(monkeypatch, agents)
        _patch_lane(monkeypatch)
        await _register_default(client)
        miner = await _seed_generator(
            session_maker, hotkey="5GenMinerA", owner="coldkey:ga", salt="a"
        )
        await _qualify_all(session_maker)

        # Round 1 scores normally and sets the generator's ledger score.
        await _advance(session_maker, 3)
        await _advance(session_maker, 4)
        case_ids = await _generate_round(client)
        while (job := await _lease_job(client)) is not None:
            await _report(client, job, case_ids)
        work = (
            await client.get("/api/v1/generator-scorer/round-work", headers=_SCORER)
        ).json()["work"]
        resp = await client.post(
            "/api/v1/generator-scorer/round-score",
            headers=_SCORER,
            json=_matrix_score(work),
        )
        assert resp.status_code == 200, resp.text
        before = (await client.get("/api/v1/generator/board")).json()["entries"]
        assert [(e["miner_hotkey"], e["round_index"]) for e in before] == [
            ("5GenMinerA", 1)
        ]
        async with session_maker() as session:
            sub = await session.get(GeneratorSubmission, miner)
            assert sub is not None
            score_before = sub.round_score
            assert score_before is not None and sub.round_scored_index == 1

        # Round 2: every panel run faults every case (infrastructure).
        await _advance(session_maker, 8)
        case_ids = await _generate_round(client)
        while (job := await _lease_job(client)) is not None:
            await _report(client, job, case_ids, fault=True)

        detail = (await client.get(f"{_ROUNDS_URL}/2", headers=_ADMIN)).json()
        assert detail["summary"]["status"] == "void"
        assert detail["summary"]["void_reason"].startswith(
            "insufficient_answered_results: 0 of 3"
        )
        assert detail["summary"]["results"] == 3
        assert detail["summary"]["answered_results"] == 0
        assert {r["excluded_reason"] for r in detail["results"]} == {
            "faulted every case; counts as not reported"
        }
        # Never leased for scoring, never credited.
        assert (
            await client.get("/api/v1/generator-scorer/round-work", headers=_SCORER)
        ).json()["work"] is None
        after = (await client.get("/api/v1/generator/board")).json()["entries"]
        assert after == before
        async with session_maker() as session:
            sub = await session.get(GeneratorSubmission, miner)
            assert sub is not None
            assert sub.round_score == score_before and sub.round_scored_index == 1
            assert not (
                await session.scalars(
                    select(GeneratorRoundCaseVerdict).where(
                        GeneratorRoundCaseVerdict.round_index == 2
                    )
                )
            ).all()


async def _run_and_score_round(client: httpx.AsyncClient) -> None:
    """Generate the open round, run every panel agent, score the matrix."""
    case_ids = await _generate_round(client)
    while (job := await _lease_job(client)) is not None:
        await _report(client, job, case_ids)
    work = (
        await client.get("/api/v1/generator-scorer/round-work", headers=_SCORER)
    ).json()["work"]
    assert work["kind"] == "score"
    resp = await client.post(
        "/api/v1/generator-scorer/round-score",
        headers=_SCORER,
        json=_matrix_score(work),
    )
    assert resp.status_code == 200, resp.text


class TestSkipUnchangedRounds:
    async def test_an_unchanged_round_is_skipped_and_keeps_paying(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _install(app, session_maker)
        app.state.generator_round_loop = None
        await _apply_settings(client, validator_rounds_enabled=True)
        agents = [await _seed_agent(session_maker, rank) for rank in range(4)]
        _patch_panel(monkeypatch, agents[:3])
        _patch_lane(monkeypatch)
        await _register_default(client)
        await _seed_generator(
            session_maker, hotkey="5GenMinerA", owner="coldkey:ga", salt="a"
        )
        await _qualify_all(session_maker)

        # Round 1 is the first measurement: it runs and scores.
        await _advance(session_maker, 3)
        await _advance(session_maker, 4)
        await _run_and_score_round(client)
        scored = (await client.get("/api/v1/generator/board")).json()["entries"]
        assert [(e["miner_hotkey"], e["round_index"]) for e in scored] == [
            ("5GenMinerA", 1)
        ]

        # Round 2 would rerun the same generators on the same panel: skipped
        # at opening, with nothing to generate and nothing to lease.
        actions = await _advance(session_maker, 8)
        assert (
            "round 2: skipped (skipped_unchanged: same columns and panel as "
            "round 1)" in actions
        )
        async with session_maker() as session:
            row = await get_round(session, 2)
            assert row is not None and row.status == "skipped"
            assert row.seed is not None and row.dataset_sha256 is None
            assert row.void_reason is None and row.closed_at is not None
            source = await get_round(session, 1)
            assert source is not None and len(row.panel or []) == 3
            assert row.columns == source.columns
            assert (row.generation or {})["skipped_unchanged"][
                "carried_from_round"
            ] == 1
            assert not (
                await session.scalars(
                    select(GeneratorRoundAttempt).where(
                        GeneratorRoundAttempt.round_index == 2
                    )
                )
            ).all()
        assert (
            await client.get("/api/v1/generator-scorer/round-work", headers=_SCORER)
        ).json()["work"] is None
        assert await _lease_job(client) is None

        detail = (await client.get(f"{_ROUNDS_URL}/2", headers=_ADMIN)).json()
        assert detail["summary"]["status"] == "skipped"
        assert detail["summary"]["skip_reason"] == "skipped_unchanged"
        assert detail["summary"]["carried_from_round"] == 1
        loop = (await client.get(f"{_ROUNDS_URL}/loop", headers=_ADMIN)).json()
        assert loop["skip_unchanged_rounds"] is True
        assert loop["skipped_rounds"] == 1
        assert loop["last_skipped_round"]["round_index"] == 2
        assert loop["last_skipped_round"]["reason"] == "skipped_unchanged"
        assert loop["last_skipped_round"]["carried_from_round"] == 1

        # The ledger keeps paying round 1, byte for byte.
        carried = (await client.get("/api/v1/generator/board")).json()["entries"]
        assert [(e["miner_hotkey"], e["round_index"], e["score"]) for e in carried] == [
            (e["miner_hotkey"], e["round_index"], e["score"]) for e in scored
        ]
        # Round 1 scored before the window still pays: the skip re-dated it.
        async with session_maker() as session:
            source = await get_round(session, 1)
            assert source is not None and source.scored_at is not None
            source.scored_at -= timedelta(days=8)
            await session.commit()
        stale_source = (await client.get("/api/v1/generator/board")).json()
        assert [e["round_index"] for e in stale_source["entries"]] == [1]
        # ...and a skip older than the window does not.
        async with session_maker() as session:
            skipped = await get_round(session, 2)
            assert skipped is not None and skipped.closed_at is not None
            skipped.closed_at -= timedelta(days=8)
            await session.commit()
        assert (await client.get("/api/v1/generator/board")).json()["entries"] == []
        async with session_maker() as session:
            source = await get_round(session, 1)
            skipped = await get_round(session, 2)
            assert source is not None and skipped is not None
            assert source.scored_at is not None and skipped.closed_at is not None
            source.scored_at += timedelta(days=8)
            skipped.closed_at += timedelta(days=8)
            await session.commit()

        # Round 3 is still unchanged: skipped again, carrying round 1.
        assert any("round 3: skipped" in a for a in await _advance(session_maker, 12))

        # A panel change (a new upload seated) re-measures: round 4 runs.
        _patch_panel(monkeypatch, [agents[3], *agents[1:3]])
        await _advance(session_maker, 16)
        async with session_maker() as session:
            row = await get_round(session, 4)
            assert row is not None and row.status == "generating"
        await _run_and_score_round(client)

        # A new generator column re-measures too.
        await _advance(session_maker, 20)
        async with session_maker() as session:
            row = await get_round(session, 5)
            assert row is not None and row.status == "skipped"
        await _seed_generator(
            session_maker, hotkey="5GenMinerB", owner="coldkey:gb", salt="b"
        )
        await _advance(session_maker, 24)
        async with session_maker() as session:
            row = await get_round(session, 6)
            assert row is not None and row.status == "generating"

        # Skipped rounds reveal on the round schedule like any other.
        await _advance(session_maker, 32)
        public = (await client.get("/api/v1/generator/rounds/2")).json()
        assert public["summary"]["status"] == "skipped"
        assert public["summary"]["secret_hex"] is not None

    async def test_skip_off_reruns_an_unchanged_round(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _install(app, session_maker)
        await _apply_settings(
            client, validator_rounds_enabled=True, skip_unchanged_rounds=False
        )
        agents = [await _seed_agent(session_maker, rank) for rank in range(3)]
        _patch_panel(monkeypatch, agents)
        _patch_lane(monkeypatch)
        await _register_default(client)
        await _qualify_all(session_maker)
        await _advance(session_maker, 3)
        await _advance(session_maker, 4)
        await _run_and_score_round(client)
        await _advance(session_maker, 8)
        async with session_maker() as session:
            row = await get_round(session, 2)
            assert row is not None and row.status == "generating"
        loop = (await client.get(f"{_ROUNDS_URL}/loop", headers=_ADMIN)).json()
        assert loop["skip_unchanged_rounds"] is False
        assert loop["last_skipped_round"] is None

    async def test_an_incomplete_measurement_is_never_carried(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """A scored round that dropped a panel agent measured less than the
        next round would: the next round runs."""
        _install(app, session_maker)
        await _apply_settings(client, validator_rounds_enabled=True, panel_size=4)
        agents = [await _seed_agent(session_maker, rank) for rank in range(4)]
        _patch_panel(monkeypatch, agents)
        _patch_lane(monkeypatch)
        await _register_default(client)
        await _qualify_all(session_maker)
        await _advance(session_maker, 3)
        await _advance(session_maker, 4)
        async with session_maker() as session, session.begin():
            row = await get_round(session, 1, for_update=True)
            assert row is not None and row.panel is not None
            row.panel = [
                {**slot, "dropped_reason": "test drop"} if i == 3 else slot
                for i, slot in enumerate(row.panel)
            ]
        await _run_and_score_round(client)
        await _advance(session_maker, 8)
        async with session_maker() as session:
            row = await get_round(session, 2)
            assert row is not None and row.status == "generating"


class TestOperatorControls:
    async def test_void_republish_tick_and_loop(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        chain = _install(app, session_maker)
        await _apply_settings(client, onchain_commitment=True)
        agents = [await _seed_agent(session_maker, rank) for rank in range(3)]
        _patch_panel(monkeypatch, agents)
        await _register_default(client)
        await _qualify_all(session_maker)

        assert (await client.get(f"{_ROUNDS_URL}/loop", headers=_ADMIN)).json()[
            "available"
        ] is False
        chain.read_epoch_schedule = AsyncMock(
            return_value=SimpleNamespace(
                subnet_epoch_index=21,
                last_epoch_block=8560,
                tempo=360,
                block=8565,
                next_epoch_block=8920,
            )
        )
        chain.get_finalized_block_hash = AsyncMock(return_value=_BLOCK)
        tick = (await client.post(f"{_ROUNDS_URL}/tick", headers=_ADMIN)).json()
        assert tick["error"] is None
        assert "round 6: committed" in tick["actions"]
        assert tick["schedule"]["current_round"] == 5
        assert tick["schedule"]["next_round_epoch"] == 24
        assert tick["schedule"]["next_epoch_block"] == 8920
        # Platform never publishes the commitment itself: it waits for elected
        # validators, and the loop has no publication step any more.
        async with session_maker() as session:
            row = await get_round(session, 6)
            assert row is not None and row.commitment_publication == "pending"
        assert not hasattr(GeneratorRoundLoop, "publish_commitments")

        # A failed publication is reopened for validators, not published here.
        async with session_maker() as session, session.begin():
            rnd = await get_round(session, 6, for_update=True)
            assert rnd is not None
            rnd.commitment_publication = "failed"
            rnd.commitment_error = "no validator confirmed"
        retry = await client.post(
            f"{_ROUNDS_URL}/6/republish-commitment",
            headers=_ADMIN,
            json={
                "expected_status": "committed",
                "reason": "validators are back",
                "actor": "backroom:test",
                "confirmation": "REPUBLISH GENERATOR ROUND COMMITMENT",
            },
        )
        assert retry.status_code == 200, retry.text
        assert retry.json()["summary"]["commitment_publication"] == "pending"
        assert retry.json()["commitment_error"] is None
        assert retry.json()["commitment_publishers_target"] == 3

        # Void is confirmation- and status-guarded.
        body = {
            "expected_status": "committed",
            "reason": "operator test void",
            "actor": "backroom:test",
            "confirmation": "VOID",
        }
        assert (
            await client.post(f"{_ROUNDS_URL}/6/void", headers=_ADMIN, json=body)
        ).status_code == 409
        body["confirmation"] = void_round_confirmation(6)
        voided = await client.post(f"{_ROUNDS_URL}/6/void", headers=_ADMIN, json=body)
        assert voided.status_code == 200, voided.text
        assert voided.json()["summary"]["status"] == "void"
        assert (
            await client.post(f"{_ROUNDS_URL}/6/void", headers=_ADMIN, json=body)
        ).status_code == 409

        listing = (await client.get(_ROUNDS_URL, headers=_ADMIN)).json()
        assert listing["counts_by_status"]["void"] >= 1
        assert (await client.get(_ROUNDS_URL)).status_code == 401

    async def test_round_tickets_never_charge_attempts_or_touch_live_work(
        self, session_maker: async_sessionmaker[AsyncSession], monkeypatch
    ) -> None:
        async def _allowed(*_a: Any, **_k: Any) -> bool:
            return True

        import ditto.api_server.v13_scorer_cohort as cohort_mod

        monkeypatch.setattr(cohort_mod, "pinned_validator_allowed", _allowed)
        scored = await _seed_agent(session_maker, 0)
        now = datetime.now(UTC)
        async with session_maker() as session, session.begin():
            session.add(
                ValidatorTicket(
                    agent_id=scored,
                    validator_hotkey=_VALIDATOR.ss58_address,
                    slot_id="slot-1",
                    status=TicketStatus.SCORED,
                    purpose=TicketPurpose.CANONICAL_QUORUM,
                    purpose_revision=1,
                    issued_at=now - timedelta(days=1),
                    deadline=now - timedelta(hours=20),
                    bench_version=13,
                    attempt_count=1,
                    manual_retry_grants=2,
                    legacy_completion_allowed=False,
                )
            )
        async with session_maker() as session, session.begin():
            ticket = await tickets_mod.issue_generator_round_ticket(
                session,
                agent_id=scored,
                validator_hotkey=_VALIDATOR.ss58_address,
                now=now,
                ttl=timedelta(minutes=90),
                seed=5,
                dataset_sha256="ef" * 32,
                slot_id="slot-0",
                bench_version=13,
            )
            assert ticket is not None
            assert ticket.purpose == TicketPurpose.GENERATOR_ROUND
            assert (ticket.attempt_count, ticket.manual_retry_grants) == (1, 2)
        async with session_maker() as session, session.begin():
            # The agent's lease is live: no second round lease on any slot.
            again = await tickets_mod.issue_generator_round_ticket(
                session,
                agent_id=scored,
                validator_hotkey=_VALIDATOR.ss58_address,
                now=now,
                ttl=timedelta(minutes=90),
                seed=5,
                dataset_sha256="ef" * 32,
                slot_id="slot-2",
                bench_version=13,
            )
            assert again is None
        evaluating = await _seed_agent(session_maker, 1)
        async with session_maker() as session, session.begin():
            agent = await session.get(Agent, evaluating)
            assert agent is not None
            agent.status = AgentStatus.EVALUATING
        async with session_maker() as session, session.begin():
            # Only finalized agents: an evaluating agent's canonical quorum
            # owns its tickets.
            assert (
                await tickets_mod.issue_generator_round_ticket(
                    session,
                    agent_id=evaluating,
                    validator_hotkey=_VALIDATOR.ss58_address,
                    now=now,
                    ttl=timedelta(minutes=90),
                    seed=5,
                    dataset_sha256="ef" * 32,
                    slot_id="slot-3",
                    bench_version=13,
                )
                is None
            )


class TestRoundLeaseNeverSitsBesideAnotherVersion:
    """2026-10-27: a v13 round lease was issued beside a live v14 canary lease
    for the same agent and validator; the validator's artifact fetch returned
    the round's version and the v14 run failed as a version mismatch."""

    async def test_no_round_lease_while_a_v14_lease_is_live(
        self, session_maker: async_sessionmaker[AsyncSession], monkeypatch
    ) -> None:
        async def _allowed(*_a: Any, **_k: Any) -> bool:
            return True

        import ditto.api_server.v13_scorer_cohort as cohort_mod

        monkeypatch.setattr(cohort_mod, "pinned_validator_allowed", _allowed)
        agent_id = await _seed_agent(session_maker, 0)
        now = datetime.now(UTC)
        async with session_maker() as session, session.begin():
            session.add(
                ValidatorTicket(
                    agent_id=agent_id,
                    validator_hotkey=_VALIDATOR.ss58_address,
                    slot_id="slot-1",
                    status=TicketStatus.ISSUED,
                    purpose=TicketPurpose.BENCHMARK_CANARY,
                    purpose_revision=1,
                    issued_at=now - timedelta(minutes=1),
                    deadline=now + timedelta(hours=3),
                    bench_version=14,
                    attempt_count=1,
                    manual_retry_grants=0,
                    legacy_completion_allowed=False,
                )
            )

        async def lease(at: datetime) -> ValidatorTicket | None:
            async with session_maker() as session, session.begin():
                return await tickets_mod.issue_generator_round_ticket(
                    session,
                    agent_id=agent_id,
                    validator_hotkey=_VALIDATOR.ss58_address,
                    now=at,
                    ttl=timedelta(minutes=90),
                    seed=5,
                    dataset_sha256="ef" * 32,
                    slot_id="slot-0",
                    bench_version=13,
                )

        assert await lease(now) is None
        # Once the v14 lease has lapsed the round may run on the agent.
        assert await lease(now + timedelta(hours=4)) is not None


class TestRoundRunsNeverSpendScoringAttempts:
    """SN-334: a round run never counts toward canonical scoring retries."""

    @pytest.fixture(autouse=True)
    def _pinned(self, monkeypatch: pytest.MonkeyPatch) -> None:
        async def _allowed(*_a: Any, **_k: Any) -> bool:
            return True

        import ditto.api_server.v13_scorer_cohort as cohort_mod

        monkeypatch.setattr(cohort_mod, "pinned_validator_allowed", _allowed)

    @staticmethod
    async def _lease(
        maker: async_sessionmaker[AsyncSession],
        agent_id: UUID,
        *,
        now: datetime,
        slot_id: str = "slot-0",
    ) -> ValidatorTicket:
        async with maker() as session, session.begin():
            ticket = await tickets_mod.issue_generator_round_ticket(
                session,
                agent_id=agent_id,
                validator_hotkey=_VALIDATOR.ss58_address,
                now=now,
                ttl=timedelta(minutes=90),
                seed=5,
                dataset_sha256="ef" * 32,
                slot_id=slot_id,
                bench_version=13,
            )
            assert ticket is not None
            assert ticket.purpose == TicketPurpose.GENERATOR_ROUND
            return ticket

    @staticmethod
    def _open_circuit(at: datetime) -> ProviderOutageCircuit:
        return ProviderOutageCircuit(
            provider="openrouter",
            state="open",
            epoch=uuid4(),
            opened_at=at,
            retry_at=at + timedelta(minutes=10),
            last_failure_at=at,
            failure_count=3,
            last_error_code="upstream_5xx",
        )

    async def test_round_on_an_agent_with_no_prior_row_leaves_the_budget(
        self, session_maker: async_sessionmaker[AsyncSession]
    ) -> None:
        agent_id = await _seed_agent(session_maker, 0)
        key = (agent_id, 13, _VALIDATOR.ss58_address)
        now = datetime.now(UTC)

        # Created by the round lane: no scoring lease yet.
        ticket = await self._lease(session_maker, agent_id, now=now)
        assert ticket.attempt_count == 0
        assert not tickets_mod.counts_toward_scoring_retry(ticket)

        # Finished by a result, a validator fail, or an operator release: the
        # row reads as no row at all -- not scored, no cooldown, not spent.
        async with session_maker() as session, session.begin():
            row = await session.get(ValidatorTicket, key, with_for_update=True)
            assert row is not None
            tickets_mod.finish_generator_round_ticket(row)
        async with session_maker() as session:
            row = await session.get(ValidatorTicket, key)
            assert row is not None
            assert (row.status, row.attempt_count, row.retry_after) == (
                TicketStatus.EXPIRED,
                0,
                None,
            )
            assert not tickets_mod.ticket_retry_budget_spent(row)
            assert not tickets_mod.counts_toward_scoring_retry(row)

        # The next round re-leases it without charging, and a lapse past the
        # deadline starts no scoring cooldown.
        await self._lease(session_maker, agent_id, now=now)
        async with session_maker() as session, session.begin():
            await tickets_mod.expire_overdue_tickets(
                session, now=now + timedelta(hours=2)
            )
        async with session_maker() as session:
            row = await session.get(ValidatorTicket, key)
            assert row is not None
            assert (row.status, row.attempt_count, row.retry_after) == (
                TicketStatus.EXPIRED,
                0,
                None,
            )

        # Nor does a provider-outage park mint a scoring resume or write
        # scoring failure evidence onto the row.
        later = now + timedelta(hours=3)
        await self._lease(session_maker, agent_id, now=later)
        async with session_maker() as session, session.begin():
            parked = await park_scoring_leases(
                session, circuit=self._open_circuit(later), now=later
            )
            assert parked == 1
        async with session_maker() as session:
            row = await session.get(ValidatorTicket, key)
            assert row is not None
            assert row.status == TicketStatus.EXPIRED
            assert row.attempt_count == 0
            assert row.retry_after is None
            assert row.provider_outage_epoch is None
            assert row.failure_reason is None
            assert not tickets_mod.ticket_retry_budget_spent(row)

    async def test_round_on_an_existing_row_keeps_its_scoring_history(
        self, session_maker: async_sessionmaker[AsyncSession]
    ) -> None:
        agent_id = await _seed_agent(session_maker, 0)
        key = (agent_id, 13, _VALIDATOR.ss58_address)
        now = datetime.now(UTC)
        failed_at = now - timedelta(days=1)
        async with session_maker() as session, session.begin():
            session.add(
                ValidatorTicket(
                    agent_id=agent_id,
                    validator_hotkey=_VALIDATOR.ss58_address,
                    slot_id="slot-1",
                    status=TicketStatus.EXPIRED,
                    purpose=TicketPurpose.CANONICAL_QUORUM,
                    purpose_revision=1,
                    issued_at=failed_at - timedelta(hours=1),
                    deadline=failed_at,
                    bench_version=13,
                    seed=77,
                    attempt_count=1,
                    manual_retry_grants=1,
                    failure_reason="scoring_error",
                    failure_detail="harness_crashed",
                    failed_at=failed_at,
                    legacy_completion_allowed=False,
                )
            )

        ticket = await self._lease(session_maker, agent_id, now=now)
        assert (ticket.attempt_count, ticket.manual_retry_grants) == (1, 1)
        later = now + timedelta(minutes=5)
        async with session_maker() as session, session.begin():
            parked = await park_scoring_leases(
                session, circuit=self._open_circuit(later), now=later
            )
            assert parked == 1
        async with session_maker() as session:
            row = await session.get(ValidatorTicket, key)
            assert row is not None
            # The canonical attempt, grant and failure evidence are untouched.
            assert (row.attempt_count, row.manual_retry_grants) == (1, 1)
            assert row.provider_outage_epoch is None
            assert row.retry_after is None
            assert (row.failure_reason, row.failure_detail) == (
                "scoring_error",
                "harness_crashed",
            )
            # A finished round lease on a row with history still counts.
            assert tickets_mod.counts_toward_scoring_retry(row)

        await self._lease(session_maker, agent_id, now=later + timedelta(minutes=1))
        async with session_maker() as session, session.begin():
            row = await session.get(ValidatorTicket, key, with_for_update=True)
            assert row is not None
            tickets_mod.finish_generator_round_ticket(row)
        async with session_maker() as session:
            row = await session.get(ValidatorTicket, key)
            assert row is not None
            assert row.status == TicketStatus.SCORED
            assert (row.attempt_count, row.manual_retry_grants) == (1, 1)

    async def test_round_on_a_canary_row_drops_the_canary_attempt(
        self, session_maker: async_sessionmaker[AsyncSession]
    ) -> None:
        agent_id = await _seed_agent(session_maker, 0)
        key = (agent_id, 13, _VALIDATOR.ss58_address)
        now = datetime.now(UTC)
        failed_at = now - timedelta(hours=2)
        async with session_maker() as session, session.begin():
            session.add(
                ValidatorTicket(
                    agent_id=agent_id,
                    validator_hotkey=_VALIDATOR.ss58_address,
                    slot_id="slot-1",
                    status=TicketStatus.EXPIRED,
                    purpose=TicketPurpose.BENCHMARK_CANARY,
                    purpose_revision=1,
                    issued_at=failed_at - timedelta(hours=1),
                    deadline=failed_at,
                    bench_version=13,
                    seed=77,
                    attempt_count=1,
                    manual_retry_grants=0,
                    failure_reason="scoring_error",
                    failure_detail="canary_failed",
                    failed_at=failed_at,
                    legacy_completion_allowed=False,
                )
            )

        # The canary's attempt is not scoring history: the round lease reads
        # as a round-only row, not one with a spent scoring attempt.
        ticket = await self._lease(session_maker, agent_id, now=now)
        assert (ticket.attempt_count, ticket.manual_retry_grants) == (0, 0)
        assert ticket.failure_reason is None
        assert tickets_mod.is_round_only_ticket(ticket)

        async with session_maker() as session, session.begin():
            row = await session.get(ValidatorTicket, key, with_for_update=True)
            assert row is not None
            tickets_mod.finish_generator_round_ticket(row)
        async with session_maker() as session:
            row = await session.get(ValidatorTicket, key)
            assert row is not None
            # Closed like any round-only row: no quorum slot, budget intact.
            assert (row.status, row.attempt_count, row.retry_after) == (
                TicketStatus.EXPIRED,
                0,
                None,
            )
            assert not tickets_mod.counts_toward_scoring_retry(row)
            assert not tickets_mod.ticket_retry_budget_spent(row)


def test_round_capability_does_not_need_the_private_v13_transport() -> None:
    """A scorer serving rounds is round-capable with private datasets off.

    The private V13 transport stays disabled fleet-wide, so requiring it here
    would leave every validator unable to lease a round.
    """
    from ditto.tests.db.queries.test_benchmark_rollout import _heartbeat

    now = datetime.now(UTC).replace(microsecond=0)
    heartbeat = _heartbeat("5" + "C" * 47, now, versions=[7, 13], protocol_version=18)
    assert heartbeat.capabilities is not None
    heartbeat.capabilities["sandbox_memory_limit"] = True
    scorer = heartbeat.capabilities["scorer_benchmarks"]
    scorer["private_datasets"] = False
    scorer["generator_rounds"] = True
    assert lane_mod._round_column_capacity(heartbeat, now=now) is not None
    scorer["generator_rounds"] = False
    assert lane_mod._round_column_capacity(heartbeat, now=now) is None


def test_round_column_capacity_defaults_to_the_legacy_column() -> None:
    """A scorer that does not advertise its column size runs only the legacy
    32-case column: its validator refuses a job above the old 8 x 32 bound."""
    from ditto.tests.db.queries.test_benchmark_rollout import _heartbeat

    now = datetime.now(UTC).replace(microsecond=0)
    heartbeat = _heartbeat("5" + "C" * 47, now, versions=[7, 13], protocol_version=18)
    assert heartbeat.capabilities is not None
    heartbeat.capabilities["sandbox_memory_limit"] = True
    scorer = heartbeat.capabilities["scorer_benchmarks"]
    scorer["generator_rounds"] = True
    assert lane_mod._round_column_capacity(heartbeat, now=now) == 32
    scorer["generator_round_max_cases"] = 80
    assert lane_mod._round_column_capacity(heartbeat, now=now) == 80


def test_round_lease_cutoff_scales_with_the_round() -> None:
    """Small rounds keep the 20-minute floor; a round of 70 cases per column
    over five columns needs 5 min + 350 x 4 s, about 28 minutes."""
    assert round_lease_cutoff(0) == ROUND_LEASE_CUTOFF
    assert round_lease_cutoff(160) == ROUND_LEASE_CUTOFF  # 32 x 5
    assert round_lease_cutoff(350) == timedelta(minutes=5, seconds=1400)
    assert round_lease_cutoff(400) == timedelta(minutes=5, seconds=1600)
    # The 8 x 80 cap still leaves a one-epoch round (~72 min) a lease window.
    assert round_lease_cutoff(8 * 80) < timedelta(minutes=50)


def _head(
    *, epoch: int, last_epoch_block: int, block: int, next_epoch: int | None = None
) -> EpochSchedule:
    return EpochSchedule(
        netuid=118,
        subnet_epoch_index=epoch,
        last_epoch_block=last_epoch_block,
        pending_epoch_at=0 if next_epoch is None else next_epoch,
        tempo=360,
        blocks_since_last_step=block - last_epoch_block,
        block=block,
        block_hash=_BLOCK,
        block_timestamp=None,
        next_epoch_block=(last_epoch_block + 360 if next_epoch is None else next_epoch),
    )


def test_round_clock_continues_indexes_across_a_cadence_change() -> None:
    # No round yet: the original keying.
    assert derive_round_clock(26_046, 4, None) == RoundClock(6_511, 26_044, 4)
    # Inside the anchor round's span the epoch belongs to it, at its span.
    assert derive_round_clock(26_046, 4, (26_046, 26_046, 1)) == RoundClock(
        26_046, 26_046, 1
    )
    assert derive_round_clock(29, 1, (7, 28, 4)) == RoundClock(7, 28, 4)
    # Past it, rounds of the current cadence follow back to back.
    clock = derive_round_clock(26_047, 4, (26_046, 26_046, 1))
    assert clock == RoundClock(26_047, 26_047, 4) and clock.next_round_epoch == 26_051
    assert derive_round_clock(26_055, 4, (26_046, 26_046, 1)) == RoundClock(
        26_049, 26_055, 4
    )
    assert derive_round_clock(26_058, 4, (26_046, 26_046, 1)) == RoundClock(
        26_049, 26_055, 4
    )
    # Shortening works the same way.
    assert derive_round_clock(40, 1, (9, 36, 4)) == RoundClock(10, 40, 1)
    assert derive_round_clock(42, 1, (9, 36, 4)) == RoundClock(12, 42, 1)


def test_round_seconds_left_tracks_the_closing_boundary() -> None:
    row = GeneratorRound(
        round_index=7, epochs_per_round=1, first_epoch_index=7, open_block=9_000
    )
    cutoff = ROUND_LEASE_CUTOFF.total_seconds()
    closing = round_seconds_left(
        row, _head(epoch=7, last_epoch_block=9_000, block=9_300)
    )
    assert closing == 60 * 12
    assert closing < cutoff
    opened = round_seconds_left(
        row, _head(epoch=7, last_epoch_block=9_000, block=9_005)
    )
    assert opened is not None and opened > cutoff
    # An owner-scheduled early epoch closes the round sooner than the tempo.
    early = _head(epoch=7, last_epoch_block=9_000, block=9_005, next_epoch=9_050)
    assert round_seconds_left(row, early) == 45 * 12
    # A multi-epoch round adds a tempo per epoch still to run after the next.
    row = GeneratorRound(
        round_index=7, epochs_per_round=4, first_epoch_index=28, open_block=9_000
    )
    mid = round_seconds_left(row, _head(epoch=29, last_epoch_block=9_360, block=9_400))
    assert mid == ((9_360 + 360 + 2 * 360) - 9_400) * 12
    # Past the closing epoch no time is left; before the round, no estimate.
    assert round_seconds_left(row, _head(epoch=32, last_epoch_block=0, block=1)) == 0
    assert round_seconds_left(row, _head(epoch=27, last_epoch_block=0, block=1)) is None


def test_round_signature_ignores_labels_order_and_counted() -> None:
    """The same generator sources on the same panel measure the same thing,
    whichever column is counted; a different source or champion does not."""
    from ditto.api_server.generator_rounds import _round_signature

    a = {"submission_id": "a", "source_sha256": "1", "public_default": False}
    b = {"submission_id": "b", "source_sha256": "2", "public_default": False}
    panel = [
        {"agent_id": "x", "champion": True},
        {"agent_id": "y", "champion": False},
    ]
    params: dict[str, float | int] = {"min_panel": 3, "target_cases": 70}

    def signature(columns: list[dict], seats: list[dict] = panel) -> str:
        return _round_signature(
            columns=columns,
            panel=seats,
            bench_version=15,
            cases_per_column=70,
            score_params=params,
        )

    base = signature(
        [
            {**a, "column_id": "c0", "counted": True},
            {**b, "column_id": "c1", "counted": False},
        ]
    )
    assert base == signature(
        [
            {**b, "column_id": "c0", "counted": True},
            {**a, "column_id": "c1", "counted": False},
        ]
    )
    assert base != signature(
        [{**a, "column_id": "c0"}, {**b, "column_id": "c1", "source_sha256": "3"}]
    )
    assert base != signature(
        [{**a, "column_id": "c0"}, {**b, "column_id": "c1"}],
        [{"agent_id": "x", "champion": False}, {"agent_id": "y", "champion": True}],
    )
