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
from ditto.api_server.generator_paused_rounds import round_cost_microusd
from ditto.api_server.generator_rounds import (
    ROUND_LEASE_CUTOFF,
    ChainPosition,
    GeneratorRoundLoop,
    advance_rounds,
    build_round_ledger,
    get_round,
    round_column_seed,
    round_commitment,
    round_seconds_left,
    round_seed,
    select_round_columns,
)
from ditto.chain.models import EpochSchedule, NeuronInfo
from ditto.db.builtin_oracle import BUILTIN_ORACLE_AGENT_ID
from ditto.db.models import (
    Agent,
    BannedHotkey,
    GeneratorOperatorAction,
    GeneratorRound,
    GeneratorRoundAttempt,
    GeneratorRoundCaseVerdict,
    GeneratorSubmission,
    InferenceGrant,
    ProviderOutageCircuit,
    ValidatorTicket,
)
from ditto.db.queries.generator import claimed_fingerprints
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

    async def test_aged_followup_seats_with_unmeasured_and_matches_preview(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Under default 5 counted + 1 challenger settings (leaving 2 challenger
        slots after the exploration column), an aged family_position=1 build is
        seated alongside the top unmeasured family_position=0 build, and
        preview_generator_round matches the opened round 1:1."""
        _install(app, session_maker)
        await _apply_settings(
            client,
            counted_columns=5,
            challenger_columns=1,
            validator_rounds_enabled=True,
            skip_unchanged_rounds=False,
        )
        agents = [await _seed_agent(session_maker, rank) for rank in range(3)]
        _patch_panel(monkeypatch, agents)
        now = datetime.now(UTC)

        # 5 counted scored incumbents + 1 exploration scored generator.
        counted_ids = [
            await _seed_generator(
                session_maker,
                hotkey=f"5Counted{i}",
                owner=f"coldkey:counted-{i}",
                salt=f"counted-{i}",
            )
            for i in range(5)
        ]
        exploration_id = await _seed_generator(
            session_maker,
            hotkey="5Exploration",
            owner="coldkey:exploration",
            salt="exploration",
        )
        # An already-measured family (not in counted top 5) with an aged
        # family_position=1 follow-up waiting > 24h.
        followup_prev = await _seed_generator(
            session_maker,
            hotkey="5FollowupPrev",
            owner="coldkey:followup",
            salt="followup-prev",
        )
        followup_new = await _seed_generator(
            session_maker,
            hotkey="5FollowupNew",
            owner="coldkey:followup",
            salt="followup-new",
        )
        # 3 fresh unmeasured family_position=0 submissions arriving now.
        fresh_ids = [
            await _seed_generator(
                session_maker,
                hotkey=f"5Fresh{i}",
                owner=f"coldkey:fresh-{i}",
                salt=f"fresh-{i}",
            )
            for i in range(3)
        ]
        async with session_maker() as session, session.begin():
            for idx, sid in enumerate(counted_ids):
                row = await session.get(GeneratorSubmission, sid)
                assert row is not None
                row.module = f"example.com/counted-{idx}"
                row.qualified_at = now - timedelta(hours=72)
                row.round_score = 0.9 - idx * 0.05
                row.round_scored_index = 1
            expl_row = await session.get(GeneratorSubmission, exploration_id)
            assert expl_row is not None
            expl_row.module = "example.com/exploration"
            expl_row.qualified_at = now - timedelta(hours=72)
            expl_row.round_score = 0.3
            expl_row.round_scored_index = 0

            prev_row = await session.get(GeneratorSubmission, followup_prev)
            assert prev_row is not None
            prev_row.module = "example.com/followup"
            prev_row.qualified_at = now - timedelta(hours=72)
            prev_row.round_score = 0.2
            prev_row.round_scored_index = 1

            new_row = await session.get(GeneratorSubmission, followup_new)
            assert new_row is not None
            new_row.module = "example.com/followup"
            new_row.qualified_at = now - timedelta(hours=30)

            for idx, sid in enumerate(fresh_ids):
                row = await session.get(GeneratorSubmission, sid)
                assert row is not None
                row.module = f"example.com/fresh-{idx}"
                row.qualified_at = now - timedelta(minutes=30 - idx * 5)

        preview = (await client.get(f"{_ROUNDS_URL}/preview", headers=_ADMIN)).json()
        challenger_cols = [
            c["submission_id"] for c in preview["columns"] if not c["counted"]
        ]
        assert len(preview["columns"]) == 8
        assert str(exploration_id) in challenger_cols
        assert str(fresh_ids[0]) in challenger_cols
        assert str(followup_new) in challenger_cols

        # Open a real round and verify 1:1 parity with preview_generator_round.
        await _advance(session_maker, 9)  # commits round 3
        await _advance(session_maker, 12)  # opens round 3
        async with session_maker() as session:
            opened = await get_round(session, 3)
            assert opened is not None and opened.status == "generating"
            assert [
                (c["column_id"], c["submission_id"], c["counted"])
                for c in opened.columns or []
            ] == [
                (c["column_id"], c["submission_id"], c["counted"])
                for c in preview["columns"]
            ]

    async def test_spam_family_cannot_crowd_out_unmeasured_challenger_slot(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Even when a spamming template family has 5 aged builds across
        distinct owners, it gets at most one challenger slot and cannot displace
        the reserved unmeasured family_position=0 slot."""
        _install(app, session_maker)
        await _apply_settings(
            client,
            counted_columns=5,
            challenger_columns=1,
            validator_rounds_enabled=True,
            skip_unchanged_rounds=False,
        )
        agents = [await _seed_agent(session_maker, rank) for rank in range(3)]
        _patch_panel(monkeypatch, agents)
        now = datetime.now(UTC)

        counted_ids = [
            await _seed_generator(
                session_maker,
                hotkey=f"5SpamCnt{i}",
                owner=f"coldkey:spam-cnt-{i}",
                salt=f"spam-cnt-{i}",
            )
            for i in range(5)
        ]
        exploration_id = await _seed_generator(
            session_maker,
            hotkey="5SpamExpl",
            owner="coldkey:spam-expl",
            salt="spam-expl",
        )
        spam_measured = await _seed_generator(
            session_maker,
            hotkey="5SpamBase",
            owner="coldkey:spam-owner-0",
            salt="spam-base",
        )
        # 5 aged builds from distinct owners sharing the exact same template
        # (same module, file_count, size_bytes) -> one template family.
        spam_builds = [
            await _seed_generator(
                session_maker,
                hotkey=f"5SpamBuild{i}",
                owner=f"coldkey:spam-owner-{i + 1}",
                salt=f"spam-build-{i}",
            )
            for i in range(5)
        ]
        honest_unmeasured = await _seed_generator(
            session_maker,
            hotkey="5HonestNew",
            owner="coldkey:honest-new",
            salt="honest-new",
        )
        async with session_maker() as session, session.begin():
            for idx, sid in enumerate(counted_ids):
                row = await session.get(GeneratorSubmission, sid)
                assert row is not None
                row.module = f"example.com/cnt-{idx}"
                row.qualified_at = now - timedelta(hours=96)
                row.round_score = 0.9 - idx * 0.05
                row.round_scored_index = 2
            expl_row = await session.get(GeneratorSubmission, exploration_id)
            assert expl_row is not None
            expl_row.module = "example.com/expl"
            expl_row.qualified_at = now - timedelta(hours=96)
            expl_row.round_score = 0.25
            expl_row.round_scored_index = 1

            base_row = await session.get(GeneratorSubmission, spam_measured)
            assert base_row is not None
            base_row.module = "example.com/spam-template"
            base_row.qualified_at = now - timedelta(hours=96)
            base_row.round_score = 0.2
            base_row.round_scored_index = 1

            for sid in spam_builds:
                row = await session.get(GeneratorSubmission, sid)
                assert row is not None
                row.module = "example.com/spam-template"
                row.qualified_at = now - timedelta(hours=72)

            honest_row = await session.get(GeneratorSubmission, honest_unmeasured)
            assert honest_row is not None
            honest_row.module = "example.com/honest-new"
            honest_row.qualified_at = now - timedelta(minutes=5)

        preview = (await client.get(f"{_ROUNDS_URL}/preview", headers=_ADMIN)).json()
        challenger_cols = [
            c["submission_id"] for c in preview["columns"] if not c["counted"]
        ]
        assert len(preview["columns"]) == 8
        assert str(honest_unmeasured) in challenger_cols
        assert sum(1 for sid in spam_builds if str(sid) in challenger_cols) == 1

    async def test_single_remaining_challenger_slot_does_not_starve_either_class(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """With 6 counted columns + 1 exploration column (only 1 challenger slot
        remaining under challenger_columns=1), a fresh family_position=0 goes
        first while family_position=1 is young, and the aged family_position=1
        takes the slot once it ages past the threshold."""
        _install(app, session_maker)
        await _apply_settings(
            client,
            counted_columns=6,
            challenger_columns=1,
            validator_rounds_enabled=True,
            skip_unchanged_rounds=False,
        )
        agents = [await _seed_agent(session_maker, rank) for rank in range(3)]
        _patch_panel(monkeypatch, agents)
        now = datetime.now(UTC)

        counted_ids = [
            await _seed_generator(
                session_maker,
                hotkey=f"5SixCnt{i}",
                owner=f"coldkey:six-cnt-{i}",
                salt=f"six-cnt-{i}",
            )
            for i in range(6)
        ]
        exploration_id = await _seed_generator(
            session_maker,
            hotkey="5SixExpl",
            owner="coldkey:six-expl",
            salt="six-expl",
        )
        followup_prev = await _seed_generator(
            session_maker,
            hotkey="5SixPrev",
            owner="coldkey:six-followup",
            salt="six-prev",
        )
        followup_new = await _seed_generator(
            session_maker,
            hotkey="5SixNew",
            owner="coldkey:six-followup",
            salt="six-new",
        )
        unmeasured_id = await _seed_generator(
            session_maker,
            hotkey="5SixFresh",
            owner="coldkey:six-fresh",
            salt="six-fresh",
        )
        async with session_maker() as session, session.begin():
            for idx, sid in enumerate(counted_ids):
                row = await session.get(GeneratorSubmission, sid)
                assert row is not None
                row.module = f"example.com/six-cnt-{idx}"
                row.qualified_at = now - timedelta(hours=96)
                row.round_score = 0.9 - idx * 0.05
                row.round_scored_index = 2
            expl_row = await session.get(GeneratorSubmission, exploration_id)
            assert expl_row is not None
            expl_row.module = "example.com/six-expl"
            expl_row.qualified_at = now - timedelta(hours=96)
            expl_row.round_score = 0.25
            expl_row.round_scored_index = 1

            prev_row = await session.get(GeneratorSubmission, followup_prev)
            assert prev_row is not None
            prev_row.module = "example.com/six-followup"
            prev_row.qualified_at = now - timedelta(hours=96)
            prev_row.round_score = 0.2
            prev_row.round_scored_index = 2

            new_row = await session.get(GeneratorSubmission, followup_new)
            assert new_row is not None
            new_row.module = "example.com/six-followup"
            new_row.qualified_at = now - timedelta(hours=2)

            fresh_row = await session.get(GeneratorSubmission, unmeasured_id)
            assert fresh_row is not None
            fresh_row.module = "example.com/six-fresh"
            fresh_row.qualified_at = now - timedelta(minutes=5)

        # While followup_new is young (2h), the unmeasured family takes the slot.
        preview_young = (
            await client.get(f"{_ROUNDS_URL}/preview", headers=_ADMIN)
        ).json()
        young_challengers = [
            c["submission_id"] for c in preview_young["columns"] if not c["counted"]
        ]
        assert young_challengers == [str(exploration_id), str(unmeasured_id)]

        # Once followup_new has waited >= 24h behind unmeasured_id, it takes the slot.
        async with session_maker() as session, session.begin():
            new_row = await session.get(GeneratorSubmission, followup_new)
            assert new_row is not None
            new_row.qualified_at = now - timedelta(hours=30)

        preview_aged = (
            await client.get(f"{_ROUNDS_URL}/preview", headers=_ADMIN)
        ).json()
        aged_challengers = [
            c["submission_id"] for c in preview_aged["columns"] if not c["counted"]
        ]
        assert aged_challengers == [str(exploration_id), str(followup_new)]

    async def test_two_incumbent_upgrades_do_not_starve_waiting_challenger_queue(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """When two top-5 incumbents upload direct replacements while newcomers
        wait and 2 challenger slots remain, at most 1 incumbent upgrade is
        seated so at least 1 waiting newcomer advances (even if the second
        incumbent upgrade qualified earlier than the newcomer)."""
        _install(app, session_maker)
        await _apply_settings(
            client,
            counted_columns=5,
            challenger_columns=1,
            validator_rounds_enabled=True,
            skip_unchanged_rounds=False,
        )
        agents = [await _seed_agent(session_maker, rank) for rank in range(3)]
        _patch_panel(monkeypatch, agents)
        now = datetime.now(UTC)

        # 5 scored incumbents from Round 100 + 3 extra scored generators so
        # that after 2 incumbents supersede, 5 active scored generators fill c0..c4
        # and 1 active scored exploration generator fills c5, leaving c6..c7 (2 slots).
        inc_ids = [
            await _seed_generator(
                session_maker,
                hotkey=f"5StarveInc{i}",
                owner=f"coldkey:starve-inc-{i}",
                salt=f"starve-inc-{i}",
            )
            for i in range(5)
        ]
        extra_ids = [
            await _seed_generator(
                session_maker,
                hotkey=f"5StarveExt{i}",
                owner=f"coldkey:starve-ext-{i}",
                salt=f"starve-ext-{i}",
            )
            for i in range(3)
        ]
        up0_id = await _seed_generator(
            session_maker,
            hotkey="5StarveInc0",
            owner="coldkey:starve-inc-0",
            salt="starve-up-0",
        )
        up1_id = await _seed_generator(
            session_maker,
            hotkey="5StarveInc1",
            owner="coldkey:starve-inc-1",
            salt="starve-up-1",
        )
        newcomer0_id = await _seed_generator(
            session_maker,
            hotkey="5StarveNew0",
            owner="coldkey:starve-new-0",
            salt="starve-new-0",
        )
        newcomer1_id = await _seed_generator(
            session_maker,
            hotkey="5StarveNew1",
            owner="coldkey:starve-new-1",
            salt="starve-new-1",
        )

        async with session_maker() as session, session.begin():
            cols: list[dict[str, Any]] = []
            score_cols: list[dict[str, Any]] = []
            for idx, sid in enumerate(inc_ids):
                row = await session.get(GeneratorSubmission, sid)
                assert row is not None
                row.module = f"example.com/starve-inc-{idx}"
                row.submitted_at = now - timedelta(hours=72)
                row.qualified_at = now - timedelta(hours=70)
                row.round_score = 0.90 - idx * 0.04
                row.round_scored_index = 100
                if idx == 0:
                    row.status = "superseded"
                    row.status_reason = f"superseded by {up0_id}"
                elif idx == 1:
                    row.status = "superseded"
                    row.status_reason = f"superseded by {up1_id}"
                cols.append(
                    {
                        "column_id": f"c{idx}",
                        "submission_id": str(sid),
                        "miner_hotkey": row.miner_hotkey,
                        "owner_key": row.owner_key,
                        "source_sha256": row.source_sha256,
                        "counted": True,
                        "public_default": False,
                    }
                )
                score_cols.append(
                    {
                        "column_id": f"c{idx}",
                        "pack": {
                            "status": "scored",
                            "score": 0.90 - idx * 0.04,
                            "raw_credit": 0.90 - idx * 0.04,
                            "discriminating": 1,
                            "trivial": 0,
                            "unsolved": 0,
                            "duplicate": 0,
                            "unsolved_rate": 0.0,
                            "cases": [],
                        },
                    }
                )
            for idx, sid in enumerate(extra_ids):
                row = await session.get(GeneratorSubmission, sid)
                assert row is not None
                row.module = f"example.com/starve-ext-{idx}"
                row.submitted_at = now - timedelta(hours=72)
                row.qualified_at = now - timedelta(hours=70)
                row.round_score = 0.50 - idx * 0.05
                row.round_scored_index = 100
                cols.append(
                    {
                        "column_id": f"c{5 + idx}",
                        "submission_id": str(sid),
                        "miner_hotkey": row.miner_hotkey,
                        "owner_key": row.owner_key,
                        "source_sha256": row.source_sha256,
                        "counted": False,
                        "public_default": False,
                    }
                )
                score_cols.append(
                    {
                        "column_id": f"c{5 + idx}",
                        "pack": {
                            "status": "scored",
                            "score": 0.50 - idx * 0.05,
                            "raw_credit": 0.50 - idx * 0.05,
                            "discriminating": 1,
                            "trivial": 0,
                            "unsolved": 0,
                            "duplicate": 0,
                            "unsolved_rate": 0.0,
                            "cases": [],
                        },
                    }
                )
            # Qualify BOTH incumbent upgrades earlier than newcomers so that
            # up1 would also outrank newcomer0 in normal waiting order if not
            # prevented from reclaiming the reserved waiting-queue slot.
            for sid, mod, hours_ago in (
                (up0_id, "example.com/starve-up-0", 4),
                (up1_id, "example.com/starve-up-1", 3),
                (newcomer0_id, "example.com/starve-new-0", 2),
                (newcomer1_id, "example.com/starve-new-1", 1),
            ):
                row = await session.get(GeneratorSubmission, sid)
                assert row is not None
                row.module = mod
                row.submitted_at = now - timedelta(hours=hours_ago, minutes=10)
                row.qualified_at = now - timedelta(hours=hours_ago)
            session.add(
                GeneratorRound(
                    round_index=100,
                    first_epoch_index=100,
                    committed_epoch_index=99,
                    commitment_publication="disabled",
                    status="scored",
                    epochs_per_round=4,
                    commitment="1" * 64,
                    secret=b"\x01" * 32,
                    seed="2" * 64,
                    committed_at=now - timedelta(hours=10),
                    opened_at=now - timedelta(hours=9),
                    scored_at=now - timedelta(hours=6),
                    columns=cols,
                    panel=[],
                    score={"columns": score_cols, "agents": []},
                )
            )

        preview = (await client.get(f"{_ROUNDS_URL}/preview", headers=_ADMIN)).json()
        challenger_cols = [
            c["submission_id"] for c in preview["columns"] if not c["counted"]
        ]
        assert len(preview["columns"]) == 8
        # c5 = exploration (extra_ids[2]), c6 = up0 (top incumbent upgrade),
        # c7 = newcomer0 (guaranteed non-upgrade waiting challenger).
        assert str(extra_ids[2]) in challenger_cols
        assert str(up0_id) in challenger_cols
        assert str(newcomer0_id) in challenger_cols
        assert str(up1_id) not in challenger_cols

    async def test_two_incumbent_upgrades_both_seat_when_waiting_queue_empty(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """When two top-5 incumbents upload direct replacements and no
        non-upgrade challengers are waiting, both incumbent upgrades are seated."""
        _install(app, session_maker)
        await _apply_settings(
            client,
            counted_columns=5,
            challenger_columns=1,
            validator_rounds_enabled=True,
            skip_unchanged_rounds=False,
        )
        agents = [await _seed_agent(session_maker, rank) for rank in range(3)]
        _patch_panel(monkeypatch, agents)
        now = datetime.now(UTC)

        inc_ids = [
            await _seed_generator(
                session_maker,
                hotkey=f"5EmptyInc{i}",
                owner=f"coldkey:empty-inc-{i}",
                salt=f"empty-inc-{i}",
            )
            for i in range(5)
        ]
        extra_ids = [
            await _seed_generator(
                session_maker,
                hotkey=f"5EmptyExt{i}",
                owner=f"coldkey:empty-ext-{i}",
                salt=f"empty-ext-{i}",
            )
            for i in range(3)
        ]
        up0_id = await _seed_generator(
            session_maker,
            hotkey="5EmptyInc0",
            owner="coldkey:empty-inc-0",
            salt="empty-up-0",
        )
        up1_id = await _seed_generator(
            session_maker,
            hotkey="5EmptyInc1",
            owner="coldkey:empty-inc-1",
            salt="empty-up-1",
        )

        async with session_maker() as session, session.begin():
            cols: list[dict[str, Any]] = []
            score_cols: list[dict[str, Any]] = []
            for idx, sid in enumerate(inc_ids):
                row = await session.get(GeneratorSubmission, sid)
                assert row is not None
                row.module = f"example.com/empty-inc-{idx}"
                row.submitted_at = now - timedelta(hours=72)
                row.qualified_at = now - timedelta(hours=70)
                row.round_score = 0.90 - idx * 0.04
                row.round_scored_index = 100
                if idx == 0:
                    row.status = "superseded"
                    row.status_reason = f"superseded by {up0_id}"
                elif idx == 1:
                    row.status = "superseded"
                    row.status_reason = f"superseded by {up1_id}"
                cols.append(
                    {
                        "column_id": f"c{idx}",
                        "submission_id": str(sid),
                        "miner_hotkey": row.miner_hotkey,
                        "owner_key": row.owner_key,
                        "source_sha256": row.source_sha256,
                        "counted": True,
                        "public_default": False,
                    }
                )
                score_cols.append(
                    {
                        "column_id": f"c{idx}",
                        "pack": {
                            "status": "scored",
                            "score": 0.90 - idx * 0.04,
                            "raw_credit": 0.90 - idx * 0.04,
                            "discriminating": 1,
                            "trivial": 0,
                            "unsolved": 0,
                            "duplicate": 0,
                            "unsolved_rate": 0.0,
                            "cases": [],
                        },
                    }
                )
            for idx, sid in enumerate(extra_ids):
                row = await session.get(GeneratorSubmission, sid)
                assert row is not None
                row.module = f"example.com/empty-ext-{idx}"
                row.submitted_at = now - timedelta(hours=72)
                row.qualified_at = now - timedelta(hours=70)
                row.round_score = 0.50 - idx * 0.05
                row.round_scored_index = 100
                cols.append(
                    {
                        "column_id": f"c{5 + idx}",
                        "submission_id": str(sid),
                        "miner_hotkey": row.miner_hotkey,
                        "owner_key": row.owner_key,
                        "source_sha256": row.source_sha256,
                        "counted": False,
                        "public_default": False,
                    }
                )
                score_cols.append(
                    {
                        "column_id": f"c{5 + idx}",
                        "pack": {
                            "status": "scored",
                            "score": 0.50 - idx * 0.05,
                            "raw_credit": 0.50 - idx * 0.05,
                            "discriminating": 1,
                            "trivial": 0,
                            "unsolved": 0,
                            "duplicate": 0,
                            "unsolved_rate": 0.0,
                            "cases": [],
                        },
                    }
                )
            for sid, mod, hours_ago in (
                (up0_id, "example.com/empty-up-0", 2),
                (up1_id, "example.com/empty-up-1", 1),
            ):
                row = await session.get(GeneratorSubmission, sid)
                assert row is not None
                row.module = mod
                row.submitted_at = now - timedelta(hours=hours_ago, minutes=10)
                row.qualified_at = now - timedelta(hours=hours_ago)
            session.add(
                GeneratorRound(
                    round_index=100,
                    first_epoch_index=100,
                    committed_epoch_index=99,
                    commitment_publication="disabled",
                    status="scored",
                    epochs_per_round=4,
                    commitment="3" * 64,
                    secret=b"\x03" * 32,
                    seed="4" * 64,
                    committed_at=now - timedelta(hours=10),
                    opened_at=now - timedelta(hours=9),
                    scored_at=now - timedelta(hours=6),
                    columns=cols,
                    panel=[],
                    score={"columns": score_cols, "agents": []},
                )
            )

        preview = (await client.get(f"{_ROUNDS_URL}/preview", headers=_ADMIN)).json()
        challenger_cols = [
            c["submission_id"] for c in preview["columns"] if not c["counted"]
        ]
        assert len(preview["columns"]) == 8
        assert str(extra_ids[2]) in challenger_cols
        assert str(up0_id) in challenger_cols
        assert str(up1_id) in challenger_cols

    async def test_single_incumbent_upgrade_seats_alongside_waiting_challenger(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """When one top-5 incumbent uploads a direct replacement and newcomers
        wait with 2 challenger slots remaining, both the incumbent upgrade and
        the top waiting newcomer are seated."""
        _install(app, session_maker)
        await _apply_settings(
            client,
            counted_columns=5,
            challenger_columns=1,
            validator_rounds_enabled=True,
            skip_unchanged_rounds=False,
        )
        agents = [await _seed_agent(session_maker, rank) for rank in range(3)]
        _patch_panel(monkeypatch, agents)
        now = datetime.now(UTC)

        inc_ids = [
            await _seed_generator(
                session_maker,
                hotkey=f"5OneInc{i}",
                owner=f"coldkey:one-inc-{i}",
                salt=f"one-inc-{i}",
            )
            for i in range(5)
        ]
        extra_ids = [
            await _seed_generator(
                session_maker,
                hotkey=f"5OneExt{i}",
                owner=f"coldkey:one-ext-{i}",
                salt=f"one-ext-{i}",
            )
            for i in range(2)
        ]
        up0_id = await _seed_generator(
            session_maker,
            hotkey="5OneInc0",
            owner="coldkey:one-inc-0",
            salt="one-up-0",
        )
        newcomer0_id = await _seed_generator(
            session_maker,
            hotkey="5OneNew0",
            owner="coldkey:one-new-0",
            salt="one-new-0",
        )
        newcomer1_id = await _seed_generator(
            session_maker,
            hotkey="5OneNew1",
            owner="coldkey:one-new-1",
            salt="one-new-1",
        )

        async with session_maker() as session, session.begin():
            cols: list[dict[str, Any]] = []
            score_cols: list[dict[str, Any]] = []
            for idx, sid in enumerate(inc_ids):
                row = await session.get(GeneratorSubmission, sid)
                assert row is not None
                row.module = f"example.com/one-inc-{idx}"
                row.submitted_at = now - timedelta(hours=72)
                row.qualified_at = now - timedelta(hours=70)
                row.round_score = 0.90 - idx * 0.04
                row.round_scored_index = 100
                if idx == 0:
                    row.status = "superseded"
                    row.status_reason = f"superseded by {up0_id}"
                cols.append(
                    {
                        "column_id": f"c{idx}",
                        "submission_id": str(sid),
                        "miner_hotkey": row.miner_hotkey,
                        "owner_key": row.owner_key,
                        "source_sha256": row.source_sha256,
                        "counted": True,
                        "public_default": False,
                    }
                )
                score_cols.append(
                    {
                        "column_id": f"c{idx}",
                        "pack": {
                            "status": "scored",
                            "score": 0.90 - idx * 0.04,
                            "raw_credit": 0.90 - idx * 0.04,
                            "discriminating": 1,
                            "trivial": 0,
                            "unsolved": 0,
                            "duplicate": 0,
                            "unsolved_rate": 0.0,
                            "cases": [],
                        },
                    }
                )
            for idx, sid in enumerate(extra_ids):
                row = await session.get(GeneratorSubmission, sid)
                assert row is not None
                row.module = f"example.com/one-ext-{idx}"
                row.submitted_at = now - timedelta(hours=72)
                row.qualified_at = now - timedelta(hours=70)
                row.round_score = 0.50 - idx * 0.05
                row.round_scored_index = 100
                cols.append(
                    {
                        "column_id": f"c{5 + idx}",
                        "submission_id": str(sid),
                        "miner_hotkey": row.miner_hotkey,
                        "owner_key": row.owner_key,
                        "source_sha256": row.source_sha256,
                        "counted": False,
                        "public_default": False,
                    }
                )
                score_cols.append(
                    {
                        "column_id": f"c{5 + idx}",
                        "pack": {
                            "status": "scored",
                            "score": 0.50 - idx * 0.05,
                            "raw_credit": 0.50 - idx * 0.05,
                            "discriminating": 1,
                            "trivial": 0,
                            "unsolved": 0,
                            "duplicate": 0,
                            "unsolved_rate": 0.0,
                            "cases": [],
                        },
                    }
                )
            for sid, mod, hours_ago in (
                (newcomer0_id, "example.com/one-new-0", 3),
                (newcomer1_id, "example.com/one-new-1", 2),
                (up0_id, "example.com/one-up-0", 1),
            ):
                row = await session.get(GeneratorSubmission, sid)
                assert row is not None
                row.module = mod
                row.submitted_at = now - timedelta(hours=hours_ago, minutes=10)
                row.qualified_at = now - timedelta(hours=hours_ago)
            session.add(
                GeneratorRound(
                    round_index=100,
                    first_epoch_index=100,
                    committed_epoch_index=99,
                    commitment_publication="disabled",
                    status="scored",
                    epochs_per_round=4,
                    commitment="5" * 64,
                    secret=b"\x05" * 32,
                    seed="6" * 64,
                    committed_at=now - timedelta(hours=10),
                    opened_at=now - timedelta(hours=9),
                    scored_at=now - timedelta(hours=6),
                    columns=cols,
                    panel=[],
                    score={"columns": score_cols, "agents": []},
                )
            )

        preview = (await client.get(f"{_ROUNDS_URL}/preview", headers=_ADMIN)).json()
        challenger_cols = [
            c["submission_id"] for c in preview["columns"] if not c["counted"]
        ]
        assert len(preview["columns"]) == 8
        assert str(extra_ids[1]) in challenger_cols
        assert str(up0_id) in challenger_cols
        assert str(newcomer0_id) in challenger_cols
        assert str(newcomer1_id) not in challenger_cols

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
        await _apply_settings(
            client,
            validator_rounds_enabled=True,
            skip_unchanged_rounds=True,
            frontier_weight=1.0,
            frontier_oracle="builtin",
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
                "oracle_agent_id": str(BUILTIN_ORACLE_AGENT_ID),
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


class TestPanelFreshness:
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

    async def test_round_score_all_counted_insufficient_panel_voids(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Round 26282 regression: when 3/5 panel agents report so close_round
        sends the round to scoring, but per-case faults/self-exclusion leave
        every counted column with pack.status=insufficient_panel (even if an
        uncounted challenger column scored), record_round_score must void the
        round instead of writing 0.0 scores to the ledger."""
        _install(app, session_maker)
        await _apply_settings(
            client,
            validator_rounds_enabled=True,
            skip_unchanged_rounds=False,
            counted_columns=1,
            challenger_columns=1,
        )
        agents = [await _seed_agent(session_maker, rank) for rank in range(3)]
        _patch_panel(monkeypatch, agents)
        _patch_lane(monkeypatch)
        await _register_default(client)
        counted_gen = await _seed_generator(
            session_maker, hotkey="5GenCounted", owner="coldkey:cnt", salt="cnt"
        )
        await _qualify_all(session_maker)

        # Round 1 scores counted_gen normally.
        await _advance(session_maker, 3)
        await _advance(session_maker, 4)
        await _run_and_score_round(client)
        before = (await client.get("/api/v1/generator/board")).json()["entries"]
        assert [(e["miner_hotkey"], e["round_index"]) for e in before] == [
            ("5GenCounted", 1)
        ]
        async with session_maker() as session:
            sub = await session.get(GeneratorSubmission, counted_gen)
            assert sub is not None
            score_before = sub.round_score
            assert score_before is not None and sub.round_scored_index == 1

        # Add an uncounted challenger for round 2.
        challenger_gen = await _seed_generator(
            session_maker, hotkey="5GenChallenger", owner="coldkey:chg", salt="chg"
        )
        await _qualify_all(session_maker)

        await _advance(session_maker, 8)
        case_ids = await _generate_round(client)
        while (job := await _lease_job(client)) is not None:
            await _report(client, job, case_ids)
        work = (
            await client.get("/api/v1/generator-scorer/round-work", headers=_SCORER)
        ).json()["work"]
        assert work["kind"] == "score"
        payload = _matrix_score(work)
        # Mark every counted column insufficient_panel -> 0.0; keep the
        # uncounted challenger column scored.
        counted_ids = {
            c["column_id"] for c in work["matrix"]["columns"] if c["counted"]
        }
        assert counted_ids
        for col in payload["score"]["columns"]:
            if col["column_id"] in counted_ids:
                col["pack"]["status"] = "insufficient_panel"
                col["pack"]["score"] = 0.0
                col["pack"]["raw_credit"] = 0.0
                col["pack"]["cases"][0]["status"] = "insufficient_panel"
                col["pack"]["cases"][0]["panel_size"] = 2
                col["pack"]["cases"][0]["credit"] = 0.0

        resp = await client.post(
            "/api/v1/generator-scorer/round-score",
            headers=_SCORER,
            json=payload,
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["status"] == "void"

        detail = (await client.get(f"{_ROUNDS_URL}/2", headers=_ADMIN)).json()
        assert detail["summary"]["status"] == "void"
        assert detail["summary"]["void_reason"].startswith(
            "insufficient_panel: 0 of 1 counted column(s) reached min_panel"
        )
        assert detail["summary"]["scored_at"] is None
        # Board and submissions remain untouched.
        after = (await client.get("/api/v1/generator/board")).json()["entries"]
        assert after == before
        async with session_maker() as session:
            sub_cnt = await session.get(GeneratorSubmission, counted_gen)
            sub_chg = await session.get(GeneratorSubmission, challenger_gen)
            assert sub_cnt is not None and sub_chg is not None
            assert sub_cnt.round_score == score_before
            assert sub_cnt.round_scored_index == 1
            assert sub_chg.round_score is None
            assert sub_chg.round_scored_index is None
            assert not (
                await session.scalars(
                    select(GeneratorRoundCaseVerdict).where(
                        GeneratorRoundCaseVerdict.round_index == 2
                    )
                )
            ).all()

    async def test_round_score_partial_insufficient_panel_excludes_unmeasured_column(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """When some counted columns score cleanly but one column hits
        insufficient_panel (e.g. a per-case fault or panel owner self-exclusion),
        the round scores the measured columns and leaves the unmeasured column's
        submission and ledger untouched (never recording 0.0)."""
        _install(app, session_maker)
        await _apply_settings(
            client,
            validator_rounds_enabled=True,
            skip_unchanged_rounds=True,
            counted_columns=2,
            challenger_columns=1,
        )
        agents = [await _seed_agent(session_maker, rank) for rank in range(3)]
        _patch_panel(monkeypatch, agents)
        _patch_lane(monkeypatch)
        await _register_default(client)
        gen_a = await _seed_generator(
            session_maker, hotkey="5GenPartA", owner="coldkey:pa", salt="pa"
        )
        gen_b = await _seed_generator(
            session_maker, hotkey="5GenPartB", owner="coldkey:pb", salt="pb"
        )
        await _qualify_all(session_maker)

        # Round 1 scores both gen_a and gen_b.
        await _advance(session_maker, 3)
        await _advance(session_maker, 4)
        await _run_and_score_round(client)
        async with session_maker() as session:
            sub_b_before = await session.get(GeneratorSubmission, gen_b)
            assert sub_b_before is not None
            score_b_r1 = sub_b_before.round_score
            assert score_b_r1 is not None and sub_b_before.round_scored_index == 1

        # Add a fresh challenger gen_c for round 2.
        gen_c = await _seed_generator(
            session_maker, hotkey="5GenPartC", owner="coldkey:pc", salt="pc"
        )
        await _qualify_all(session_maker)

        await _advance(session_maker, 8)
        case_ids = await _generate_round(client)
        while (job := await _lease_job(client)) is not None:
            await _report(client, job, case_ids)
        work = (
            await client.get("/api/v1/generator-scorer/round-work", headers=_SCORER)
        ).json()["work"]
        assert work["kind"] == "score"
        payload = _matrix_score(work)
        async with session_maker() as session:
            rnd2 = await get_round(session, 2)
            assert rnd2 is not None
            col_by_sub = {
                UUID(c["submission_id"]): c["column_id"] for c in rnd2.columns or ()
            }
        # gen_a scores 0.5; gen_b and gen_c hit insufficient_panel -> 0.0.
        for col in payload["score"]["columns"]:
            if col["column_id"] == col_by_sub[gen_a]:
                col["pack"]["score"] = 0.5
            else:
                col["pack"]["status"] = "insufficient_panel"
                col["pack"]["score"] = 0.0
                col["pack"]["raw_credit"] = 0.0
                col["pack"]["cases"][0]["status"] = "insufficient_panel"
                col["pack"]["cases"][0]["panel_size"] = 2
                col["pack"]["cases"][0]["credit"] = 0.0

        resp = await client.post(
            "/api/v1/generator-scorer/round-score",
            headers=_SCORER,
            json=payload,
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["status"] == "scored"

        async with session_maker() as session:
            sub_a = await session.get(GeneratorSubmission, gen_a)
            sub_b = await session.get(GeneratorSubmission, gen_b)
            sub_c = await session.get(GeneratorSubmission, gen_c)
            assert sub_a is not None and sub_b is not None and sub_c is not None
            assert sub_a.round_score == pytest.approx(0.5)
            assert sub_a.round_scored_index == 2
            # Unmeasured columns keep their prior state (gen_c stays fresh).
            assert sub_b.round_score == pytest.approx(score_b_r1)
            assert sub_b.round_scored_index == 1
            assert sub_c.round_score is None
            assert sub_c.round_scored_index is None
            verdict_subs = set(
                await session.scalars(
                    select(GeneratorRoundCaseVerdict.submission_id).where(
                        GeneratorRoundCaseVerdict.round_index == 2
                    )
                )
            )
            assert verdict_subs == {gen_a}

        board = (await client.get("/api/v1/generator/board")).json()["entries"]
        by_hotkey = {e["miner_hotkey"]: e for e in board}
        assert set(by_hotkey) == {"5GenPartA", "5GenPartB"}
        assert by_hotkey["5GenPartA"]["round_index"] == 2
        assert by_hotkey["5GenPartA"]["score"] == pytest.approx(0.5)
        assert by_hotkey["5GenPartB"]["round_index"] == 1
        assert by_hotkey["5GenPartB"]["score"] == pytest.approx(score_b_r1)

        pub_detail = (await client.get("/api/v1/generator/rounds/2")).json()
        col_scores = {c["column_id"]: c["score"] for c in pub_detail["columns"]}
        assert col_scores[col_by_sub[gen_a]] == pytest.approx(0.5)
        assert col_scores[col_by_sub[gen_b]] is None
        assert col_scores[col_by_sub[gen_c]] is None

        # A round with insufficient_panel columns is incomplete and must not be
        # skipped as unchanged when the next round opens.
        await _advance(session_maker, 12)
        async with session_maker() as session:
            rnd3 = await get_round(session, 3)
            assert rnd3 is not None and rnd3.status == "generating"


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


class TestRoundDatasetChunks:
    """Backroom pages a closed round's dataset by byte offset: one 5.4 MB
    dataset does not fit one MCP tool result (1 MiB) and did not reliably
    finish inside Backroom's 20 s Platform budget."""

    @staticmethod
    async def _store_round(
        session_maker: async_sessionmaker[AsyncSession],
        round_index: int,
        *,
        status: str,
        dataset: bytes,
    ) -> None:
        now = datetime.now(UTC)
        async with session_maker() as session, session.begin():
            session.add(
                GeneratorRound(
                    round_index=round_index,
                    status=status,
                    epochs_per_round=4,
                    first_epoch_index=round_index * 4,
                    secret=b"\x01" * 32,
                    commitment=f"{round_index:064x}",
                    committed_at=now - timedelta(hours=2),
                    committed_epoch_index=round_index * 4 - 1,
                    commitment_publication="disabled",
                    open_epoch_index=round_index * 4,
                    opened_at=now - timedelta(hours=1),
                    seed="cd" * 32,
                    cases_per_column=8,
                    bench_version=14,
                    columns=[],
                    panel=[],
                    dataset_bytes=dataset,
                    dataset_sha256=hashlib.sha256(dataset).hexdigest(),
                    # The chunk read must never load these: give them weight.
                    column_cases={"c0": ["x" * 64] * 2000},
                )
            )

    async def test_chunks_rebuild_the_exact_dataset(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        from ditto.api_server.endpoints.admin_generator_rounds import (
            DATASET_CHUNK_MAX_BYTES,
        )

        _install(app, session_maker)
        # Incompressible and longer than two default chunks, so the last
        # chunk is partial and TOAST compression cannot hide an off-by-one.
        dataset = hashlib.shake_256(b"round 41").digest(
            2 * DATASET_CHUNK_MAX_BYTES + 777
        )
        await self._store_round(session_maker, 41, status="scored", dataset=dataset)

        url = f"{_ROUNDS_URL}/41/dataset/chunk"
        rebuilt = b""
        offset: int | None = 0
        pages = 0
        while offset is not None:
            resp = await client.get(url, params={"offset": offset}, headers=_ADMIN)
            assert resp.status_code == 200, resp.text
            body = resp.json()
            chunk = base64.b64decode(body["chunk_base64"])
            assert body["offset"] == offset == len(rebuilt)
            assert body["chunk_bytes"] == len(chunk) <= DATASET_CHUNK_MAX_BYTES
            assert body["chunk_sha256"] == hashlib.sha256(chunk).hexdigest()
            assert body["size_bytes"] == len(dataset)
            assert body["dataset_sha256"] == hashlib.sha256(dataset).hexdigest()
            assert body["seed"] == "cd" * 32
            rebuilt += chunk
            offset = body["next_offset"]
            pages += 1
        assert pages == 3
        assert rebuilt == dataset

        # A smaller page and an arbitrary offset slice the same bytes.
        resp = await client.get(
            url, params={"offset": 1000, "limit": 10}, headers=_ADMIN
        )
        assert resp.status_code == 200, resp.text
        assert base64.b64decode(resp.json()["chunk_base64"]) == dataset[1000:1010]
        assert resp.json()["next_offset"] == 1010

        # The whole-dataset read still serves the same exact bytes.
        whole = await client.get(f"{_ROUNDS_URL}/41/dataset", headers=_ADMIN)
        assert whole.status_code == 200, whole.text
        assert base64.b64decode(whole.json()["dataset_base64"]) == dataset

    async def test_chunk_refusals(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        from ditto.api_server.endpoints.admin_generator_rounds import (
            DATASET_CHUNK_MAX_BYTES,
        )

        _install(app, session_maker)
        await self._store_round(session_maker, 42, status="scored", dataset=b"{}")
        await self._store_round(session_maker, 43, status="running", dataset=b"{}")
        url = f"{_ROUNDS_URL}/42/dataset/chunk"

        assert (await client.get(url)).status_code in {401, 403}
        assert (
            await client.get(url, params={"offset": 2}, headers=_ADMIN)
        ).status_code == 416
        assert (
            await client.get(
                url, params={"limit": DATASET_CHUNK_MAX_BYTES + 1}, headers=_ADMIN
            )
        ).status_code == 422
        assert (
            await client.get(url, params={"offset": -1}, headers=_ADMIN)
        ).status_code == 422
        assert (
            await client.get(f"{_ROUNDS_URL}/43/dataset/chunk", headers=_ADMIN)
        ).status_code == 409
        assert (
            await client.get(f"{_ROUNDS_URL}/43/dataset", headers=_ADMIN)
        ).status_code == 409
        assert (
            await client.get(f"{_ROUNDS_URL}/999/dataset/chunk", headers=_ADMIN)
        ).status_code == 404
        resp = await client.get(url, headers=_ADMIN)
        assert resp.status_code == 200, resp.text
        assert resp.json()["next_offset"] is None
        assert base64.b64decode(resp.json()["chunk_base64"]) == b"{}"


class TestPopiSinglePassGeneratorGate:
    """When ``popi_settings.single_pass_generator_gate`` is enabled,
    ``validator_generator_round`` returns 204 for legacy multi-epoch panel
    leases. ``GeneratorRoundLoop`` / ``advance_rounds`` must match that exact
    gate (regardless of ``popi_settings.mode``) so it stops committing/opening
    doomed legacy rounds while keeping single-pass Stage-1 qualification,
    in-flight round closure, and past-round reveals intact."""

    async def _set_popi_gate(
        self,
        session_maker: async_sessionmaker[AsyncSession],
        *,
        expected_version: int,
        enabled: bool,
        mode: str = "enforce",
    ) -> int:
        from ditto.api_models.popi import (
            PopiSettingsUpdate,
            PopiSettingsValues,
            popi_settings_confirmation,
        )
        from ditto.api_server import popi as popi_lane

        async with session_maker() as session, session.begin():
            view = await popi_lane.apply_settings(
                session,
                PopiSettingsUpdate(
                    expected_version=expected_version,
                    settings=PopiSettingsValues(
                        mode=mode,  # type: ignore[arg-type]
                        single_pass_generator_gate=enabled,
                    ),
                    reason=f"test single_pass_generator_gate={enabled} mode={mode}",
                    actor="test@heyditto.ai",
                    confirmation=popi_settings_confirmation(mode),  # type: ignore[arg-type]
                ),
            )
            return view.version

    async def test_loop_skips_rounds_under_single_pass_gate_and_resumes(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from ditto.api_server.generator_rounds import (
            SINGLE_PASS_GENERATOR_GATE_SKIP_REASON,
        )

        chain = _install(app, session_maker)
        await _apply_settings(client, validator_rounds_enabled=True)
        agents = [await _seed_agent(session_maker, rank) for rank in range(3)]
        _patch_panel(monkeypatch, agents)
        _patch_lane(monkeypatch)
        await _register_default(client)
        await _qualify_all(session_maker)
        # Seed an unqualified generator so we verify single-pass Stage-1
        # qualification (/generator-scorer/work) remains completely untouched.
        unqualified_id = await _seed_generator(
            session_maker,
            hotkey="5GenStageOne",
            owner="coldkey:stage1",
            salt="s1",
            qualified=False,
        )

        loop = GeneratorRoundLoop(app_state=app.state, session_maker=session_maker)
        app.state.generator_round_loop = loop

        def _set_epoch(epoch: int) -> None:
            chain.read_epoch_schedule = AsyncMock(
                return_value=SimpleNamespace(
                    subnet_epoch_index=epoch,
                    last_epoch_block=epoch * 360,
                    tempo=360,
                    block=epoch * 360 + 5,
                    next_epoch_block=(epoch + 1) * 360,
                )
            )
            chain.get_finalized_block_hash = AsyncMock(return_value=_BLOCK)

        # Enable single_pass_generator_gate with mode="off" first to prove the
        # gate applies whenever single_pass_generator_gate=True regardless of
        # popi_settings.mode (matching validator_generator_round.py).
        ver = await self._set_popi_gate(
            session_maker, expected_version=0, enabled=True, mode="off"
        )
        _set_epoch(12)
        actions = await loop.tick()
        assert actions.skip_reason == SINGLE_PASS_GENERATOR_GATE_SKIP_REASON
        assert any(SINGLE_PASS_GENERATOR_GATE_SKIP_REASON in a for a in actions.actions)
        assert loop.status.last_skip_reason == SINGLE_PASS_GENERATOR_GATE_SKIP_REASON

        async with session_maker() as session:
            assert (await session.scalars(select(GeneratorRound))).all() == []

        # Also check enforce mode at subsequent round boundaries: zero new
        # rounds committed, opened, or voided, and zero round-work leased.
        ver = await self._set_popi_gate(
            session_maker, expected_version=ver, enabled=True, mode="enforce"
        )
        _set_epoch(16)
        actions = await loop.tick()
        assert actions.skip_reason == SINGLE_PASS_GENERATOR_GATE_SKIP_REASON
        assert loop.status.last_skip_reason == SINGLE_PASS_GENERATOR_GATE_SKIP_REASON
        async with session_maker() as session:
            assert (await session.scalars(select(GeneratorRound))).all() == []

        # Admin loop and preview endpoints surface the skip reason cleanly.
        loop_body = (await client.get(f"{_ROUNDS_URL}/loop", headers=_ADMIN)).json()
        assert loop_body["available"] is True
        assert loop_body["single_pass_generator_gate"] is True
        assert (
            loop_body["status"]["last_skip_reason"]
            == SINGLE_PASS_GENERATOR_GATE_SKIP_REASON
        )
        assert any(
            SINGLE_PASS_GENERATOR_GATE_SKIP_REASON in a
            for a in loop_body["status"]["last_actions"]
        )
        preview = (await client.get(f"{_ROUNDS_URL}/preview", headers=_ADMIN)).json()
        assert any(
            SINGLE_PASS_GENERATOR_GATE_SKIP_REASON in b for b in preview["blockers"]
        )

        # challenge-scorer gets no legacy round generation work, while
        # single-pass Stage-1 qualification (/work) is still leased normally.
        assert (
            await client.get("/api/v1/generator-scorer/round-work", headers=_SCORER)
        ).json()["work"] is None
        qual_work = (
            await client.get("/api/v1/generator-scorer/work", headers=_SCORER)
        ).json()["work"]
        assert qual_work is not None
        assert qual_work["submission_id"] == str(unqualified_id)

        # Disable single_pass_generator_gate: normal commit + open resumes.
        await self._set_popi_gate(
            session_maker, expected_version=ver, enabled=False, mode="enforce"
        )
        _set_epoch(19)
        resumed = await loop.tick()
        assert resumed.skip_reason is None
        assert loop.status.last_skip_reason is None
        assert "round 5: committed" in resumed.actions
        loop_body = (await client.get(f"{_ROUNDS_URL}/loop", headers=_ADMIN)).json()
        assert loop_body["single_pass_generator_gate"] is False
        assert loop_body["status"]["last_skip_reason"] is None

        _set_epoch(20)
        opened = await loop.tick()
        assert opened.skip_reason is None
        assert "round 5: generating" in opened.actions
        assert "round 6: committed" in opened.actions
        async with session_maker() as session:
            rnd5 = await get_round(session, 5)
            rnd6 = await get_round(session, 6)
            assert rnd5 is not None and rnd5.status == "generating"
            assert rnd6 is not None and rnd6.status == "committed"

    async def test_running_and_precommitted_rounds_drain_under_single_pass_gate(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """An already-running round (like SN118 round 26318) still closes
        cleanly at round end, a pre-committed successor voids without opening
        or burning challenge-scorer compute, and past rounds still reveal."""
        from ditto.api_server.generator_rounds import (
            SINGLE_PASS_GENERATOR_GATE_SKIP_REASON,
        )

        _install(app, session_maker)
        await _apply_settings(client, validator_rounds_enabled=True)
        agents = [await _seed_agent(session_maker, rank) for rank in range(3)]
        _patch_panel(monkeypatch, agents)
        _patch_lane(monkeypatch)
        await _register_default(client)
        await _qualify_all(session_maker)

        # Commit round 1 at epoch 3, open & generate round 1 at epoch 4 (this
        # also pre-commits round 2, matching the live 26318-running /
        # 26319-committed state).
        await _advance(session_maker, 3)
        await _advance(session_maker, 4)
        await _generate_round(client)
        async with session_maker() as session:
            r1 = await get_round(session, 1)
            r2 = await get_round(session, 2)
            assert r1 is not None and r1.status == "running"
            assert r2 is not None and r2.status == "committed"

        # Enable single_pass_generator_gate while round 1 is running.
        await self._set_popi_gate(
            session_maker, expected_version=0, enabled=True, mode="enforce"
        )

        # Mid-round tick (epoch 5): round 1 stays running, round 2 stays
        # untouched, and no round 3 is committed.
        actions = await _advance(session_maker, 5)
        assert any(SINGLE_PASS_GENERATOR_GATE_SKIP_REASON in a for a in actions)
        async with session_maker() as session:
            r1 = await get_round(session, 1)
            r2 = await get_round(session, 2)
            assert r1 is not None and r1.status == "running"
            assert r2 is not None and r2.status == "committed"
            assert await get_round(session, 3) is None

        # Round 2 boundary (epoch 8): round 1 closes cleanly at round end,
        # pre-committed round 2 voids unopened (never entering generating),
        # and no round 3 is committed.
        actions = await _advance(session_maker, 8)
        assert "round 1: void at round end" in actions
        assert f"round 2: void ({SINGLE_PASS_GENERATOR_GATE_SKIP_REASON})" in actions
        async with session_maker() as session:
            r1 = await get_round(session, 1)
            r2 = await get_round(session, 2)
            assert r1 is not None and r1.status == "void"
            assert r2 is not None and r2.status == "void"
            assert r2.seed is None
            assert r2.dataset_sha256 is None
            assert SINGLE_PASS_GENERATOR_GATE_SKIP_REASON in (r2.void_reason or "")
            assert await get_round(session, 3) is None

        # No round work is leased to challenge-scorer.
        assert (
            await client.get("/api/v1/generator-scorer/round-work", headers=_SCORER)
        ).json()["work"] is None

        # Next round boundary (epoch 12): no round 3 or 4 row is created at all,
        # and past final rounds still reveal once privacy_window_rounds elapses.
        await _advance(session_maker, 12)
        async with session_maker() as session:
            assert await get_round(session, 3) is None
            assert await get_round(session, 4) is None

        await _advance(session_maker, 20)
        async with session_maker() as session:
            r1 = await get_round(session, 1)
            r2 = await get_round(session, 2)
            assert r1 is not None and r1.revealed_at is not None
            assert r2 is not None and r2.revealed_at is not None
            assert await get_round(session, 5) is None
            assert await get_round(session, 6) is None

    async def test_deferred_committed_round_voids_as_gate_pause_not_infra(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """A committed round with a prior capacity open_deferral voids with
        the gate-pause reason (not an ``infra:`` validator-capacity prefix)
        when ``single_pass_generator_gate`` is enabled."""
        from ditto.api_server.generator_rounds import (
            OPEN_DEFERRED_KEY,
            SINGLE_PASS_GENERATOR_GATE_SKIP_REASON,
        )

        _install(app, session_maker)
        await _apply_settings(client, validator_rounds_enabled=True)
        agents = [await _seed_agent(session_maker, rank) for rank in range(3)]
        _patch_panel(monkeypatch, agents)
        _patch_lane(monkeypatch)
        await _register_default(client)
        await _qualify_all(session_maker)

        await _advance(session_maker, 3)
        async with session_maker() as session, session.begin():
            r1 = await get_round(session, 1, for_update=True)
            assert r1 is not None and r1.status == "committed"
            r1.generation = {
                **(r1.generation or {}),
                OPEN_DEFERRED_KEY: {
                    "since": "2026-12-23T00:00:00+00:00",
                    "reason": "no serviceable validators",
                },
            }

        await self._set_popi_gate(
            session_maker, expected_version=0, enabled=True, mode="enforce"
        )
        actions = await _advance(session_maker, 4)
        assert f"round 1: void ({SINGLE_PASS_GENERATOR_GATE_SKIP_REASON})" in actions
        async with session_maker() as session:
            r1 = await get_round(session, 1)
            assert r1 is not None and r1.status == "void"
            assert r1.void_reason is not None
            assert r1.void_reason.startswith(SINGLE_PASS_GENERATOR_GATE_SKIP_REASON)
            assert not r1.void_reason.startswith("infra:")

    async def _gated(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
        **settings: Any,
    ) -> None:
        """A lane that could run rounds, paused by the gate, with
        ``paused_round_interval_days`` at 6 unless ``settings`` says otherwise."""
        _install(app, session_maker)
        app.state.generator_round_loop = None
        await _apply_settings(
            client,
            **{
                "validator_rounds_enabled": True,
                "paused_round_interval_days": 6,
                **settings,
            },
        )
        agents = [await _seed_agent(session_maker, rank) for rank in range(3)]
        _patch_panel(monkeypatch, agents)
        _patch_lane(monkeypatch)
        await _register_default(client)
        await _qualify_all(session_maker)
        await self._set_popi_gate(
            session_maker, expected_version=0, enabled=True, mode="hybrid"
        )

    async def test_paused_interval_runs_one_round_and_pays_it(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        miner = await _seed_generator(
            session_maker, hotkey="5GenPaused", owner="coldkey:paused", salt="paused"
        )
        await self._gated(app, client, session_maker, monkeypatch, mode="enforce")

        assert "round 1: committed" in await _advance(session_maker, 3)
        opened = await _advance(session_maker, 4)
        assert "round 1: generating" in opened
        # Regular rounds commit the next one here; an occasional one does not.
        assert not any("round 2" in action for action in opened)
        # Nor does a later tick while it is generating.
        assert any(
            "round 1 is in flight" in a for a in await _advance(session_maker, 5)
        )
        async with session_maker() as session:
            assert await get_round(session, 2) is None
        await _run_and_score_round(client)

        async with session_maker() as session:
            ledger = await build_round_ledger(
                session, resolved=await load_settings(session), now=datetime.now(UTC)
            )
        assert [(e.submission_id, e.weight_eligible) for e in ledger.entries] == [
            (miner, True)
        ]

        # Nothing more for six days, at any boundary.
        for epoch in (5, 7, 8, 12):
            await _advance(session_maker, epoch)
        async with session_maker() as session:
            assert len((await session.scalars(select(GeneratorRound))).all()) == 1
        preview = (await client.get(f"{_ROUNDS_URL}/preview", headers=_ADMIN)).json()
        assert any("the next is due" in b for b in preview["blockers"])

        # Six days on the next is due, still a day before the score lapses.
        async with session_maker() as session, session.begin():
            row = await get_round(session, 1, for_update=True)
            assert row is not None and row.scored_at is not None
            row.scored_at -= timedelta(days=6, minutes=1)
        assert "round 4: committed" in await _advance(session_maker, 13)
        preview = (await client.get(f"{_ROUNDS_URL}/preview", headers=_ADMIN)).json()
        assert not any("single_pass" in b for b in preview["blockers"])

    async def test_paused_interval_back_to_zero_stops_a_running_round(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        await self._gated(app, client, session_maker, monkeypatch)
        await _advance(session_maker, 3)
        await _advance(session_maker, 4)
        await _generate_round(client)
        assert await _lease_job(client) is not None

        await _apply_settings(client, validator_rounds_enabled=True)
        assert await _lease_job(client) is None
        await _advance(session_maker, 8)
        async with session_maker() as session:
            row = await get_round(session, 1)
            assert row is not None and row.status == "void"
            assert await get_round(session, 3) is None

    async def test_paused_round_cost_limit_stops_new_panel_runs(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        import ditto.api_server.generator_paused_rounds as paused_mod

        cost = 0

        async def _cost(_session: AsyncSession, _row: GeneratorRound) -> int:
            return cost

        monkeypatch.setattr(paused_mod, "round_cost_microusd", _cost)
        await self._gated(
            app, client, session_maker, monkeypatch, paused_round_max_cost_usd=2.0
        )
        await _advance(session_maker, 3)
        await _advance(session_maker, 4)
        case_ids = await _generate_round(client)
        cost = 1_999_999
        job = await _lease_job(client)
        assert job is not None
        cost = 2_000_000
        assert await _lease_job(client) is None
        # The run already leased still reports.
        await _report(client, job, case_ids)
        # The limit belongs to rounds under the gate only.
        await self._set_popi_gate(
            session_maker, expected_version=1, enabled=False, mode="hybrid"
        )
        assert await _lease_job(client) is not None

    async def test_paused_round_is_retried_once_after_spending(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        await self._gated(app, client, session_maker, monkeypatch)

        async def statuses() -> dict[int, str]:
            async with session_maker() as session:
                return {
                    row.round_index: row.status
                    for row in await session.scalars(select(GeneratorRound))
                }

        async def run(index: int, *, spend: bool) -> None:
            await _advance(session_maker, 4 * index - 1)
            await _advance(session_maker, 4 * index)
            assert (await statuses())[index] == "generating"
            await _generate_round(client)
            if spend:
                assert await _lease_job(client) is not None
            await _advance(session_maker, 4 * index + 4)
            assert (await statuses())[index] == "void"

        # A void round that leased nothing spent nothing: it does not count.
        await run(1, spend=False)
        await run(3, spend=True)
        await run(5, spend=True)
        before = await statuses()
        for epoch in (25, 28, 32):
            await _advance(session_maker, epoch)
        after = await statuses()
        assert "committed" not in after.values()
        assert set(after) - set(before) <= {7}
        preview = (await client.get(f"{_ROUNDS_URL}/preview", headers=_ADMIN)).json()
        assert any("2 rounds ran panel agents" in b for b in preview["blockers"])

    async def test_paused_interval_must_fit_the_ledger_window(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        _install(app, session_maker)
        for days, status in ((7, 422), (6, 200)):
            current = (await client.get(_SETTINGS_URL, headers=_ADMIN)).json()
            resp = await client.post(
                _SETTINGS_URL,
                headers=_ADMIN,
                json={
                    "expected_revision": current["effective"]["revision"],
                    "settings": _settings(paused_round_interval_days=days),
                    "reason": "one round every few days",
                    "actor": "backroom:test",
                    "confirmation": generator_settings_confirmation(
                        _settings()["mode"]
                    ),
                },
            )
            assert resp.status_code == status, resp.text

    async def test_public_queue_spreads_waits_over_the_interval(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        await self._gated(app, client, session_maker, monkeypatch)
        queue = (await client.get("/api/v1/generator/queue")).json()
        assert queue["rounds_paused_reason"] is None
        assert queue["estimated_rounds_per_day"] == pytest.approx(1 / 6, abs=0.01)
        await _apply_settings(client, validator_rounds_enabled=True)
        queue = (await client.get("/api/v1/generator/queue")).json()
        assert queue["rounds_paused_reason"] == "single_pass_generator_gate_active"
        assert queue["estimated_rounds_per_day"] == 0.0

    async def test_round_cost_sums_only_its_own_grants(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        await self._gated(app, client, session_maker, monkeypatch)
        await _advance(session_maker, 3)
        await _advance(session_maker, 4)
        await _generate_round(client)
        assert await _lease_job(client) is not None
        async with session_maker() as session, session.begin():
            row = await get_round(session, 1)
            assert row is not None
            assert await round_cost_microusd(session, row) == 0
            attempt = (await session.scalars(select(GeneratorRoundAttempt))).one()
            session.add(
                InferenceGrant(
                    grant_id=uuid4(),
                    agent_id=attempt.agent_id,
                    bench_version=row.bench_version,
                    validator_hotkey=attempt.validator_hotkey,
                    slot_id=attempt.slot_id,
                    ticket_deadline=attempt.ticket_deadline,
                    status="active",
                    generation=1,
                    allowed_models=["model"],
                    request_budget=100,
                    token_budget=1000,
                    embedding_model="embedding",
                    embedding_profile="profile",
                    embedding_provider="provider",
                    embedding_dimensions=768,
                    embedding_request_budget=100,
                    embedding_token_budget=1000,
                    cost_microusd=700,
                    embedding_cost_microusd=20,
                    decision_cost_microusd=3,
                    expires_at=attempt.ticket_deadline,
                )
            )
            await session.flush()
            assert await round_cost_microusd(session, row) == 723
            other = GeneratorRound(round_index=99, bench_version=row.bench_version)
            assert await round_cost_microusd(session, other) == 0
            # The oracle's run is outside the limit.
            attempt.kind = "oracle"
            await session.flush()
            assert await round_cost_microusd(session, row) == 0


async def test_single_pass_score_moves_no_seat_until_a_round_measures_it(
    app: FastAPI,
    client: httpx.AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    """Applying single-pass scores (``round_score`` with no round index) leaves
    the seats and the challenger queue exactly as they were."""
    _install(app, session_maker)
    await _apply_settings(client, validator_rounds_enabled=True, counted_columns=2)
    ids = [
        await _seed_generator(
            session_maker, hotkey=f"5GenSeat{i}", owner=f"coldkey:seat{i}", salt=f"s{i}"
        )
        for i in range(4)
    ]

    async def set_score(submission_id: UUID, score: float, index: int | None) -> None:
        async with session_maker() as session, session.begin():
            row = await session.get(GeneratorSubmission, submission_id)
            assert row is not None
            row.round_score, row.round_scored_index = score, index

    async def seats() -> tuple[list[tuple[str, bool]], list[UUID]]:
        async with session_maker() as session:
            selection = await select_round_columns(
                session, (await load_settings(session)).settings
            )
        return (
            [(c["submission_id"], c["counted"]) for c in selection.columns],
            [entry.row.submission_id for entry in selection.queue],
        )

    await set_score(ids[0], 0.4, 7)
    await set_score(ids[1], 0.2, 7)
    before = await seats()
    assert [s for s, counted in before[0] if counted] == [str(ids[0]), str(ids[1])]
    assert set(before[1]) == {ids[2], ids[3]}

    await set_score(ids[2], 0.8, None)
    await set_score(ids[3], 0.7, None)
    assert await seats() == before

    # Once a round measured it, its round score counts.
    await set_score(ids[2], 0.8, 8)
    assert (await seats())[0][0] == (str(ids[2]), True)
