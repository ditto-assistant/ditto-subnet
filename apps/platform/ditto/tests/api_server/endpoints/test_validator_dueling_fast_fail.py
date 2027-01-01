"""Dueling-era leases must fail fast before calling the external generate service.

When no dueling season is open (e.g. a rollout waiting for its shadow season
boundary) or a slice is still pending preparation, ``POST /validator/job`` and
``POST /validator/top5-confirmation-job`` roll back their lease transaction
with 503 + ``Retry-After``. Calling ``lease_dataset_sha`` beforehand holds the
global dispatch advisory lock for 4-7 seconds on every poll and discards the
result on rollback.
"""

from __future__ import annotations

import hashlib
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ditto.api_models.agent_status import AgentStatus
from ditto.api_models.screener import SCREENING_POLICY_VERSION
from ditto.api_server.dependencies import get_dataset_generator
from ditto.api_server.inference_routing import benchmark_model
from ditto.api_server.onchain_seed import derive_validator_seed
from ditto.db.models import (
    Agent,
    BenchmarkDataset,
    BenchmarkRollout,
    BenchmarkRolloutMember,
    DuelingSeason,
    DuelingSlicePreparation,
    InferenceGrant,
    InferenceProviderRoute,
    InferenceRoutingPolicy,
    Score,
    ValidatorHeartbeat,
)
from ditto.tests.api_server.endpoints.test_validator import (
    _ACCEPTING_CAPACITY,
    _AUTH_HEADER,
    _KEYPAIRS,
    _MINER_HOTKEY,
    _SHA256,
    _SLOT_ID,
    _V7_CALIBRATION_MANIFEST,
    _V7_ROUTE_PROFILE,
    _V7_STACK,
    _VALIDATOR_HOTKEY,
    _auto_top5_job_payload,
    _install_chain,
    _install_chain_with_block,
    _install_db,
    _install_storage,
    _job_payload,
    _scorer_capable_capabilities,
    _seed_activated_era,
    _seed_validator_heartbeat,
    _v9_score_overrides,
)
from ditto_screening_protocol.dueling import (
    DuelingColumnAggregate,
    DuelingReport,
)

# Use the same event loop as the asyncpg fixtures under pytest-asyncio auto.
pytestmark = pytest.mark.asyncio

_V16 = 16
_BLOCK_HASH = "0x" + "ab" * 32


def _v16_capabilities(*, now: datetime) -> dict[str, Any]:
    caps: dict[str, Any] = _scorer_capable_capabilities(now=now, versions=(7, 13, _V16))
    scorer = dict(caps["scorer_benchmarks"])
    revision = str(scorer["source_revision"])
    keys = ["DITTOBENCH_DB", "DITTOBENCH_DECISIONS_URL", "DITTOBENCH_MODEL"]
    material = f"scored-runtime-env-v1\n{_V16}\n{revision}\n" + "\n".join(keys)
    scorer["deterministic_v13_datasets"] = True
    scorer["dueling_slice_bench_versions"] = [_V16]
    scorer["v16_scored_runtime_env"] = {
        "bench_version": _V16,
        "scope": "scorer-injected-env-only",
        "source_revision": revision,
        "injected_keys": keys,
        "sha256": hashlib.sha256(material.encode()).hexdigest(),
    }
    caps["scorer_benchmarks"] = scorer
    return caps


def _counting_generator(app: FastAPI) -> MagicMock:
    generator = MagicMock(run_size="full")
    generator.generate = AsyncMock(
        side_effect=lambda seed, *, bench_version: hashlib.sha256(
            f"{bench_version}:{seed}".encode()
        ).hexdigest()
    )
    app.dependency_overrides[get_dataset_generator] = lambda: generator
    return generator


async def _install_v16_inference(
    app: FastAPI, maker: async_sessionmaker[AsyncSession]
) -> None:
    now = datetime.now(UTC)
    model = benchmark_model(_V16)
    async with maker() as session, session.begin():
        session.add(
            InferenceRoutingPolicy(
                model=model,
                enabled=True,
                speed_weight=0.65,
                cost_weight=0.25,
                exploration_weight=0.10,
                exploration_ticket_budget=3,
                min_tool_accuracy=0.55,
                min_composite=0.15,
                min_calibration_samples=20,
                max_error_rate=0.25,
                max_timeout_rate=0.15,
                cooldown_seconds=30,
                ewma_alpha=0.20,
                updated_at=now,
            )
        )
        session.add(
            InferenceProviderRoute(
                model=model,
                provider="openrouter",
                profile_revision=_V7_ROUTE_PROFILE,
                status="healthy",
                calibration_status="eligible",
                calibration_tool_accuracy=0.65,
                calibration_composite=0.20,
                calibration_sample_count=60,
                calibration_manifest_sha256=_V7_CALIBRATION_MANIFEST,
                ewma_error_rate=0,
                ewma_timeout_rate=0,
                sample_count=60,
                selected_ticket_count=0,
                exploration_ticket_count=0,
                discovered_at=now,
                last_observed_at=now,
                updated_at=now,
            )
        )
    app.state.config = replace(
        app.state.config,
        inference_proxy=replace(
            app.state.config.inference_proxy,
            enabled=True,
            openrouter_api_key="test-only",
            allowed_models=(model,),
            routing_mode="adaptive",
        ),
    )


async def _open_v16_season(
    maker: async_sessionmaker[AsyncSession], *, now: datetime
) -> UUID:
    season_id = uuid4()
    async with maker() as session, session.begin():
        session.add(
            DuelingSeason(
                id=season_id,
                bench_version=_V16,
                season_index=1,
                shadow=False,
                status="open",
                commitment="a" * 64,
                secret=b"\x01" * 32,
                anchor_block=100,
                anchor_block_hash=_BLOCK_HASH,
                season_seed="b" * 64,
                columns=[{"column_id": "c0"}],
                committed_at=now,
                opened_at=now,
                rounds_per_season=1,
                closes_at_round=2,
                settings_revision=1,
                commitment_publication="disabled",
            )
        )
    return season_id


async def test_request_job_skips_generate_when_dueling_unavailable(
    app: FastAPI,
    client: httpx.AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    now = datetime.now(UTC)
    _install_db(app, session_maker)
    app.state.session_maker = session_maker
    _install_chain(app)
    _install_storage(app)
    generator = _counting_generator(app)
    await _install_v16_inference(app, session_maker)
    app.state.config = replace(app.state.config, top5_backoff_base=1)
    await _seed_activated_era(
        session_maker, version=_V16, activated_at=now - timedelta(hours=1)
    )
    caps = _v16_capabilities(now=now)
    for kp in _KEYPAIRS:
        await _seed_validator_heartbeat(
            session_maker,
            keypair=kp,
            protocol_version=30,
            capabilities=caps,
            stack=_V7_STACK,
            benchmark_capacity=_ACCEPTING_CAPACITY,
        )

    agent_id = uuid4()
    async with session_maker() as session, session.begin():
        session.add(
            Agent(
                agent_id=agent_id,
                miner_hotkey=_MINER_HOTKEY,
                name="duel-fast-fail",
                sha256=_SHA256,
                status=AgentStatus.EVALUATING,
                created_at=now - timedelta(minutes=5),
                screening_policy_version=SCREENING_POLICY_VERSION,
                screened_image_sha256="1" * 64,
                screened_image_size_bytes=1024,
                screened_image_id="sha256:" + "1" * 64,
                screened_image_ref="registry.example/ditto:v16",
                screened_image_upload_id=uuid4(),
                screened_image_verified_at=now - timedelta(minutes=4),
                dataset_seed=42,
                dataset_sha256="2" * 64,
                dataset_run_size="full",
                dataset_seed_block=1000,
                dataset_seed_block_hash=_BLOCK_HASH,
            )
        )
        await session.flush()
        session.add(
            BenchmarkDataset(
                agent_id=agent_id,
                bench_version=_V16,
                seed=42,
                sha256="2" * 64,
                run_size="full",
                seed_block=1000,
                seed_block_hash=_BLOCK_HASH,
            )
        )

    # 1. No open dueling season: 503 with Retry-After, zero generate calls, zero grants.
    closed = await client.post(
        "/api/v1/validator/job",
        headers=_AUTH_HEADER,
        json=_job_payload(slot_id=_SLOT_ID),
    )
    assert closed.status_code == 503, closed.text
    assert "no dueling season is open for bench v16" in closed.text
    assert closed.headers["Retry-After"] == "60"
    assert generator.generate.await_count == 0
    async with session_maker() as session:
        grant_count = await session.scalar(
            select(func.count()).select_from(InferenceGrant)
        )
    assert grant_count == 0

    # 2. Season open, slice pending: 503 reserves the slice without calling generate.
    season_id = await _open_v16_season(session_maker, now=now)
    pending = await client.post(
        "/api/v1/validator/job",
        headers=_AUTH_HEADER,
        json=_job_payload(slot_id=_SLOT_ID),
    )
    assert pending.status_code == 503, pending.text
    assert "dueling slice preparation pending" in pending.text
    assert generator.generate.await_count == 0
    async with session_maker() as session:
        grant_count = await session.scalar(
            select(func.count()).select_from(InferenceGrant)
        )
        slices = list(await session.scalars(select(DuelingSlicePreparation)))
    assert grant_count == 0
    assert len(slices) == 1
    assert slices[0].season_id == season_id
    assert slices[0].status == "pending"

    # 3. Once the slice is ready: lease succeeds and calls generate exactly once.
    raw_slice = b'{"slice":1}'
    slice_sha = hashlib.sha256(raw_slice).hexdigest()
    async with session_maker() as session, session.begin():
        row = await session.get(DuelingSlicePreparation, slices[0].id)
        assert row is not None
        row.status = "ready"
        row.slice_bytes = raw_slice
        row.slice_sha256 = slice_sha
        row.ready_at = now

    leased = await client.post(
        "/api/v1/validator/job",
        headers=_AUTH_HEADER,
        json=_job_payload(slot_id=_SLOT_ID),
    )
    assert leased.status_code == 200, leased.text
    assert leased.json()["expected_slice_sha256"] == slice_sha
    assert generator.generate.await_count == 1
    async with session_maker() as session:
        grant_count = await session.scalar(
            select(func.count()).select_from(InferenceGrant)
        )
    assert grant_count == 1


async def test_top5_confirmation_skips_generate_when_dueling_or_slot_unavailable(
    app: FastAPI,
    client: httpx.AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from ditto.api_server import crn as crn_mod

    now = datetime.now(UTC)
    # Disable block-anchored CRN gating to exercise the v16 lease path directly.
    monkeypatch.setattr(crn_mod, "CRN_BLOCK_BINDING_MIN_BENCH_VERSION", 99)
    _install_db(app, session_maker)
    app.state.session_maker = session_maker
    _install_chain_with_block(app, block_number=1)
    _install_storage(app)
    generator = _counting_generator(app)
    await _install_v16_inference(app, session_maker)
    app.state.config = replace(app.state.config, top5_backoff_base=1)

    season_id = await _open_v16_season(session_maker, now=now)
    await _seed_activated_era(
        session_maker, version=_V16, activated_at=now - timedelta(hours=2)
    )
    caps = _v16_capabilities(now=now)
    for kp in _KEYPAIRS:
        await _seed_validator_heartbeat(
            session_maker,
            keypair=kp,
            protocol_version=30,
            capabilities=caps,
            stack=_V7_STACK,
            benchmark_capacity=_ACCEPTING_CAPACITY,
        )

    v9_details = _v9_score_overrides()["details"]
    composites = [0.90, 0.88, 0.86, 0.84, 0.82, 0.80]
    async with session_maker() as session, session.begin():
        for rank, composite in enumerate(composites):
            aid = uuid4()
            miner = f"5TopV16Miner{rank}"
            dueling_report = DuelingReport(
                season_id=str(season_id),
                season_index=1,
                slice_sha256="ab" * 32,
                owner_key=miner,
                datagen_raw=composite,
                datagen_gate=1.0,
                column_weight=0.1,
                composite_stderr=0.03,
                columns=[
                    DuelingColumnAggregate(
                        column_id=f"c{i}",
                        owner_key="",
                        n=35,
                        sum=composite * 35,
                        sum_sq=composite * composite * 35,
                    )
                    for i in range(5)
                ],
            ).model_dump(mode="json")
            session.add(
                Agent(
                    agent_id=aid,
                    miner_hotkey=miner,
                    name=f"top5-v16-{rank}",
                    sha256=f"{rank + 10:02d}" * 32,
                    status=AgentStatus.SCORED,
                    created_at=now - timedelta(days=10 - rank),
                    screening_policy_version=SCREENING_POLICY_VERSION,
                    screened_image_sha256="1" * 64,
                    screened_image_size_bytes=1024,
                    screened_image_id="sha256:" + "1" * 64,
                    screened_image_ref="registry.example/ditto:v16",
                    screened_image_upload_id=uuid4(),
                    screened_image_verified_at=now - timedelta(days=10 - rank),
                    dataset_seed=rank + 1,
                    dataset_sha256="2" * 64,
                    dataset_run_size="full",
                )
            )
            await session.flush()
            for idx, kp in enumerate(_KEYPAIRS):
                session.add(
                    Score(
                        agent_id=aid,
                        bench_version=_V16,
                        validator_hotkey=kp.ss58_address,
                        run_id=f"top5-v16-{aid}-{idx}",
                        signature=None,
                        seed=idx,
                        composite=composite,
                        tool_mean=composite,
                        memory_mean=composite,
                        median_ms=100,
                        n=400,
                        dueling_season_id=season_id,
                        dueling=dueling_report,
                        details={
                            **v9_details,
                            "bench_version": _V16,
                            "composite_stderr": 0.03,
                            "dueling": dueling_report,
                        },
                        generated_at=now - timedelta(hours=1),
                    )
                )

    # 1. Pending slice on open season: 503 without calling generate.
    pending = await client.post(
        "/api/v1/validator/top5-confirmation-job",
        headers=_AUTH_HEADER,
        json=_auto_top5_job_payload(_SLOT_ID),
    )
    assert pending.status_code == 503, pending.text
    assert "dueling slice preparation pending" in pending.text
    assert generator.generate.await_count == 0

    # Mark the reserved slice ready.
    raw_slice = b'{"slice":2}'
    slice_sha = hashlib.sha256(raw_slice).hexdigest()
    async with session_maker() as session, session.begin():
        [row] = list(await session.scalars(select(DuelingSlicePreparation)))
        row.status = "ready"
        row.slice_bytes = raw_slice
        row.slice_sha256 = slice_sha
        row.ready_at = now

    # 2. Unhealthy/unavailable slot: 204 without calling generate.
    async with session_maker() as session, session.begin():
        hb = await session.get(ValidatorHeartbeat, _VALIDATOR_HOTKEY)
        assert hb is not None
        hb.benchmark_capacity = {
            "configured_slots": 1,
            "healthy_slots": [],
            "admission": "accepting",
            "active": [],
        }
    no_slot = await client.post(
        "/api/v1/validator/top5-confirmation-job",
        headers=_AUTH_HEADER,
        json=_auto_top5_job_payload(_SLOT_ID),
    )
    assert no_slot.status_code == 204, no_slot.text
    assert generator.generate.await_count == 0

    # 3. Restore healthy slot: 200 and calls generate exactly once.
    async with session_maker() as session, session.begin():
        hb = await session.get(ValidatorHeartbeat, _VALIDATOR_HOTKEY)
        assert hb is not None
        hb.benchmark_capacity = _ACCEPTING_CAPACITY
    leased = await client.post(
        "/api/v1/validator/top5-confirmation-job",
        headers=_AUTH_HEADER,
        json=_auto_top5_job_payload(_SLOT_ID),
    )
    assert leased.status_code == 200, leased.text
    assert leased.json()["expected_slice_sha256"] == slice_sha
    assert generator.generate.await_count == 1


async def _seed_rollout_agent(
    session: AsyncSession,
    *,
    name: str,
    now: datetime,
    block_hash: str = _BLOCK_HASH,
) -> UUID:
    agent_id = uuid4()
    session.add(
        Agent(
            agent_id=agent_id,
            miner_hotkey=_MINER_HOTKEY,
            name=name,
            sha256=_SHA256,
            status=AgentStatus.SCORED,
            created_at=now - timedelta(hours=2),
            screening_policy_version=SCREENING_POLICY_VERSION,
            screened_image_sha256="1" * 64,
            screened_image_size_bytes=1024,
            screened_image_id="sha256:" + "1" * 64,
            screened_image_ref="registry.example/ditto:v16",
            screened_image_upload_id=uuid4(),
            screened_image_verified_at=now - timedelta(hours=2),
            dataset_seed=42,
            dataset_sha256="2" * 64,
            dataset_run_size="full",
            dataset_seed_block=1000,
            dataset_seed_block_hash=block_hash,
        )
    )
    await session.flush()
    session.add(
        BenchmarkDataset(
            agent_id=agent_id,
            bench_version=_V16,
            seed=42,
            sha256="2" * 64,
            run_size="full",
            seed_block=1000,
            seed_block_hash=block_hash,
        )
    )
    return agent_id


async def test_rollout_tail_ready_fallback_does_not_starve_unreserved_priority(
    app: FastAPI,
    client: httpx.AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    """When a priority rollout member's slice is unreserved but a tail member
    already has a ready slice, the first poll immediately dispatches the ready
    tail slice (no head-of-line 503) AND enqueues the priority head at
    ``requested_by="lease_priority"`` so it never starves."""
    now = datetime.now(UTC)
    _install_db(app, session_maker)
    app.state.session_maker = session_maker
    _install_chain(app)
    _install_storage(app)
    generator = _counting_generator(app)
    await _install_v16_inference(app, session_maker)
    await _seed_activated_era(
        session_maker, version=_V16 - 1, activated_at=now - timedelta(days=1)
    )
    caps = _v16_capabilities(now=now)
    for kp in _KEYPAIRS:
        await _seed_validator_heartbeat(
            session_maker,
            keypair=kp,
            protocol_version=30,
            capabilities=caps,
            stack=_V7_STACK,
            benchmark_capacity=_ACCEPTING_CAPACITY,
        )
    season_id = await _open_v16_season(session_maker, now=now)
    raw_slice = b'{"slice":"ready-tail"}'
    slice_sha = hashlib.sha256(raw_slice).hexdigest()

    async with session_maker() as session, session.begin():
        priority_agent = await _seed_rollout_agent(session, name="pos-1-prio", now=now)
        tail_agent = await _seed_rollout_agent(session, name="pos-2-tail", now=now)
        rollout = BenchmarkRollout(
            rollout_id=uuid4(),
            from_version=_V16 - 1,
            desired_version=_V16,
            status="collecting",
            created_at=now - timedelta(minutes=30),
        )
        session.add(rollout)
        await session.flush()
        session.add_all(
            [
                BenchmarkRolloutMember(
                    rollout_id=rollout.rollout_id,
                    agent_id=priority_agent,
                    position=1,
                    frozen_miner_hotkey=_MINER_HOTKEY,
                    frozen_composite=0.55,
                ),
                BenchmarkRolloutMember(
                    rollout_id=rollout.rollout_id,
                    agent_id=tail_agent,
                    position=6,
                    frozen_miner_hotkey=_MINER_HOTKEY,
                    frozen_composite=0.45,
                ),
                DuelingSlicePreparation(
                    id=uuid4(),
                    season_id=season_id,
                    run_seed=derive_validator_seed(
                        _BLOCK_HASH, tail_agent, _VALIDATOR_HOTKEY
                    ),
                    status="ready",
                    slice_bytes=raw_slice,
                    slice_sha256=slice_sha,
                    attempts=1,
                    requested_by="lease",
                    created_at=now - timedelta(minutes=10),
                    ready_at=now - timedelta(minutes=5),
                ),
            ]
        )

    # First poll: dispatches the ready tail slice immediately while queueing
    # the unreserved priority member at lease_priority so it never starves.
    first = await client.post(
        "/api/v1/validator/job",
        headers=_AUTH_HEADER,
        json=_job_payload(slot_id=_SLOT_ID),
    )
    assert first.status_code == 200, first.text
    assert first.json()["agent_id"] == str(tail_agent)
    assert first.json()["expected_slice_sha256"] == slice_sha
    assert generator.generate.await_count == 1
    prio_seed = derive_validator_seed(_BLOCK_HASH, priority_agent, _VALIDATOR_HOTKEY)
    async with session_maker() as session:
        prio_slice = await session.scalar(
            select(DuelingSlicePreparation).where(
                DuelingSlicePreparation.season_id == season_id,
                DuelingSlicePreparation.run_seed == prio_seed,
            )
        )
    assert prio_slice is not None
    assert prio_slice.status == "pending"
    assert prio_slice.requested_by == "lease_priority"


async def _seed_evaluating_v16_agent(
    session: AsyncSession,
    *,
    name: str,
    miner_hotkey: str,
    created_at: datetime,
    block_hash: str = _BLOCK_HASH,
) -> UUID:
    agent_id = uuid4()
    session.add(
        Agent(
            agent_id=agent_id,
            miner_hotkey=miner_hotkey,
            name=name,
            sha256=_SHA256,
            status=AgentStatus.EVALUATING,
            created_at=created_at,
            screening_policy_version=SCREENING_POLICY_VERSION,
            screened_image_sha256="1" * 64,
            screened_image_size_bytes=1024,
            screened_image_id="sha256:" + "1" * 64,
            screened_image_ref="registry.example/ditto:v16",
            screened_image_upload_id=uuid4(),
            screened_image_verified_at=created_at,
            dataset_seed=42,
            dataset_sha256="2" * 64,
            dataset_run_size="full",
            dataset_seed_block=1000,
            dataset_seed_block_hash=block_hash,
        )
    )
    await session.flush()
    session.add(
        BenchmarkDataset(
            agent_id=agent_id,
            bench_version=_V16,
            seed=42,
            sha256="2" * 64,
            run_size="full",
            seed_block=1000,
            seed_block_hash=block_hash,
        )
    )
    return agent_id


async def test_active_queue_dispatches_ready_slice_when_head_slice_already_pending(
    app: FastAPI,
    client: httpx.AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    """In the active v16+ queue, when the canonical head is unreserved but
    another eligible candidate already has a ready slice, Poll 1 immediately
    dispatches the ready candidate (zero HOL 503) AND enqueues the skipped head
    at ``requested_by="lease"`` so it preempts speculative ``prewarm`` work."""
    now = datetime.now(UTC)
    _install_db(app, session_maker)
    app.state.session_maker = session_maker
    _install_chain(app)
    _install_storage(app)
    generator = _counting_generator(app)
    await _install_v16_inference(app, session_maker)
    await _seed_activated_era(
        session_maker, version=_V16, activated_at=now - timedelta(hours=1)
    )
    caps = _v16_capabilities(now=now)
    for kp in _KEYPAIRS:
        await _seed_validator_heartbeat(
            session_maker,
            keypair=kp,
            protocol_version=30,
            capabilities=caps,
            stack=_V7_STACK,
            benchmark_capacity=_ACCEPTING_CAPACITY,
        )
    season_id = await _open_v16_season(session_maker, now=now)
    raw_slice = b'{"slice":"active-queue-ready"}'
    slice_sha = hashlib.sha256(raw_slice).hexdigest()

    async with session_maker() as session, session.begin():
        head_agent = await _seed_evaluating_v16_agent(
            session,
            name="head-unreserved",
            miner_hotkey="5HeadMiner11111111111111111111111111111111111111",
            created_at=now - timedelta(minutes=20),
        )
        ready_agent = await _seed_evaluating_v16_agent(
            session,
            name="second-ready",
            miner_hotkey="5ReadyMiner2222222222222222222222222222222222222",
            created_at=now - timedelta(minutes=10),
        )
        session.add(
            DuelingSlicePreparation(
                id=uuid4(),
                season_id=season_id,
                run_seed=derive_validator_seed(
                    _BLOCK_HASH, ready_agent, _VALIDATOR_HOTKEY
                ),
                status="ready",
                slice_bytes=raw_slice,
                slice_sha256=slice_sha,
                attempts=1,
                requested_by="lease",
                created_at=now - timedelta(minutes=5),
                ready_at=now - timedelta(minutes=1),
            )
        )

    # Poll 1: dispatches ready_agent immediately AND enqueues head_agent at lease.
    first = await client.post(
        "/api/v1/validator/job",
        headers=_AUTH_HEADER,
        json=_job_payload(slot_id=_SLOT_ID),
    )
    assert first.status_code == 200, first.text
    assert first.json()["agent_id"] == str(ready_agent)
    assert first.json()["expected_slice_sha256"] == slice_sha
    assert generator.generate.await_count == 1
    head_seed = derive_validator_seed(_BLOCK_HASH, head_agent, _VALIDATOR_HOTKEY)
    async with session_maker() as session:
        head_slice = await session.scalar(
            select(DuelingSlicePreparation).where(
                DuelingSlicePreparation.season_id == season_id,
                DuelingSlicePreparation.run_seed == head_seed,
            )
        )
    assert head_slice is not None
    assert head_slice.status == "pending"
    assert head_slice.requested_by == "lease"


async def test_active_queue_promotes_prewarm_head_and_dispatches_ready_slice(
    app: FastAPI,
    client: httpx.AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    """A pending ``prewarm`` head must be promoted to ``requested_by="lease"``
    even when the poll immediately dispatches a downstream ready-slice agent."""
    now = datetime.now(UTC)
    _install_db(app, session_maker)
    app.state.session_maker = session_maker
    _install_chain(app)
    _install_storage(app)
    generator = _counting_generator(app)
    await _install_v16_inference(app, session_maker)
    await _seed_activated_era(
        session_maker, version=_V16, activated_at=now - timedelta(hours=1)
    )
    caps = _v16_capabilities(now=now)
    for kp in _KEYPAIRS:
        await _seed_validator_heartbeat(
            session_maker,
            keypair=kp,
            protocol_version=30,
            capabilities=caps,
            stack=_V7_STACK,
            benchmark_capacity=_ACCEPTING_CAPACITY,
        )
    season_id = await _open_v16_season(session_maker, now=now)
    raw_slice = b'{"slice":"ready-behind-prewarm"}'
    slice_sha = hashlib.sha256(raw_slice).hexdigest()

    async with session_maker() as session, session.begin():
        head_agent = await _seed_evaluating_v16_agent(
            session,
            name="head-prewarm",
            miner_hotkey="5PrewarmHead111111111111111111111111111111111111",
            created_at=now - timedelta(minutes=20),
        )
        ready_agent = await _seed_evaluating_v16_agent(
            session,
            name="second-ready",
            miner_hotkey="5ReadySecond222222222222222222222222222222222222",
            created_at=now - timedelta(minutes=10),
        )
        head_seed = derive_validator_seed(_BLOCK_HASH, head_agent, _VALIDATOR_HOTKEY)
        session.add_all(
            [
                DuelingSlicePreparation(
                    id=uuid4(),
                    season_id=season_id,
                    run_seed=head_seed,
                    status="pending",
                    attempts=0,
                    requested_by="prewarm",
                    created_at=now - timedelta(minutes=15),
                ),
                DuelingSlicePreparation(
                    id=uuid4(),
                    season_id=season_id,
                    run_seed=derive_validator_seed(
                        _BLOCK_HASH, ready_agent, _VALIDATOR_HOTKEY
                    ),
                    status="ready",
                    slice_bytes=raw_slice,
                    slice_sha256=slice_sha,
                    attempts=1,
                    requested_by="prewarm",
                    created_at=now - timedelta(minutes=5),
                    ready_at=now - timedelta(minutes=1),
                ),
            ]
        )

    resp = await client.post(
        "/api/v1/validator/job",
        headers=_AUTH_HEADER,
        json=_job_payload(slot_id=_SLOT_ID),
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["agent_id"] == str(ready_agent)
    assert generator.generate.await_count == 1
    async with session_maker() as session:
        head_slice = await session.scalar(
            select(DuelingSlicePreparation).where(
                DuelingSlicePreparation.season_id == season_id,
                DuelingSlicePreparation.run_seed == head_seed,
            )
        )
    assert head_slice is not None
    assert head_slice.status == "pending"
    assert head_slice.requested_by == "lease"


async def test_active_queue_failed_head_still_fails_fast_300s(
    app: FastAPI,
    client: httpx.AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    """A ``failed`` head slice must keep its fail-fast 503 Retry-After: 300
    operator-review refusal rather than silently skipping past a broken slice."""
    now = datetime.now(UTC)
    _install_db(app, session_maker)
    app.state.session_maker = session_maker
    _install_chain(app)
    _install_storage(app)
    generator = _counting_generator(app)
    await _install_v16_inference(app, session_maker)
    await _seed_activated_era(
        session_maker, version=_V16, activated_at=now - timedelta(hours=1)
    )
    caps = _v16_capabilities(now=now)
    for kp in _KEYPAIRS:
        await _seed_validator_heartbeat(
            session_maker,
            keypair=kp,
            protocol_version=30,
            capabilities=caps,
            stack=_V7_STACK,
            benchmark_capacity=_ACCEPTING_CAPACITY,
        )
    season_id = await _open_v16_season(session_maker, now=now)
    raw_slice = b'{"slice":"ready-behind-failed"}'
    slice_sha = hashlib.sha256(raw_slice).hexdigest()

    async with session_maker() as session, session.begin():
        head_agent = await _seed_evaluating_v16_agent(
            session,
            name="head-failed",
            miner_hotkey="5FailedHead1111111111111111111111111111111111111",
            created_at=now - timedelta(minutes=20),
        )
        ready_agent = await _seed_evaluating_v16_agent(
            session,
            name="second-ready",
            miner_hotkey="5ReadyAfterFail222222222222222222222222222222222",
            created_at=now - timedelta(minutes=10),
        )
        session.add_all(
            [
                DuelingSlicePreparation(
                    id=uuid4(),
                    season_id=season_id,
                    run_seed=derive_validator_seed(
                        _BLOCK_HASH, head_agent, _VALIDATOR_HOTKEY
                    ),
                    status="failed",
                    attempts=3,
                    requested_by="lease",
                    created_at=now - timedelta(minutes=15),
                ),
                DuelingSlicePreparation(
                    id=uuid4(),
                    season_id=season_id,
                    run_seed=derive_validator_seed(
                        _BLOCK_HASH, ready_agent, _VALIDATOR_HOTKEY
                    ),
                    status="ready",
                    slice_bytes=raw_slice,
                    slice_sha256=slice_sha,
                    attempts=1,
                    requested_by="lease",
                    created_at=now - timedelta(minutes=5),
                    ready_at=now - timedelta(minutes=1),
                ),
            ]
        )

    resp = await client.post(
        "/api/v1/validator/job",
        headers=_AUTH_HEADER,
        json=_job_payload(slot_id=_SLOT_ID),
    )
    assert resp.status_code == 503, resp.text
    assert resp.headers.get("Retry-After") == "300"
    assert "operator review required" in resp.text
    assert generator.generate.await_count == 0


async def test_active_queue_returns_503_and_promotes_head_when_no_ready_slice_exists(
    app: FastAPI,
    client: httpx.AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    """When no eligible candidate has a ready slice, /validator/job returns
    503 Retry-After: 15 and promotes the canonical head from prewarm to lease."""
    now = datetime.now(UTC)
    _install_db(app, session_maker)
    app.state.session_maker = session_maker
    _install_chain(app)
    _install_storage(app)
    generator = _counting_generator(app)
    await _install_v16_inference(app, session_maker)
    await _seed_activated_era(
        session_maker, version=_V16, activated_at=now - timedelta(hours=1)
    )
    caps = _v16_capabilities(now=now)
    for kp in _KEYPAIRS:
        await _seed_validator_heartbeat(
            session_maker,
            keypair=kp,
            protocol_version=30,
            capabilities=caps,
            stack=_V7_STACK,
            benchmark_capacity=_ACCEPTING_CAPACITY,
        )
    season_id = await _open_v16_season(session_maker, now=now)

    async with session_maker() as session, session.begin():
        head_agent = await _seed_evaluating_v16_agent(
            session,
            name="head-only-pending",
            miner_hotkey="5OnlyPending111111111111111111111111111111111111",
            created_at=now - timedelta(minutes=20),
        )
        await _seed_evaluating_v16_agent(
            session,
            name="second-unreserved",
            miner_hotkey="5AlsoUnres22222222222222222222222222222222222222",
            created_at=now - timedelta(minutes=10),
        )
        head_seed = derive_validator_seed(_BLOCK_HASH, head_agent, _VALIDATOR_HOTKEY)
        session.add(
            DuelingSlicePreparation(
                id=uuid4(),
                season_id=season_id,
                run_seed=head_seed,
                status="pending",
                attempts=0,
                requested_by="prewarm",
                created_at=now - timedelta(minutes=15),
            )
        )

    resp = await client.post(
        "/api/v1/validator/job",
        headers=_AUTH_HEADER,
        json=_job_payload(slot_id=_SLOT_ID),
    )
    assert resp.status_code == 503, resp.text
    assert resp.headers.get("Retry-After") == "15"
    assert "dueling slice preparation pending" in resp.text
    assert generator.generate.await_count == 0
    async with session_maker() as session:
        head_slice = await session.scalar(
            select(DuelingSlicePreparation).where(
                DuelingSlicePreparation.season_id == season_id,
                DuelingSlicePreparation.run_seed == head_seed,
            )
        )
    assert head_slice is not None
    assert head_slice.status == "pending"
    assert head_slice.requested_by == "lease"


@pytest.mark.asyncio
async def test_pending_rotation_retest_promotes_slice_and_falls_through_to_ready_agent(
    app: FastAPI,
    client: httpx.AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    """A queued dueling-rotation re-test whose slice is pending must reserve and
    promote that slice with priority, roll back its savepoint cleanly, and fall
    through to a ready-slice ordinary agent instead of stalling all validator
    slots on 503."""
    from ditto.api_models.agent_status import AgentStatus
    from ditto.api_models.ticket_status import TicketPurpose, TicketStatus
    from ditto.db.models import Score, ValidatorTicket
    from ditto.db.queries.audit import EVENT_SCORE_RETEST_QUEUED, append_audit_entry
    from ditto.db.queries.score_retests import DUELING_ROTATION_RETEST_BASIS

    now = datetime.now(UTC)
    _install_db(app, session_maker)
    app.state.session_maker = session_maker
    _install_chain(app)
    _install_storage(app)
    generator = _counting_generator(app)
    await _install_v16_inference(app, session_maker)
    await _seed_activated_era(
        session_maker, version=_V16, activated_at=now - timedelta(hours=2)
    )
    caps = _v16_capabilities(now=now)
    for kp in _KEYPAIRS:
        await _seed_validator_heartbeat(
            session_maker,
            keypair=kp,
            protocol_version=30,
            capabilities=caps,
            stack=_V7_STACK,
            benchmark_capacity=_ACCEPTING_CAPACITY,
        )
    season_id = await _open_v16_season(session_maker, now=now)
    raw_slice = b'{"slice":"ordinary-ready"}'
    slice_sha = hashlib.sha256(raw_slice).hexdigest()

    async with session_maker() as session, session.begin():
        rot_agent = await _seed_evaluating_v16_agent(
            session,
            name="rotation-catchup",
            miner_hotkey="5RotMiner111111111111111111111111111111111111111",
            created_at=now - timedelta(hours=1),
        )
        rot_row = await session.get(Agent, rot_agent)
        assert rot_row is not None
        rot_row.status = AgentStatus.SCORED
        rot_seed = derive_validator_seed(_BLOCK_HASH, rot_agent, _VALIDATOR_HOTKEY)
        session.add(
            ValidatorTicket(
                agent_id=rot_agent,
                validator_hotkey=_VALIDATOR_HOTKEY,
                slot_id=_SLOT_ID,
                bench_version=_V16,
                status=TicketStatus.SCORED,
                purpose=TicketPurpose.CANONICAL_QUORUM,
                purpose_revision=1,
                issued_at=now - timedelta(hours=1),
                deadline=now - timedelta(minutes=30),
                seed=rot_seed,
                seed_block=100,
                seed_block_hash=_BLOCK_HASH,
                dataset_sha256="b" * 64,
                dueling_season_id=uuid4(),
                slice_sha256="c" * 64,
            )
        )
        session.add(
            Score(
                agent_id=rot_agent,
                validator_hotkey=_VALIDATOR_HOTKEY,
                bench_version=_V16,
                run_id="run-prev",
                composite=0.75,
                memory_mean=0.75,
                tool_mean=0.75,
                median_ms=100,
                n=100,
                seed=rot_seed,
                signature="0x" + "00" * 64,
                dueling_season_id=uuid4(),
                generated_at=now - timedelta(minutes=45),
            )
        )
        await append_audit_entry(
            session,
            agent_id=rot_agent,
            validator_hotkey=_VALIDATOR_HOTKEY,
            event=EVENT_SCORE_RETEST_QUEUED,
            payload={
                "request_id": str(uuid4()),
                "basis": DUELING_ROTATION_RETEST_BASIS,
                "bench_version": _V16,
                "run_id": "run-prev",
                "dueling_season_id": str(season_id),
                "actor": "platform:dueling-season-catchup",
                "reason": "catchup",
            },
            recorded_at=now - timedelta(minutes=5),
        )
        ready_agent = await _seed_evaluating_v16_agent(
            session,
            name="ordinary-ready",
            miner_hotkey="5ReadyMiner3333333333333333333333333333333333333",
            created_at=now - timedelta(minutes=10),
        )
        session.add(
            DuelingSlicePreparation(
                id=uuid4(),
                season_id=season_id,
                run_seed=derive_validator_seed(
                    _BLOCK_HASH, ready_agent, _VALIDATOR_HOTKEY
                ),
                status="ready",
                slice_bytes=raw_slice,
                slice_sha256=slice_sha,
                attempts=1,
                requested_by="prewarm",
                created_at=now - timedelta(minutes=5),
                ready_at=now - timedelta(minutes=1),
            )
        )

    resp = await client.post(
        "/api/v1/validator/job",
        headers=_AUTH_HEADER,
        json=_job_payload(slot_id=_SLOT_ID),
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["agent_id"] == str(ready_agent)
    assert resp.json()["expected_slice_sha256"] == slice_sha
    assert generator.generate.await_count == 1

    async with session_maker() as session:
        rot_slice = await session.scalar(
            select(DuelingSlicePreparation).where(
                DuelingSlicePreparation.season_id == season_id,
                DuelingSlicePreparation.run_seed == rot_seed,
            )
        )
        rot_ticket = await session.get(
            ValidatorTicket, (rot_agent, _V16, _VALIDATOR_HOTKEY)
        )
    assert rot_slice is not None
    assert rot_slice.status == "pending"
    assert rot_slice.requested_by == "lease_priority"
    assert rot_ticket is not None and rot_ticket.status == TicketStatus.SCORED

    # Mark ready_agent's ticket scored so slot-0 is free again. Poll 2 must
    # pre-skip rot_agent (already pending+lease_priority) without entering a
    # savepoint and return 503 cleanly when no other ready ordinary slice exists.
    async with session_maker() as session, session.begin():
        ready_ticket = await session.get(
            ValidatorTicket, (ready_agent, _V16, _VALIDATOR_HOTKEY)
        )
        assert ready_ticket is not None
        ready_ticket.status = TicketStatus.SCORED
    second = await client.post(
        "/api/v1/validator/job",
        headers=_AUTH_HEADER,
        json=_job_payload(slot_id=_SLOT_ID),
    )
    assert second.status_code == 503, second.text
    assert "pending" in second.text
    async with session_maker() as session:
        rot_ticket_after = await session.get(
            ValidatorTicket, (rot_agent, _V16, _VALIDATOR_HOTKEY)
        )
    assert rot_ticket_after is not None
    assert rot_ticket_after.status == TicketStatus.SCORED


@pytest.mark.asyncio
async def test_season_duel_rotation_partial_ready_and_deduped_pending_resolution(
    app: FastAPI,
    client: httpx.AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When a season has pinned shared duel seeds with mixed states (unpromoted
    pending, leased, ready):
    - _pre_skip_promoted_pending_rotation_agents skips ONLY agents whose
      assigned duel seed is already leased or pending+season_duel;
    - multiple queued agents mapped to the same unpromoted pending duel seed
      invoke resolve_dueling_slice ONCE per poll (promoting it to season_duel)
      and defer subsequent agents on that seed via deferred_pending_seeds;
    - an agent mapped to a ready duel seed is still served immediately;
    - on the next poll, all remaining agents on promoted-pending/leased duel
      seeds are pre-skipped with zero resolve_dueling_slice calls."""
    import ditto.api_server.endpoints.validator as validator_ep
    from ditto.api_models.continual_retest_settings import (
        CROWN_DUEL_PROTOCOL,
        ContinualRetestSettings,
    )
    from ditto.api_models.ticket_status import TicketPurpose, TicketStatus
    from ditto.api_server.rotation_duel_seeds import rotation_seed_index
    from ditto.api_server.season_duel import season_duel_seeds
    from ditto.db.models import ConfirmationSeedAnchor, ValidatorTicket
    from ditto.db.queries.audit import EVENT_SCORE_RETEST_QUEUED, append_audit_entry
    from ditto.db.queries.continual_retest_settings import (
        GLOBAL_SCOPE,
        insert_continual_retest_settings_revision,
    )
    from ditto.db.queries.score_retests import DUELING_ROTATION_RETEST_BASIS

    now = datetime.now(UTC)
    _install_db(app, session_maker)
    app.state.session_maker = session_maker
    _install_chain(app)
    _install_storage(app)
    generator = _counting_generator(app)
    await _install_v16_inference(app, session_maker)
    await _seed_activated_era(
        session_maker, version=_V16, activated_at=now - timedelta(hours=2)
    )
    caps = _v16_capabilities(now=now)
    for kp in _KEYPAIRS:
        await _seed_validator_heartbeat(
            session_maker,
            keypair=kp,
            protocol_version=CROWN_DUEL_PROTOCOL,
            capabilities=caps,
            stack=_V7_STACK,
            benchmark_capacity=_ACCEPTING_CAPACITY,
        )
    season_id = await _open_v16_season(session_maker, now=now)
    anchor_hash = "0x" + "5e" * 32
    raw_slice = b'{"slice":"season-duel-ready"}'
    slice_sha = hashlib.sha256(raw_slice).hexdigest()

    # Construct scorer hotkey sets that place _VALIDATOR_HOTKEY at rank 0, 1, 2.
    low_a = "1LowScorerA1111111111111111111111111111111111111"
    low_b = "1LowScorerB2222222222222222222222222222222222222"
    high_a = "zHighScorerA111111111111111111111111111111111111"
    high_b = "zHighScorerB222222222222222222222222222222222222"
    rank0_scorers = (_VALIDATOR_HOTKEY, high_a, high_b)
    rank1_scorers = (low_a, _VALIDATOR_HOTKEY, high_a)
    rank2_scorers = (low_a, low_b, _VALIDATOR_HOTKEY)
    assert rotation_seed_index(_VALIDATOR_HOTKEY, rank0_scorers, 3) == 0
    assert rotation_seed_index(_VALIDATOR_HOTKEY, rank1_scorers, 3) == 1
    assert rotation_seed_index(_VALIDATOR_HOTKEY, rank2_scorers, 3) == 2

    retest_cfg = ContinualRetestSettings(
        retest_mode="season_duel",
        season_duel_rotation_seeds=True,
        season_duel_seeds=3,
    )
    async with session_maker() as session, session.begin():
        await insert_continual_retest_settings_revision(
            session,
            parent_revision=0,
            scope=GLOBAL_SCOPE,
            settings=retest_cfg.model_dump(mode="json"),
            checksum="d" * 64,
            reason="season duel rotation test",
            actor="test",
        )

        # Queue 4 rotation agents in deterministic order:
        # agent_a & agent_b -> duel_seeds[0] (pending+prewarm, unpromoted)
        # agent_c           -> duel_seeds[1] (leased)
        # agent_d           -> duel_seeds[2] (ready)
        agent_ids: list[UUID] = []
        specs = [
            (
                "rot-a",
                "5RotDuelA111111111111111111111111111111111111111",
                rank0_scorers,
            ),
            (
                "rot-b",
                "5RotDuelB222222222222222222222222222222222222222",
                rank0_scorers,
            ),
            (
                "rot-c",
                "5RotDuelC333333333333333333333333333333333333333",
                rank1_scorers,
            ),
            (
                "rot-d",
                "5RotDuelD444444444444444444444444444444444444444",
                rank2_scorers,
            ),
        ]
        for idx, (name, miner_hotkey, scorers) in enumerate(specs):
            aid = await _seed_evaluating_v16_agent(
                session,
                name=name,
                miner_hotkey=miner_hotkey,
                created_at=now - timedelta(hours=2, minutes=-idx),
            )
            agent_ids.append(aid)
            row = await session.get(Agent, aid)
            assert row is not None
            row.status = AgentStatus.SCORED
            prev_seed = derive_validator_seed(_BLOCK_HASH, aid, _VALIDATOR_HOTKEY)
            session.add(
                ValidatorTicket(
                    agent_id=aid,
                    validator_hotkey=_VALIDATOR_HOTKEY,
                    slot_id=_SLOT_ID,
                    bench_version=_V16,
                    status=TicketStatus.SCORED,
                    purpose=TicketPurpose.CANONICAL_QUORUM,
                    purpose_revision=1,
                    issued_at=now - timedelta(hours=1),
                    deadline=now - timedelta(minutes=30),
                    seed=prev_seed,
                    seed_block=100,
                    seed_block_hash=_BLOCK_HASH,
                    dataset_sha256="b" * 64,
                    dueling_season_id=uuid4(),
                    slice_sha256="c" * 64,
                )
            )
            for s_idx, scorer_hk in enumerate(scorers):
                session.add(
                    Score(
                        agent_id=aid,
                        validator_hotkey=scorer_hk,
                        bench_version=_V16,
                        run_id=(
                            f"run-prev-{idx}"
                            if scorer_hk == _VALIDATOR_HOTKEY
                            else f"run-prev-{idx}-{s_idx}"
                        ),
                        composite=0.75,
                        memory_mean=0.75,
                        tool_mean=0.75,
                        median_ms=100,
                        n=100,
                        seed=prev_seed + s_idx,
                        signature="0x" + "00" * 64,
                        dueling_season_id=uuid4(),
                        generated_at=now - timedelta(minutes=45),
                    )
                )
            await append_audit_entry(
                session,
                agent_id=aid,
                validator_hotkey=_VALIDATOR_HOTKEY,
                event=EVENT_SCORE_RETEST_QUEUED,
                payload={
                    "request_id": str(uuid4()),
                    "basis": DUELING_ROTATION_RETEST_BASIS,
                    "bench_version": _V16,
                    "run_id": f"run-prev-{idx}",
                    "dueling_season_id": str(season_id),
                    "actor": "platform:dueling-season",
                    "reason": "season open",
                },
                recorded_at=now - timedelta(minutes=10 - idx),
            )

        champion_id = agent_ids[0]
        duel_seeds = [
            int(s)
            for s in season_duel_seeds(
                champion_id,
                version=_V16,
                count=3,
                block_hash=anchor_hash,
                allow_fresh_seeds=True,
            )
        ]
        session.add(
            ConfirmationSeedAnchor(
                champion_agent_id=champion_id,
                bench_version=_V16,
                season_key=season_id,
                ready_block=190,
                anchor_block=200,
                anchor_block_hash=anchor_hash,
                pinned_at=now - timedelta(minutes=10),
            )
        )

        session.add_all(
            [
                DuelingSlicePreparation(
                    id=uuid4(),
                    season_id=season_id,
                    run_seed=duel_seeds[0],
                    status="pending",
                    attempts=0,
                    requested_by="prewarm",
                    created_at=now - timedelta(minutes=5),
                ),
                DuelingSlicePreparation(
                    id=uuid4(),
                    season_id=season_id,
                    run_seed=duel_seeds[1],
                    status="leased",
                    lease_id=uuid4(),
                    lease_expires_at=now + timedelta(minutes=10),
                    attempts=1,
                    requested_by="season_duel",
                    created_at=now - timedelta(minutes=5),
                    first_leased_at=now - timedelta(minutes=1),
                ),
                DuelingSlicePreparation(
                    id=uuid4(),
                    season_id=season_id,
                    run_seed=duel_seeds[2],
                    status="ready",
                    slice_bytes=raw_slice,
                    slice_sha256=slice_sha,
                    attempts=1,
                    requested_by="season_duel",
                    created_at=now - timedelta(minutes=5),
                    ready_at=now - timedelta(minutes=1),
                ),
            ]
        )

    app.state.continual_retest_settings.invalidate()
    agent_a, agent_b, agent_c, agent_d = agent_ids

    # Direct check of _pre_skip_promoted_pending_rotation_agents before Poll 1:
    # only agent_c (duel_seeds[1] leased) is skipped; agent_a/b (unpromoted
    # prewarm) and agent_d (ready) are NOT skipped.
    async with session_maker() as session:
        hb = await session.get(ValidatorHeartbeat, _VALIDATOR_HOTKEY)
        pre_skipped_1 = await validator_ep._pre_skip_promoted_pending_rotation_agents(
            session,
            validator_hotkey=_VALIDATOR_HOTKEY,
            heartbeat=hb,
            bench_version=_V16,
            settings=retest_cfg,
        )
    assert pre_skipped_1 == [agent_c]

    resolve_calls: list[tuple[int, bool]] = []
    real_resolve = validator_ep.resolve_dueling_slice

    async def _spied_resolve(*args: Any, **kwargs: Any) -> Any:
        resolve_calls.append((int(kwargs["run_seed"]), bool(kwargs.get("season_duel"))))
        return await real_resolve(*args, **kwargs)

    monkeypatch.setattr(validator_ep, "resolve_dueling_slice", _spied_resolve)

    # Poll 1: agent_a promotes duel_seeds[0] to season_duel (1 resolve call),
    # agent_b hits deferred_pending_seeds (0 extra resolve calls!), agent_c was
    # pre-skipped (0 resolve calls), and agent_d is leased with duel_seeds[2]!
    first = await client.post(
        "/api/v1/validator/job",
        headers=_AUTH_HEADER,
        json=_job_payload(slot_id=_SLOT_ID),
    )
    assert first.status_code == 200, first.text
    body = first.json()
    assert body["agent_id"] == str(agent_d)
    assert body["seed"] == duel_seeds[2]
    assert body["seed_scope"] == "season"
    assert body["expected_slice_sha256"] == slice_sha
    assert generator.generate.await_count == 1
    assert resolve_calls == [(duel_seeds[0], True), (duel_seeds[2], True)]

    async with session_maker() as session:
        seed0_row = await session.scalar(
            select(DuelingSlicePreparation).where(
                DuelingSlicePreparation.season_id == season_id,
                DuelingSlicePreparation.run_seed == duel_seeds[0],
            )
        )
        assert seed0_row is not None
        assert seed0_row.status == "pending"
        assert seed0_row.requested_by == "season_duel"
        for skipped_aid in (agent_a, agent_b, agent_c):
            t = await session.get(
                ValidatorTicket, (skipped_aid, _V16, _VALIDATOR_HOTKEY)
            )
            assert t is not None and t.status == TicketStatus.SCORED

    # Finish agent_d's ticket so only agent_a, agent_b, agent_c remain queued.
    async with session_maker() as session, session.begin():
        t_d = await session.get(ValidatorTicket, (agent_d, _V16, _VALIDATOR_HOTKEY))
        assert t_d is not None
        t_d.status = TicketStatus.SCORED

    # Poll 2: duel_seeds[0] is now pending+season_duel and duel_seeds[1] is
    # leased, so ALL 3 remaining agents are pre-skipped with ZERO resolve calls!
    resolve_calls.clear()
    second = await client.post(
        "/api/v1/validator/job",
        headers=_AUTH_HEADER,
        json=_job_payload(slot_id=_SLOT_ID),
    )
    assert second.status_code == 503, second.text
    assert "pending" in second.text
    assert resolve_calls == []


@pytest.mark.asyncio
async def test_deferred_pending_rotation_slices_keyed_by_season_and_seed(
    app: FastAPI,
    client: httpx.AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Deferred pending rotation slices must be keyed by season as well as seed
    so a pending slice in one season does not suppress a candidate in another
    season that shares the same run_seed."""
    import base64

    from fastapi import HTTPException

    import ditto.api_server.endpoints.validator as validator_ep
    from ditto.api_models.agent_status import AgentStatus
    from ditto.api_models.ticket_status import TicketPurpose, TicketStatus
    from ditto.db.models import Score, ValidatorTicket
    from ditto.db.queries.audit import EVENT_SCORE_RETEST_QUEUED, append_audit_entry
    from ditto.db.queries.score_retests import DUELING_ROTATION_RETEST_BASIS

    now = datetime.now(UTC)
    _install_db(app, session_maker)
    app.state.session_maker = session_maker
    _install_chain(app)
    _install_storage(app)
    _counting_generator(app)
    await _install_v16_inference(app, session_maker)
    await _seed_activated_era(
        session_maker, version=_V16, activated_at=now - timedelta(hours=2)
    )
    caps = _v16_capabilities(now=now)
    for kp in _KEYPAIRS:
        await _seed_validator_heartbeat(
            session_maker,
            keypair=kp,
            protocol_version=30,
            capabilities=caps,
            stack=_V7_STACK,
            benchmark_capacity=_ACCEPTING_CAPACITY,
        )
    season_id = await _open_v16_season(session_maker, now=now)
    other_season_id = uuid4()
    raw_slice = b'{"slice":"season-b-ready"}'
    slice_sha = hashlib.sha256(raw_slice).hexdigest()

    async with session_maker() as session, session.begin():
        agent_a = await _seed_evaluating_v16_agent(
            session,
            name="rot-season-a",
            miner_hotkey="5RotSeasonA1111111111111111111111111111111111111",
            created_at=now - timedelta(hours=2),
        )
        agent_b = await _seed_evaluating_v16_agent(
            session,
            name="rot-season-b",
            miner_hotkey="5RotSeasonB2222222222222222222222222222222222222",
            created_at=now - timedelta(hours=1, minutes=50),
        )
        for idx, (aid, pinned_season) in enumerate(
            ((agent_a, other_season_id), (agent_b, season_id))
        ):
            row = await session.get(Agent, aid)
            assert row is not None
            row.status = AgentStatus.SCORED
            canon_seed = derive_validator_seed(_BLOCK_HASH, aid, _VALIDATOR_HOTKEY)
            session.add(
                ValidatorTicket(
                    agent_id=aid,
                    validator_hotkey=_VALIDATOR_HOTKEY,
                    slot_id=_SLOT_ID,
                    bench_version=_V16,
                    status=TicketStatus.SCORED,
                    purpose=TicketPurpose.CANONICAL_QUORUM,
                    purpose_revision=1,
                    issued_at=now - timedelta(hours=1),
                    deadline=now - timedelta(minutes=30),
                    seed=canon_seed,
                    seed_block=100,
                    seed_block_hash=_BLOCK_HASH,
                    dataset_sha256="b" * 64,
                    dueling_season_id=uuid4(),
                    slice_sha256="c" * 64,
                )
            )
            session.add(
                Score(
                    agent_id=aid,
                    validator_hotkey=_VALIDATOR_HOTKEY,
                    bench_version=_V16,
                    run_id=f"run-season-key-{idx}",
                    composite=0.75,
                    memory_mean=0.75,
                    tool_mean=0.75,
                    median_ms=100,
                    n=100,
                    seed=canon_seed,
                    signature="0x" + "00" * 64,
                    dueling_season_id=uuid4(),
                    generated_at=now - timedelta(minutes=45),
                )
            )
            await append_audit_entry(
                session,
                agent_id=aid,
                validator_hotkey=_VALIDATOR_HOTKEY,
                event=EVENT_SCORE_RETEST_QUEUED,
                payload={
                    "request_id": str(uuid4()),
                    "basis": DUELING_ROTATION_RETEST_BASIS,
                    "bench_version": _V16,
                    "run_id": f"run-season-key-{idx}",
                    "dueling_season_id": str(season_id),
                    "actor": "platform:dueling-season",
                    "reason": "season open",
                },
                recorded_at=now - timedelta(minutes=10 - idx),
            )
            del pinned_season

    seen_calls: list[tuple[UUID | None, int | None]] = []

    async def _season_aware_dueling_fields(
        _request: Any,
        _session: Any,
        *,
        ticket: Any,
        agent: Any,
        run_seed: int | None,
        now: Any,
        priority: bool = False,
        season_duel: bool = False,
    ) -> dict[str, Any]:
        del agent, now, priority, season_duel
        seen_calls.append((ticket.dueling_season_id, run_seed))
        if ticket.dueling_season_id == other_season_id:
            raise HTTPException(
                503,
                "dueling slice preparation pending",
                headers={"Retry-After": "15", "Cache-Control": "no-store"},
            )
        ticket.dueling_season_id = season_id
        ticket.slice_sha256 = slice_sha
        return {
            "dueling_slice_mode": "dueling-slice-v1",
            "dueling_slice_bytes": base64.b64encode(raw_slice).decode("ascii"),
            "expected_slice_sha256": slice_sha,
            "dueling_owner_key": "miner-b",
            "dueling_season_id": str(season_id),
        }

    # Activate both candidates with their distinct ticket.dueling_season_id and
    # the same shared_seed so the loop tests season-keyed deferral directly.
    real_activate = validator_ep._activate_dueling_rotation_retest

    async def _preserving_activate(
        session: AsyncSession, *args: Any, **kwargs: Any
    ) -> Any:
        ticket = await real_activate(session, *args, **kwargs)
        if ticket is not None:
            ticket.seed = derive_validator_seed(_BLOCK_HASH, agent_b, _VALIDATOR_HOTKEY)
            ticket.dueling_season_id = (
                other_season_id if ticket.agent_id == agent_a else season_id
            )
        return ticket

    monkeypatch.setattr(
        validator_ep, "_activate_dueling_rotation_retest", _preserving_activate
    )
    monkeypatch.setattr(
        validator_ep, "_dueling_lease_fields", _season_aware_dueling_fields
    )

    resp = await client.post(
        "/api/v1/validator/job",
        headers=_AUTH_HEADER,
        json=_job_payload(slot_id=_SLOT_ID),
    )
    expected_shared = derive_validator_seed(_BLOCK_HASH, agent_b, _VALIDATOR_HOTKEY)
    assert resp.status_code == 200, resp.text
    assert resp.json()["agent_id"] == str(agent_b)
    assert seen_calls == [
        (other_season_id, expected_shared),
        (season_id, expected_shared),
    ]


async def test_empty_v16_request_job_probes_retest_audit_once_with_terminal_history(
    app: FastAPI,
    client: httpx.AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An empty ``POST /api/v1/validator/job`` poll on an activated dueling era
    must invoke ``latest_retest_events_for_validator`` exactly ONCE and never
    acquire ``try_lock_validator`` even when the validator has historical
    terminal retest entries (``score_invalidated`` / ``score_retest_released``).
    """
    import ditto.api_server.endpoints.validator as validator_ep
    import ditto.db.queries.score_retests as sr
    from ditto.db.queries.audit import (
        EVENT_SCORE_INVALIDATED,
        EVENT_SCORE_RETEST_QUEUED,
        EVENT_SCORE_RETEST_RELEASED,
        append_audit_entry,
    )
    from ditto.db.queries.score_retests import DUELING_ROTATION_RETEST_BASIS

    now = datetime.now(UTC)
    _install_db(app, session_maker)
    app.state.session_maker = session_maker
    _install_chain_with_block(app, block_number=100)
    _install_storage(app)
    _counting_generator(app)
    await _install_v16_inference(app, session_maker)
    await _seed_activated_era(
        session_maker, version=_V16, activated_at=now - timedelta(hours=1)
    )
    await _open_v16_season(session_maker, now=now)
    await _seed_validator_heartbeat(
        session_maker,
        protocol_version=35,
        capabilities=_v16_capabilities(now=now),
        stack=_V7_STACK,
        benchmark_capacity=_ACCEPTING_CAPACITY,
    )

    # Seed historical completed and released rotation retests for this validator.
    async with session_maker() as session, session.begin():
        for idx in range(5):
            aid = uuid4()
            await append_audit_entry(
                session,
                agent_id=aid,
                validator_hotkey=_VALIDATOR_HOTKEY,
                event=EVENT_SCORE_RETEST_QUEUED,
                payload={
                    "request_id": str(uuid4()),
                    "basis": DUELING_ROTATION_RETEST_BASIS,
                    "bench_version": _V16,
                },
                recorded_at=now - timedelta(hours=4, minutes=idx),
            )
            await append_audit_entry(
                session,
                agent_id=aid,
                validator_hotkey=_VALIDATOR_HOTKEY,
                event=(
                    EVENT_SCORE_INVALIDATED
                    if idx % 2 == 0
                    else EVENT_SCORE_RETEST_RELEASED
                ),
                payload={
                    "request_id": str(uuid4()),
                    "basis": DUELING_ROTATION_RETEST_BASIS,
                    "bench_version": _V16,
                },
                recorded_at=now - timedelta(hours=2, minutes=idx),
            )

    probe_spy = AsyncMock(wraps=sr.latest_retest_events_for_validator)
    lock_spy = AsyncMock(wraps=sr.try_lock_validator)
    monkeypatch.setattr(sr, "latest_retest_events_for_validator", probe_spy)
    monkeypatch.setattr(validator_ep, "latest_retest_events_for_validator", probe_spy)
    monkeypatch.setattr(sr, "try_lock_validator", lock_spy)

    resp = await client.post(
        "/api/v1/validator/job",
        headers=_AUTH_HEADER,
        json=_job_payload(slot_id=_SLOT_ID),
    )

    assert resp.status_code == 204, resp.text
    assert probe_spy.await_count == 1
    assert lock_spy.await_count == 0


async def test_request_job_invalidates_shared_retest_cache_after_lapsed_cleanup(
    app: FastAPI,
    client: httpx.AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    """When an earlier retest lane settles a lapsed replacement in-transaction,
    the shared probe cache must invalidate so a downstream lane sees the fresh
    audit state and still promotes its queued work.
    """
    from ditto.api_models.ticket_status import TicketPurpose, TicketStatus
    from ditto.db.models import ValidatorTicket
    from ditto.db.queries.audit import (
        EVENT_SCORE_RETEST_QUEUED,
        EVENT_SCORE_RETEST_RELEASED,
        EVENT_SCORE_RETEST_REQUESTED,
        append_audit_entry,
    )
    from ditto.db.queries.score_retests import latest_retest_events_for_validator

    now = datetime.now(UTC)
    _install_db(app, session_maker)
    app.state.session_maker = session_maker
    _install_chain_with_block(app, block_number=100)
    _install_storage(app)
    _counting_generator(app)
    await _install_v16_inference(app, session_maker)
    await _seed_activated_era(
        session_maker, version=_V16, activated_at=now - timedelta(hours=1)
    )
    season_id = await _open_v16_season(session_maker, now=now)
    await _seed_validator_heartbeat(
        session_maker,
        protocol_version=35,
        capabilities=_v16_capabilities(now=now),
        stack=_V7_STACK,
        benchmark_capacity=_ACCEPTING_CAPACITY,
    )

    raw_slice = b'{"suite":"duel"}'
    slice_sha = hashlib.sha256(raw_slice).hexdigest()

    async with session_maker() as session, session.begin():
        lapsed_agent = await _seed_evaluating_v16_agent(
            session,
            name="cache-agent-0",
            miner_hotkey="5CacheAgent0111111111111111111111111111111111111",
            created_at=now - timedelta(hours=3),
        )
        queued_agent = await _seed_evaluating_v16_agent(
            session,
            name="cache-agent-1",
            miner_hotkey="5CacheAgent1222222222222222222222222222222222222",
            created_at=now - timedelta(hours=2, minutes=50),
        )
        queued_seed = derive_validator_seed(
            _BLOCK_HASH, queued_agent, _VALIDATOR_HOTKEY
        )
        for idx, aid in enumerate((lapsed_agent, queued_agent)):
            row = await session.get(Agent, aid)
            assert row is not None
            row.status = AgentStatus.SCORED
            session.add(
                ValidatorTicket(
                    agent_id=aid,
                    validator_hotkey=_VALIDATOR_HOTKEY,
                    bench_version=_V16,
                    status=(
                        TicketStatus.EXPIRED
                        if aid == lapsed_agent
                        else TicketStatus.SCORED
                    ),
                    purpose=TicketPurpose.CANONICAL_QUORUM,
                    purpose_revision=1,
                    issued_at=now - timedelta(hours=2),
                    deadline=now - timedelta(minutes=30),
                    attempt_count=1,
                    seed=queued_seed if aid == queued_agent else 12345,
                    seed_block=100,
                    seed_block_hash=_BLOCK_HASH,
                    dueling_season_id=season_id,
                    slice_sha256=slice_sha if aid == queued_agent else None,
                )
            )
            session.add(
                Score(
                    agent_id=aid,
                    validator_hotkey=_VALIDATOR_HOTKEY,
                    bench_version=_V16,
                    run_id=f"run-cache-{idx}",
                    composite=0.75,
                    memory_mean=0.75,
                    tool_mean=0.75,
                    median_ms=100,
                    n=100,
                    seed=queued_seed if aid == queued_agent else 12345,
                    signature="0x" + "00" * 64,
                    dueling_season_id=season_id,
                    generated_at=now - timedelta(hours=1),
                )
            )
        session.add(
            DuelingSlicePreparation(
                id=uuid4(),
                season_id=season_id,
                run_seed=queued_seed,
                status="ready",
                requested_by="lease_priority",
                slice_sha256=slice_sha,
                slice_bytes=raw_slice,
                attempts=1,
                created_at=now - timedelta(minutes=5),
                ready_at=now - timedelta(minutes=1),
            )
        )
        await session.flush()
        # Lapsed ordinary replacement (expired ticket) -> rotation lane must
        # settle it and invalidate the shared probe cache.
        await append_audit_entry(
            session,
            agent_id=lapsed_agent,
            validator_hotkey=_VALIDATOR_HOTKEY,
            event=EVENT_SCORE_RETEST_REQUESTED,
            payload={
                "request_id": str(uuid4()),
                "basis": "statistical_outlier",
                "bench_version": _V16,
                "run_id": "run-cache-0",
                "replacement_deadline": (now - timedelta(minutes=30)).isoformat(),
            },
            recorded_at=now - timedelta(hours=1),
        )
        # Queued ordinary operator retest -> promoted by the final backfill lane.
        await append_audit_entry(
            session,
            agent_id=queued_agent,
            validator_hotkey=_VALIDATOR_HOTKEY,
            event=EVENT_SCORE_RETEST_QUEUED,
            payload={
                "request_id": str(uuid4()),
                "basis": "statistical_outlier",
                "bench_version": _V16,
                "run_id": "run-cache-1",
            },
            recorded_at=now - timedelta(minutes=5),
        )

    resp = await client.post(
        "/api/v1/validator/job",
        headers=_AUTH_HEADER,
        json=_job_payload(slot_id=_SLOT_ID),
    )

    assert resp.status_code == 200, resp.text
    assert resp.json()["agent_id"] == str(queued_agent)
    async with session_maker() as session:
        latest = await latest_retest_events_for_validator(
            session, validator_hotkey=_VALIDATOR_HOTKEY
        )
        assert latest[lapsed_agent].event == EVENT_SCORE_RETEST_RELEASED
        assert latest[queued_agent].event == EVENT_SCORE_RETEST_REQUESTED


async def test_disable_dueling_seasons_blocks_backfill_and_allows_operator(
    app: FastAPI,
    client: httpx.AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When ``popi_settings.disable_dueling_seasons`` is True:

    1. Queued ``dueling_season_rotation`` retests (``board``, ``off_board``,
       ``stale_quorum``) are NEVER promoted by the idle-capacity backfill in
       ``POST /validator/job`` (and take zero retest locks).
    2. ``_pre_skip_promoted_pending_rotation_agents`` does NOT emit a spurious
       503 or force ``only_ready_dueling_slices=True``.
    3. Fresh ``EVALUATING`` agents still score on the frozen open season.
    4. Legitimate operator retests still promote on idle capacity.
    """
    import ditto.api_server.endpoints.validator as validator_ep
    import ditto.db.queries.score_retests as sr
    from ditto.api_models.popi import (
        PopiSettingsUpdate,
        PopiSettingsValues,
        popi_settings_confirmation,
    )
    from ditto.api_models.ticket_status import TicketPurpose, TicketStatus
    from ditto.api_server import popi as popi_lane
    from ditto.db.models import ValidatorTicket
    from ditto.db.queries.audit import (
        EVENT_SCORE_RETEST_QUEUED,
        EVENT_SCORE_RETEST_REQUESTED,
        append_audit_entry,
    )
    from ditto.db.queries.score_retests import (
        DUELING_ROTATION_RETEST_BASIS,
        latest_retest_events_for_validator,
    )

    now = datetime.now(UTC)
    _install_db(app, session_maker)
    app.state.session_maker = session_maker
    _install_chain_with_block(app, block_number=100)
    _install_storage(app)
    _counting_generator(app)
    await _install_v16_inference(app, session_maker)
    await _seed_activated_era(
        session_maker, version=_V16, activated_at=now - timedelta(hours=2)
    )
    season_id = await _open_v16_season(session_maker, now=now)
    await _seed_validator_heartbeat(
        session_maker,
        protocol_version=35,
        capabilities=_v16_capabilities(now=now),
        stack=_V7_STACK,
        benchmark_capacity=_ACCEPTING_CAPACITY,
    )

    # Enable hybrid mode + disable_dueling_seasons=True.
    async with session_maker() as session, session.begin():
        await popi_lane.apply_settings(
            session,
            PopiSettingsUpdate(
                expected_version=0,
                settings=PopiSettingsValues(
                    mode="hybrid", disable_dueling_seasons=True
                ),
                reason="Stop dueling season rotation re-scoring",
                actor="ops@test",
                confirmation=popi_settings_confirmation("hybrid"),
            ),
            now=now,
        )

    raw_slice = b'{"suite":"duel"}'
    slice_sha = hashlib.sha256(raw_slice).hexdigest()
    prior_season_id = uuid4()
    rot_agents: list[UUID] = []

    async with session_maker() as session, session.begin():
        session.add(
            DuelingSeason(
                id=prior_season_id,
                bench_version=_V16,
                season_index=0,
                shadow=False,
                status="closed",
                commitment="c" * 64,
                secret=b"\x02" * 32,
                anchor_block=50,
                anchor_block_hash=_BLOCK_HASH,
                season_seed="d" * 64,
                columns=[{"column_id": "c0"}],
                committed_at=now - timedelta(hours=4),
                opened_at=now - timedelta(hours=4),
                closed_at=now - timedelta(hours=1),
                rounds_per_season=1,
                closes_at_round=1,
                settings_revision=1,
                commitment_publication="disabled",
            )
        )
        for idx, source in enumerate(("board", "off_board", "stale_quorum")):
            aid = await _seed_evaluating_v16_agent(
                session,
                name=f"rot-{source}",
                miner_hotkey=f"5RotLeak{idx}{'1' * 39}",
                created_at=now - timedelta(hours=3, minutes=idx),
            )
            rot_agents.append(aid)
            row = await session.get(Agent, aid)
            assert row is not None
            row.status = AgentStatus.SCORED
            run_seed = derive_validator_seed(_BLOCK_HASH, aid, _VALIDATOR_HOTKEY)
            session.add(
                ValidatorTicket(
                    agent_id=aid,
                    validator_hotkey=_VALIDATOR_HOTKEY,
                    bench_version=_V16,
                    status=TicketStatus.SCORED,
                    purpose=TicketPurpose.CANONICAL_QUORUM,
                    purpose_revision=1,
                    issued_at=now - timedelta(hours=3),
                    deadline=now - timedelta(hours=2),
                    attempt_count=1,
                    seed=run_seed,
                    seed_block=100,
                    seed_block_hash=_BLOCK_HASH,
                    dueling_season_id=prior_season_id,
                    slice_sha256=slice_sha,
                )
            )
            session.add(
                Score(
                    agent_id=aid,
                    validator_hotkey=_VALIDATOR_HOTKEY,
                    bench_version=_V16,
                    run_id=f"run-rot-leak-{idx}",
                    composite=0.75,
                    memory_mean=0.75,
                    tool_mean=0.75,
                    median_ms=100,
                    n=100,
                    seed=run_seed,
                    signature="0x" + "00" * 64,
                    dueling_season_id=prior_season_id,
                    generated_at=now - timedelta(hours=2),
                )
            )
            # First rotation agent has a promoted-pending slice that used to
            # make _pre_skip_promoted_pending_rotation_agents emit a 503; the
            # others have ready slices that idle-backfill used to promote.
            session.add(
                DuelingSlicePreparation(
                    id=uuid4(),
                    season_id=season_id,
                    run_seed=run_seed,
                    status="pending" if idx == 0 else "ready",
                    requested_by="lease_priority",
                    slice_sha256=None if idx == 0 else slice_sha,
                    slice_bytes=None if idx == 0 else raw_slice,
                    attempts=0 if idx == 0 else 1,
                    created_at=now - timedelta(minutes=5),
                    ready_at=None if idx == 0 else now - timedelta(minutes=1),
                )
            )
            await append_audit_entry(
                session,
                agent_id=aid,
                validator_hotkey=_VALIDATOR_HOTKEY,
                event=EVENT_SCORE_RETEST_QUEUED,
                payload={
                    "request_id": str(uuid4()),
                    "basis": DUELING_ROTATION_RETEST_BASIS,
                    "catch_up": True,
                    "catch_up_source": source,
                    "bench_version": _V16,
                    "run_id": f"run-rot-leak-{idx}",
                    "dueling_season_id": str(season_id),
                    "previous_dueling_season_id": str(prior_season_id),
                },
                recorded_at=now - timedelta(minutes=10 - idx),
            )

    pre_skip_spy = AsyncMock(
        wraps=validator_ep._pre_skip_promoted_pending_rotation_agents
    )
    lock_spy = AsyncMock(wraps=sr.try_lock_validator)
    monkeypatch.setattr(
        validator_ep, "_pre_skip_promoted_pending_rotation_agents", pre_skip_spy
    )
    monkeypatch.setattr(sr, "try_lock_validator", lock_spy)

    # 1. Idle validator poll must return 204 (not 200 and not 503), zero locks,
    # zero grants, and leave all queued rotation retests untouched.
    idle_resp = await client.post(
        "/api/v1/validator/job",
        headers=_AUTH_HEADER,
        json=_job_payload(slot_id=_SLOT_ID),
    )
    assert idle_resp.status_code == 204, idle_resp.text
    assert pre_skip_spy.await_count == 0
    assert lock_spy.await_count == 0
    async with session_maker() as session:
        assert (
            await session.scalar(select(func.count()).select_from(InferenceGrant)) == 0
        )
        latest = await latest_retest_events_for_validator(
            session, validator_hotkey=_VALIDATOR_HOTKEY
        )
        for aid in rot_agents:
            assert latest[aid].event == EVENT_SCORE_RETEST_QUEUED

    # 2. A fresh EVALUATING agent still leases normally on the open season.
    async with session_maker() as session, session.begin():
        fresh_id = await _seed_evaluating_v16_agent(
            session,
            name="fresh-hybrid-agent",
            miner_hotkey="5FreshHybrid111111111111111111111111111111111111",
            created_at=now - timedelta(minutes=5),
        )
        fresh_seed = derive_validator_seed(_BLOCK_HASH, fresh_id, _VALIDATOR_HOTKEY)
        session.add(
            DuelingSlicePreparation(
                id=uuid4(),
                season_id=season_id,
                run_seed=fresh_seed,
                status="ready",
                requested_by="prewarm",
                slice_sha256=slice_sha,
                slice_bytes=raw_slice,
                attempts=1,
                created_at=now - timedelta(minutes=2),
                ready_at=now - timedelta(minutes=1),
            )
        )
    fresh_resp = await client.post(
        "/api/v1/validator/job",
        headers=_AUTH_HEADER,
        json=_job_payload(slot_id=_SLOT_ID),
    )
    assert fresh_resp.status_code == 200, fresh_resp.text
    assert fresh_resp.json()["agent_id"] == str(fresh_id)
    assert fresh_resp.json()["expected_slice_sha256"] == slice_sha
    assert pre_skip_spy.await_count == 0

    # Mark fresh ticket scored so the validator becomes idle again, then queue a
    # legitimate operator retest and verify it promotes normally.
    async with session_maker() as session, session.begin():
        fresh_ticket = await session.get(
            ValidatorTicket, (fresh_id, _V16, _VALIDATOR_HOTKEY)
        )
        assert fresh_ticket is not None
        fresh_ticket.status = TicketStatus.SCORED
        fresh_agent = await session.get(Agent, fresh_id)
        assert fresh_agent is not None
        fresh_agent.status = AgentStatus.SCORED

        op_agent = await _seed_evaluating_v16_agent(
            session,
            name="operator-retest-agent",
            miner_hotkey="5OpRetest111111111111111111111111111111111111111",
            created_at=now - timedelta(hours=4),
        )
        op_row = await session.get(Agent, op_agent)
        assert op_row is not None
        op_row.status = AgentStatus.SCORED
        op_seed = derive_validator_seed(_BLOCK_HASH, op_agent, _VALIDATOR_HOTKEY)
        session.add(
            ValidatorTicket(
                agent_id=op_agent,
                validator_hotkey=_VALIDATOR_HOTKEY,
                bench_version=_V16,
                status=TicketStatus.SCORED,
                purpose=TicketPurpose.CANONICAL_QUORUM,
                purpose_revision=1,
                issued_at=now - timedelta(hours=3),
                deadline=now - timedelta(hours=2),
                attempt_count=1,
                seed=op_seed,
                seed_block=100,
                seed_block_hash=_BLOCK_HASH,
                dueling_season_id=season_id,
                slice_sha256=slice_sha,
            )
        )
        session.add(
            Score(
                agent_id=op_agent,
                validator_hotkey=_VALIDATOR_HOTKEY,
                bench_version=_V16,
                run_id="run-op-allow",
                composite=0.70,
                memory_mean=0.70,
                tool_mean=0.70,
                median_ms=100,
                n=100,
                seed=op_seed,
                signature="0x" + "00" * 64,
                dueling_season_id=season_id,
                generated_at=now - timedelta(hours=2),
            )
        )
        session.add(
            DuelingSlicePreparation(
                id=uuid4(),
                season_id=season_id,
                run_seed=op_seed,
                status="ready",
                requested_by="lease_priority",
                slice_sha256=slice_sha,
                slice_bytes=raw_slice,
                attempts=1,
                created_at=now - timedelta(minutes=2),
                ready_at=now - timedelta(minutes=1),
            )
        )
        await append_audit_entry(
            session,
            agent_id=op_agent,
            validator_hotkey=_VALIDATOR_HOTKEY,
            event=EVENT_SCORE_RETEST_QUEUED,
            payload={
                "request_id": str(uuid4()),
                "basis": "statistical_outlier",
                "bench_version": _V16,
                "run_id": "run-op-allow",
            },
            recorded_at=now - timedelta(minutes=1),
        )

    op_resp = await client.post(
        "/api/v1/validator/job",
        headers=_AUTH_HEADER,
        json=_job_payload(slot_id=_SLOT_ID),
    )
    assert op_resp.status_code == 200, op_resp.text
    assert op_resp.json()["agent_id"] == str(op_agent)
    async with session_maker() as session:
        latest = await latest_retest_events_for_validator(
            session, validator_hotkey=_VALIDATOR_HOTKEY
        )
        assert latest[op_agent].event == EVENT_SCORE_RETEST_REQUESTED
        for aid in rot_agents:
            assert latest[aid].event == EVENT_SCORE_RETEST_QUEUED


async def test_disable_dueling_seasons_blocks_stranded_rotation_adoption_in_request_job(
    app: FastAPI,
    client: httpx.AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    """``POST /validator/job`` must not adopt a stranded unstarted
    ``dueling_season_rotation`` replacement ticket when
    ``popi_settings.disable_dueling_seasons`` is True.
    """
    from ditto.api_models.popi import (
        PopiSettingsUpdate,
        PopiSettingsValues,
        popi_settings_confirmation,
    )
    from ditto.api_models.ticket_status import TicketPurpose, TicketStatus
    from ditto.api_server import popi as popi_lane
    from ditto.db.models import ValidatorTicket
    from ditto.db.queries.audit import EVENT_SCORE_RETEST_REQUESTED, append_audit_entry
    from ditto.db.queries.score_retests import DUELING_ROTATION_RETEST_BASIS

    now = datetime.now(UTC)
    _install_db(app, session_maker)
    app.state.session_maker = session_maker
    _install_chain_with_block(app, block_number=100)
    _install_storage(app)
    _counting_generator(app)
    await _install_v16_inference(app, session_maker)
    await _seed_activated_era(
        session_maker, version=_V16, activated_at=now - timedelta(hours=2)
    )
    season_id = await _open_v16_season(session_maker, now=now)
    await _seed_validator_heartbeat(
        session_maker,
        protocol_version=35,
        capabilities=_v16_capabilities(now=now),
        stack=_V7_STACK,
        benchmark_capacity=_ACCEPTING_CAPACITY,
    )

    async with session_maker() as session, session.begin():
        await popi_lane.apply_settings(
            session,
            PopiSettingsUpdate(
                expected_version=0,
                settings=PopiSettingsValues(
                    mode="hybrid", disable_dueling_seasons=True
                ),
                reason="Block stranded rotation adoption",
                actor="ops@test",
                confirmation=popi_settings_confirmation("hybrid"),
            ),
            now=now,
        )
        stranded_id = await _seed_evaluating_v16_agent(
            session,
            name="stranded-rot",
            miner_hotkey="5StrandedRot111111111111111111111111111111111111",
            created_at=now - timedelta(hours=3),
        )
        row = await session.get(Agent, stranded_id)
        assert row is not None
        row.status = AgentStatus.SCORED
        deadline = now + timedelta(minutes=60)
        session.add(
            ValidatorTicket(
                agent_id=stranded_id,
                validator_hotkey=_VALIDATOR_HOTKEY,
                bench_version=_V16,
                slot_id="slot-5",
                status=TicketStatus.ISSUED,
                purpose=TicketPurpose.CANONICAL_QUORUM,
                purpose_revision=2,
                issued_at=now - timedelta(minutes=10),
                deadline=deadline,
                attempt_count=2,
                first_reported_at=None,
                dueling_season_id=season_id,
            )
        )
        await append_audit_entry(
            session,
            agent_id=stranded_id,
            validator_hotkey=_VALIDATOR_HOTKEY,
            event=EVENT_SCORE_RETEST_REQUESTED,
            payload={
                "request_id": str(uuid4()),
                "basis": DUELING_ROTATION_RETEST_BASIS,
                "bench_version": _V16,
                "run_id": "run-stranded-rot",
                "replacement_deadline": deadline.isoformat(),
            },
            recorded_at=now - timedelta(minutes=10),
        )

    resp = await client.post(
        "/api/v1/validator/job",
        headers=_AUTH_HEADER,
        json=_job_payload(slot_id=_SLOT_ID),
    )
    assert resp.status_code == 204, resp.text
    async with session_maker() as session:
        ticket = await session.get(
            ValidatorTicket, (stranded_id, _V16, _VALIDATOR_HOTKEY)
        )
        assert ticket is not None
        assert ticket.slot_id == "slot-5"
