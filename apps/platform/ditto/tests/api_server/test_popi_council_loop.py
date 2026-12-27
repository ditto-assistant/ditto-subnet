"""Unit and Postgres integration tests for the automated PoPI Council loop."""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import tarfile
from collections.abc import AsyncIterator, Mapping
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ditto.api_models.agent_status import AgentStatus
from ditto.api_models.popi import (
    PopiCapabilityUpsertRequest,
    PopiSettingsUpdate,
    PopiSettingsValues,
    popi_settings_confirmation,
)
from ditto.api_server import popi as popi_lane
from ditto.api_server.dependencies import get_session
from ditto.api_server.popi_council import (
    CouncilConfig,
    CouncilJudgeSpec,
    CouncilModelError,
)
from ditto.api_server.popi_council_loop import (
    COUNCIL_LOOP_ACTOR,
    PopiCouncilLoop,
    council_config_from_env,
)
from ditto.api_server.storage import ObjectDownloadFailedError
from ditto.db.models import (
    Agent,
    EvaluationPayment,
    GeneratorSubmission,
    PopiEvaluation,
    PopiReceipt,
    Score,
)
from ditto.db.queries.benchmark_rollout import active_bench_version

pytestmark = pytest.mark.asyncio

NOW = datetime(2026, 12, 21, 12, 0, tzinfo=UTC)
ADMIN_TOKEN = "test-popi-loop-admin-token-32-chars-min"
ADMIN_HEADERS = {"Authorization": f"Bearer {ADMIN_TOKEN}"}


def _make_tar_gz(files: Mapping[str, str]) -> tuple[bytes, str]:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name, content in sorted(files.items()):
            raw = content.encode("utf-8")
            info = tarfile.TarInfo(name=name)
            info.size = len(raw)
            tar.addfile(info, io.BytesIO(raw))
    data = buf.getvalue()
    return data, hashlib.sha256(data).hexdigest()


class FakeStorage:
    def __init__(self, objects: Mapping[str, bytes | Exception]) -> None:
        self._objects = dict(objects)
        self.calls: list[str] = []

    async def get_object(self, *, key: str, max_bytes: int) -> bytes:
        self.calls.append(key)
        item = self._objects.get(key)
        if item is None:
            raise ObjectDownloadFailedError(f"missing object {key}")
        if isinstance(item, Exception):
            raise item
        assert len(item) <= max_bytes
        return item


class FakeCouncilClient:
    def __init__(self, responses: Mapping[str, str | Exception]) -> None:
        self._responses = dict(responses)
        self.calls: list[tuple[CouncilJudgeSpec, str, str]] = []

    async def evaluate(
        self,
        *,
        judge: CouncilJudgeSpec,
        system_prompt: str,
        user_prompt: str,
    ) -> str:
        self.calls.append((judge, system_prompt, user_prompt))
        outcome = self._responses[judge.model_family]
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def _vote_json(
    *,
    decision: str = "accept",
    rejection_code: str | None = None,
    novelty: int = 4,
    generalizability: int = 4,
    product_fit: int = 5,
    impact_tier: str | None = "T2",
    rationale: str = "Introduces a generalizable retrieval improvement.",
    cited_capability_slug: str | None = None,
) -> str:
    return json.dumps(
        {
            "decision": decision,
            "rejection_code": rejection_code,
            "novelty_score": novelty,
            "generalizability_score": generalizability,
            "product_fit_score": product_fit,
            "impact_tier": impact_tier if decision == "accept" else None,
            "rationale": rationale,
            "cited_capability_slug": cited_capability_slug,
        }
    )


async def _set_popi_mode(
    session_maker: async_sessionmaker[AsyncSession],
    *,
    mode: str,
    expected_version: int = 0,
    agent_floor: float = 0.70,
    gen_floor: float = 0.15,
    gate_window_days: int = 14,
) -> None:
    async with session_maker() as session, session.begin():
        await popi_lane.apply_settings(
            session,
            PopiSettingsUpdate(
                expected_version=expected_version,
                settings=PopiSettingsValues(
                    mode=mode,  # type: ignore[arg-type]
                    agent_gate_quality_floor=agent_floor,
                    generator_gate_discrimination_floor=gen_floor,
                    gate_window_days=gate_window_days,
                ),
                reason=f"Configure PoPI mode={mode} for council loop test",
                actor="operator@heyditto.ai",
                confirmation=popi_settings_confirmation(mode),  # type: ignore[arg-type]
            ),
            now=NOW,
        )


async def _seed_scored_agent(
    session_maker: async_sessionmaker[AsyncSession],
    *,
    sha256: str,
    composites: tuple[float, ...],
    bench_version: int,
    scored_at: datetime = NOW - timedelta(hours=2),
    status: AgentStatus = AgentStatus.SCORED,
    shadow: bool = False,
    coldkey: str | None = "5ColdkeyAgentOwner",
    hotkey: str = "5HotkeyAgentOwner",
    name: str | None = None,
) -> UUID:
    agent_id = uuid4()
    async with session_maker() as session, session.begin():
        session.add(
            Agent(
                agent_id=agent_id,
                miner_hotkey=hotkey,
                name=name or f"agent-{agent_id.hex[:8]}",
                version=1,
                sha256=sha256,
                size_bytes=512,
                status=status,
                shadow=shadow,
                created_at=scored_at - timedelta(hours=1),
            )
        )
        await session.flush()
        if coldkey is not None:
            session.add(
                EvaluationPayment(
                    block_hash=f"0x{agent_id.hex}{agent_id.hex}",
                    extrinsic_index=0,
                    agent_id=agent_id,
                    miner_hotkey=hotkey,
                    miner_coldkey=coldkey,
                    amount_rao=1,
                    dest_address="5Treasury",
                    timestamp=scored_at - timedelta(hours=1),
                )
            )
        for idx, comp in enumerate(composites):
            session.add(
                Score(
                    agent_id=agent_id,
                    validator_hotkey=f"5Validator{idx}",
                    bench_version=bench_version,
                    run_id=f"run-{agent_id.hex[:8]}-{idx}",
                    seed=100 + idx,
                    composite=comp,
                    tool_mean=comp,
                    memory_mean=comp,
                    median_ms=250,
                    n=114,
                    generated_at=scored_at,
                    created_at=scored_at,
                    updated_at=scored_at,
                )
            )
    return agent_id


async def _seed_generator(
    session_maker: async_sessionmaker[AsyncSession],
    *,
    tar_bytes: bytes,
    source_sha256: str,
    round_score: float | None,
    updated_at: datetime = NOW - timedelta(hours=1),
    status: str = "active",
    public_default: bool = False,
    copy_held_at: datetime | None = None,
    hotkey: str = "hk_gen_owner",
    owner_key: str = "coldkey:ck_gen_owner",
) -> UUID:
    sub_id = uuid4()
    tree_sha = hashlib.sha256(f"tree:{source_sha256}".encode()).hexdigest()
    async with session_maker() as session, session.begin():
        session.add(
            GeneratorSubmission(
                submission_id=sub_id,
                miner_hotkey=hotkey,
                owner_key=owner_key,
                source_sha256=source_sha256,
                tree_sha256=tree_sha,
                source_bytes=tar_bytes,
                size_bytes=len(tar_bytes),
                module="example.com/miner/gen",
                go_version="1.23",
                file_count=2,
                status=status,
                next_run_at=updated_at,
                submitted_at=updated_at - timedelta(hours=1),
                updated_at=updated_at,
                public_default=public_default,
                round_score=round_score,
                round_scored_index=1 if round_score is not None else None,
                copy_held_at=copy_held_at,
            )
        )
    return sub_id


async def test_council_config_from_env_defaults_and_overrides(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Default 16384 max_tokens, medium reasoning_effort, and 120s timeout."""
    monkeypatch.delenv("POPI_COUNCIL_MAX_TOKENS", raising=False)
    monkeypatch.delenv("POPI_COUNCIL_TIMEOUT_SECONDS", raising=False)
    monkeypatch.delenv("POPI_COUNCIL_REASONING_EFFORT", raising=False)
    default_cfg = council_config_from_env()
    assert default_cfg.max_tokens == 16384
    assert default_cfg.timeout_seconds == 120.0
    assert default_cfg.reasoning_effort == "medium"

    monkeypatch.setenv("POPI_COUNCIL_MAX_TOKENS", "24576")
    monkeypatch.setenv("POPI_COUNCIL_TIMEOUT_SECONDS", "180.5")
    monkeypatch.setenv("POPI_COUNCIL_REASONING_EFFORT", "low")
    overridden = council_config_from_env()
    assert overridden.max_tokens == 24576
    assert overridden.timeout_seconds == 180.5
    assert overridden.reasoning_effort == "low"

    monkeypatch.setenv("POPI_COUNCIL_REASONING_EFFORT", "none")
    assert council_config_from_env().reasoning_effort is None

    # Invalid / non-positive overrides fall back cleanly to defaults.
    monkeypatch.setenv("POPI_COUNCIL_MAX_TOKENS", "0")
    monkeypatch.setenv("POPI_COUNCIL_TIMEOUT_SECONDS", "not-a-float")
    monkeypatch.setenv("POPI_COUNCIL_REASONING_EFFORT", "invalid-effort")
    fallback = council_config_from_env()
    assert fallback.max_tokens == 16384
    assert fallback.timeout_seconds == 120.0
    assert fallback.reasoning_effort == "medium"


async def test_loop_mode_off_is_noop(
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    """When popi_settings.mode == 'off', tick skips without calling storage or LLM."""
    tar_bytes, sha = _make_tar_gz({"src/agent.py": "def run(): return 1\n"})
    async with session_maker() as session:
        bench_v = await active_bench_version(session)
    agent_id = await _seed_scored_agent(
        session_maker, sha256=sha, composites=(0.80, 0.85, 0.90), bench_version=bench_v
    )

    storage = FakeStorage({f"{agent_id}/agent.tar.gz": tar_bytes})
    client = FakeCouncilClient(
        {
            "gemini": _vote_json(decision="accept"),
            "openai": _vote_json(decision="accept"),
        }
    )
    loop = PopiCouncilLoop(
        session_maker=session_maker,
        storage=storage,
        council_config=CouncilConfig(api_key="test-key", actor=COUNCIL_LOOP_ACTOR),
        client=client,
        now_fn=lambda: NOW,
        starter_kit_loader=lambda: {},
    )

    counters = await loop.tick()
    assert counters["evaluated"] == 0
    assert storage.calls == []
    assert client.calls == []
    rt = loop.runtime()
    assert rt.last_skip_reason == "mode_off"
    assert rt.enabled is False


async def test_loop_missing_api_key_is_noop(
    session_maker: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Even in shadow mode, missing council + OpenRouter keys skips cleanly."""
    monkeypatch.delenv("POPI_COUNCIL_API_KEY", raising=False)
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.delenv("POPI_COUNCIL_API_BASE", raising=False)
    await _set_popi_mode(session_maker, mode="shadow")

    tar_bytes, sha = _make_tar_gz({"src/agent.py": "def run(): return 1\n"})
    async with session_maker() as session:
        bench_v = await active_bench_version(session)
    agent_id = await _seed_scored_agent(
        session_maker, sha256=sha, composites=(0.82, 0.84, 0.86), bench_version=bench_v
    )

    storage = FakeStorage({f"{agent_id}/agent.tar.gz": tar_bytes})
    client = FakeCouncilClient(
        {
            "gemini": _vote_json(decision="accept"),
            "openai": _vote_json(decision="accept"),
        }
    )
    loop = PopiCouncilLoop(
        session_maker=session_maker,
        storage=storage,
        client=client,
        now_fn=lambda: NOW,
        starter_kit_loader=lambda: {},
    )

    counters = await loop.tick()
    assert counters["evaluated"] == 0
    assert storage.calls == []
    assert client.calls == []
    rt = loop.runtime()
    assert rt.api_key_configured is False
    assert rt.last_skip_reason == "api_key_unconfigured"


async def test_loop_openrouter_fallback_on_default_base_and_no_leak_on_custom_base(
    session_maker: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Falls back to OPENROUTER_API_KEY on DEFAULT_API_BASE, never on custom base."""
    monkeypatch.delenv("POPI_COUNCIL_API_KEY", raising=False)
    monkeypatch.setenv("OPENROUTER_API_KEY", "or-prod-key")
    await _set_popi_mode(session_maker, mode="shadow")

    tar_bytes, sha = _make_tar_gz({"src/agent.py": "def run(): return 2\n"})
    async with session_maker() as session:
        bench_v = await active_bench_version(session)
    agent_id = await _seed_scored_agent(
        session_maker, sha256=sha, composites=(0.82, 0.84, 0.86), bench_version=bench_v
    )

    storage = FakeStorage({f"{agent_id}/agent.tar.gz": tar_bytes})
    client = FakeCouncilClient(
        {
            "gemini": _vote_json(decision="accept"),
            "openai": _vote_json(decision="accept"),
        }
    )
    loop = PopiCouncilLoop(
        session_maker=session_maker,
        storage=storage,
        client=client,
        now_fn=lambda: NOW,
        starter_kit_loader=lambda: {},
    )

    # 1. Custom POPI_COUNCIL_API_BASE must NOT inherit OPENROUTER_API_KEY.
    monkeypatch.setenv("POPI_COUNCIL_API_BASE", "https://custom-llm.example/v1")
    counters_custom = await loop.tick()
    assert counters_custom["evaluated"] == 0
    assert storage.calls == []
    assert client.calls == []
    rt_custom = loop.runtime()
    assert rt_custom.api_key_configured is False
    assert rt_custom.enabled is False
    assert rt_custom.last_skip_reason == "api_key_unconfigured"

    # 2. DEFAULT_API_BASE activates via OPENROUTER_API_KEY fallback.
    monkeypatch.delenv("POPI_COUNCIL_API_BASE", raising=False)
    counters_default = await loop.tick()
    assert counters_default["evaluated"] == 1
    assert counters_default["accepted"] == 1
    rt_default = loop.runtime()
    assert rt_default.api_key_configured is True
    assert rt_default.enabled is True
    assert rt_default.last_skip_reason is None


async def test_loop_selects_gate_passing_agent_accepts_and_is_idempotent(
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    """Selects gate-passing active-bench agents, accepts, never auto-mints."""
    await _set_popi_mode(
        session_maker, mode="shadow", agent_floor=0.75, gate_window_days=14
    )
    async with session_maker() as session:
        bench_v = await active_bench_version(session)

    # Qualifying agent
    good_tar, good_sha = _make_tar_gz(
        {
            "app/retriever.py": "def score(x): return x * 2\n",
            "DECLARATION.md": "# Novel hub-damped retriever\n",
        }
    )
    good_id = await _seed_scored_agent(
        session_maker,
        sha256=good_sha,
        composites=(0.78, 0.81, 0.84),
        bench_version=bench_v,
        scored_at=NOW - timedelta(hours=3),
        coldkey="5ColdkeyGood",
        hotkey="5HotkeyGood",
    )

    # Disqualified agents: below floor, stale, shadow, wrong status
    _, low_sha = _make_tar_gz({"app/a.py": "x = 1\n"})
    await _seed_scored_agent(
        session_maker,
        sha256=low_sha,
        composites=(0.60, 0.65, 0.70),
        bench_version=bench_v,
    )
    _, stale_sha = _make_tar_gz({"app/b.py": "x = 2\n"})
    await _seed_scored_agent(
        session_maker,
        sha256=stale_sha,
        composites=(0.90, 0.91, 0.92),
        bench_version=bench_v,
        scored_at=NOW - timedelta(days=20),
    )
    _, shadow_sha = _make_tar_gz({"app/c.py": "x = 3\n"})
    await _seed_scored_agent(
        session_maker,
        sha256=shadow_sha,
        composites=(0.90, 0.91, 0.92),
        bench_version=bench_v,
        shadow=True,
    )
    _, held_sha = _make_tar_gz({"app/d.py": "x = 4\n"})
    await _seed_scored_agent(
        session_maker,
        sha256=held_sha,
        composites=(0.90, 0.91, 0.92),
        bench_version=bench_v,
        status=AgentStatus.ATH_PENDING_REVIEW,
    )

    storage = FakeStorage({f"{good_id}/agent.tar.gz": good_tar})
    client = FakeCouncilClient(
        {
            "gemini": _vote_json(decision="accept", impact_tier="T2"),
            "openai": _vote_json(decision="accept", impact_tier="T3"),
        }
    )
    loop = PopiCouncilLoop(
        session_maker=session_maker,
        storage=storage,
        council_config=CouncilConfig(api_key="test-key", actor=COUNCIL_LOOP_ACTOR),
        client=client,
        now_fn=lambda: NOW,
        starter_kit_loader=lambda: {"app/retriever.py": "def score(x): return x\n"},
    )

    c1 = await loop.tick()
    assert c1["candidates"] == 1
    assert c1["evaluated"] == 1
    assert c1["accepted"] == 1
    assert c1["rejected"] == 0
    assert c1["needs_human_review"] == 0
    assert len(client.calls) == 2  # Blind 2-family primary council

    # Verify DB persistence and zero auto-minted receipts.
    async with session_maker() as session:
        evals = (await session.scalars(select(PopiEvaluation))).all()
        assert len(evals) == 1
        ev = evals[0]
        assert ev.track == "agent"
        assert ev.submission_id == str(good_id)
        assert ev.source_sha256 == good_sha
        assert ev.miner_coldkey == "5ColdkeyGood"
        assert ev.miner_hotkey == "5HotkeyGood"
        assert ev.stage1_gate_passed is True
        assert ev.stage1_score == pytest.approx(0.81)
        assert ev.council_status == "accepted"
        assert ev.recommended_tier == "T2"  # Conservative lower-median of T2, T3
        assert ev.recorded_by == COUNCIL_LOOP_ACTOR
        assert ev.gate_slice_eligible is True
        assert await session.scalar(select(func.count()).select_from(PopiReceipt)) == 0

    # Verify starter-kit diff was passed into the prompt.
    assert "-def score(x): return x" in client.calls[0][2]
    assert "+def score(x): return x * 2" in client.calls[0][2]

    # Idempotency: second tick skips already-evaluated (track, submission_id, sha256).
    c2 = await loop.tick()
    assert c2["candidates"] == 0
    assert c2["evaluated"] == 0
    assert len(client.calls) == 2
    assert len(storage.calls) == 1


async def test_loop_selects_gate_passing_generator_and_persists_rejection(
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    """Evaluates gate-passing generator against live catalog and persists reject."""
    await _set_popi_mode(
        session_maker, mode="shadow", gen_floor=0.20, gate_window_days=14
    )
    async with session_maker() as session, session.begin():
        await popi_lane.upsert_capability(
            session,
            PopiCapabilityUpsertRequest(
                slug="temporal-distractor-pack",
                title="Temporal Distractor Pack",
                summary="Already shipped temporal distractor generator.",
                blog_post_url="https://heyditto.ai/blog/temporal-distractor-pack",
                track="generator",
                shipped_at=NOW - timedelta(days=5),
                actor="operator@heyditto.ai",
            ),
            now=NOW - timedelta(days=5),
        )

    default_tar, default_sha = _make_tar_gz(
        {"gen.go": "package gen\nfunc Build() int { return 1 }\n"}
    )
    await _seed_generator(
        session_maker,
        tar_bytes=default_tar,
        source_sha256=default_sha,
        round_score=0.50,
        public_default=True,
        hotkey="5Default",
        owner_key="public-default",
    )

    qual_tar, qual_sha = _make_tar_gz(
        {
            "gen.go": "package gen\nfunc Build() int { return 2 }\n",
            "DECLARATION.md": "# Temporal distractors\n",
        }
    )
    qual_id = await _seed_generator(
        session_maker,
        tar_bytes=qual_tar,
        source_sha256=qual_sha,
        round_score=0.31,
        hotkey="hk_gen_qual",
        owner_key="coldkey:ck_gen_qual",
    )

    # Disqualified generators: below floor, copy-held, stale
    low_tar, low_sha = _make_tar_gz({"gen.go": "package gen\n// low\n"})
    await _seed_generator(
        session_maker, tar_bytes=low_tar, source_sha256=low_sha, round_score=0.10
    )
    held_tar, held_sha = _make_tar_gz({"gen.go": "package gen\n// held\n"})
    await _seed_generator(
        session_maker,
        tar_bytes=held_tar,
        source_sha256=held_sha,
        round_score=0.40,
        copy_held_at=NOW,
    )
    stale_tar, stale_sha = _make_tar_gz({"gen.go": "package gen\n// stale\n"})
    await _seed_generator(
        session_maker,
        tar_bytes=stale_tar,
        source_sha256=stale_sha,
        round_score=0.45,
        updated_at=NOW - timedelta(days=30),
    )

    client = FakeCouncilClient(
        {
            "gemini": _vote_json(
                decision="reject",
                rejection_code="ALREADY_SHIPPED_IN_PRODUCT",
                cited_capability_slug="temporal-distractor-pack",
                rationale="Duplicates temporal-distractor-pack already in catalog.",
            ),
            "openai": _vote_json(
                decision="reject",
                rejection_code="ALREADY_SHIPPED_IN_PRODUCT",
                cited_capability_slug="temporal-distractor-pack",
                rationale="Already shipped as temporal-distractor-pack.",
            ),
        }
    )
    loop = PopiCouncilLoop(
        session_maker=session_maker,
        storage=None,
        council_config=CouncilConfig(api_key="test-key", actor=COUNCIL_LOOP_ACTOR),
        client=client,
        now_fn=lambda: NOW,
    )

    counters = await loop.tick()
    assert counters["candidates"] == 1
    assert counters["evaluated"] == 1
    assert counters["rejected"] == 1

    async with session_maker() as session:
        evals = (await session.scalars(select(PopiEvaluation))).all()
        assert len(evals) == 1
        ev = evals[0]
        assert ev.track == "generator"
        assert ev.submission_id == str(qual_id)
        assert ev.source_sha256 == qual_sha
        assert ev.miner_coldkey == "ck_gen_qual"
        assert ev.miner_hotkey == "hk_gen_qual"
        assert ev.council_status == "rejected"
        assert ev.rejection_code == "ALREADY_SHIPPED_IN_PRODUCT"
        assert ev.cited_blog_url == "https://heyditto.ai/blog/temporal-distractor-pack"

    # Diff against public default generator should be present in prompt.
    assert "-func Build() int { return 1 }" in client.calls[0][2]
    assert "+func Build() int { return 2 }" in client.calls[0][2]


async def test_loop_fails_closed_to_needs_human_review_on_judge_error(
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    """Judge transport/provider error fails closed to needs_human_review."""
    await _set_popi_mode(session_maker, mode="shadow")
    async with session_maker() as session:
        bench_v = await active_bench_version(session)

    tar_bytes, sha = _make_tar_gz({"src/model.py": "def infer(x): return x + 1\n"})
    agent_id = await _seed_scored_agent(
        session_maker, sha256=sha, composites=(0.80, 0.85, 0.88), bench_version=bench_v
    )

    storage = FakeStorage({f"{agent_id}/agent.tar.gz": tar_bytes})
    client = FakeCouncilClient(
        {
            "gemini": _vote_json(decision="accept", impact_tier="T2"),
            "openai": CouncilModelError("HTTP 503 upstream timeout"),
        }
    )
    loop = PopiCouncilLoop(
        session_maker=session_maker,
        storage=storage,
        council_config=CouncilConfig(api_key="test-key", actor=COUNCIL_LOOP_ACTOR),
        client=client,
        now_fn=lambda: NOW,
        starter_kit_loader=lambda: {},
    )

    counters = await loop.tick()
    assert counters["evaluated"] == 1
    assert counters["needs_human_review"] == 1
    assert counters["accepted"] == 0

    async with session_maker() as session:
        ev = (await session.scalars(select(PopiEvaluation))).one()
        assert ev.submission_id == str(agent_id)
        assert ev.council_status == "needs_human_review"
        assert ev.recommended_tier is None
        assert "fail-closed" in (ev.public_rationale or "").lower()
        assert await session.scalar(select(func.count()).select_from(PopiReceipt)) == 0


async def test_loop_transient_fetch_error_applies_backoff_without_starving_queue(
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    """A transient artifact fetch failure backs off only that submission."""
    await _set_popi_mode(session_maker, mode="shadow")
    async with session_maker() as session:
        bench_v = await active_bench_version(session)

    _, missing_sha = _make_tar_gz({"src/broken.py": "x = 0\n"})
    missing_id = await _seed_scored_agent(
        session_maker,
        sha256=missing_sha,
        composites=(0.82, 0.83, 0.84),
        bench_version=bench_v,
        scored_at=NOW - timedelta(hours=4),
    )
    ok_tar, ok_sha = _make_tar_gz({"src/ok.py": "x = 1\n"})
    ok_id = await _seed_scored_agent(
        session_maker,
        sha256=ok_sha,
        composites=(0.85, 0.86, 0.87),
        bench_version=bench_v,
        scored_at=NOW - timedelta(hours=2),
    )

    storage = FakeStorage(
        {
            f"{missing_id}/agent.tar.gz": ObjectDownloadFailedError("S3 timeout"),
            f"{ok_id}/agent.tar.gz": ok_tar,
        }
    )
    client = FakeCouncilClient(
        {
            "gemini": _vote_json(decision="accept", impact_tier="T1"),
            "openai": _vote_json(decision="accept", impact_tier="T1"),
        }
    )
    loop = PopiCouncilLoop(
        session_maker=session_maker,
        storage=storage,
        council_config=CouncilConfig(api_key="test-key", actor=COUNCIL_LOOP_ACTOR),
        client=client,
        max_per_tick=2,
        backoff_seconds=1800.0,
        now_fn=lambda: NOW,
        starter_kit_loader=lambda: {},
    )

    c1 = await loop.tick()
    assert c1["fetch_errors"] == 1
    assert c1["evaluated"] == 1
    assert c1["accepted"] == 1
    assert loop.runtime().backoff_count == 1

    # Immediate second tick skips the backed-off submission without hitting storage.
    c2 = await loop.tick()
    assert c2["skipped_backoff"] == 1
    assert c2["fetch_errors"] == 0
    assert storage.calls.count(f"{missing_id}/agent.tar.gz") == 1


async def test_admin_popi_status_exposes_council_loop_health(
    app: FastAPI,
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    """GET /api/v1/admin/popi/status exposes council_loop runtime telemetry."""

    async def _session() -> AsyncIterator[AsyncSession]:
        async with session_maker() as session:
            yield session

    app.state.config = replace(app.state.config, admin_api_token=ADMIN_TOKEN)
    app.dependency_overrides[get_session] = _session

    loop = PopiCouncilLoop(
        session_maker=session_maker,
        council_config=CouncilConfig(api_key="test-key", actor=COUNCIL_LOOP_ACTOR),
        now_fn=lambda: NOW,
    )
    await loop.tick()
    app.state.popi_council_loop = loop

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        resp = await client.get("/api/v1/admin/popi/status", headers=ADMIN_HEADERS)

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["council_loop"] is not None
    assert body["council_loop"]["api_key_configured"] is True
    assert body["council_loop"]["enabled"] is False
    assert body["council_loop"]["last_skip_reason"] == "mode_off"
    assert body["council_loop"]["backoff_count"] == 0

    # Flipping mode to shadow updates status immediately even before next tick.
    await _set_popi_mode(session_maker, mode="shadow", expected_version=0)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        resp_after = await client.get(
            "/api/v1/admin/popi/status", headers=ADMIN_HEADERS
        )
    assert resp_after.status_code == 200, resp_after.text
    assert resp_after.json()["council_loop"]["enabled"] is True


async def test_loop_runtime_tracks_observed_mode_even_when_tick_raises(
    session_maker: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """runtime().enabled stays conservative initially and updates if tick fails."""
    loop = PopiCouncilLoop(
        session_maker=session_maker,
        council_config=CouncilConfig(api_key="test-key", actor=COUNCIL_LOOP_ACTOR),
        now_fn=lambda: NOW,
    )
    # Conservative before first observation
    assert loop.runtime().enabled is False

    # First tick sees mode=off
    await loop.tick()
    assert loop.runtime().enabled is False
    assert loop.runtime().last_skip_reason == "mode_off"

    # Operator enables shadow mode, then candidate selection raises before _finish()
    await _set_popi_mode(session_maker, mode="shadow", expected_version=0)

    async def _boom(*_args: object, **_kwargs: object) -> list[object]:
        raise RuntimeError("transient DB failure")

    monkeypatch.setattr(loop, "_select_candidates", _boom)
    with pytest.raises(RuntimeError, match="transient DB failure"):
        await loop.tick()

    assert loop.runtime().enabled is True


async def test_loop_rechecks_mode_before_persisting_in_flight_evaluation(
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    """Switching mode to 'off' mid-evaluation skips persistence cleanly."""
    await _set_popi_mode(session_maker, mode="shadow", expected_version=0)
    async with session_maker() as session:
        bench_v = await active_bench_version(session)

    tar_bytes, sha = _make_tar_gz({"src/agent.py": "def run(): return 42\n"})
    agent_id = await _seed_scored_agent(
        session_maker, sha256=sha, composites=(0.82, 0.85, 0.88), bench_version=bench_v
    )

    entered = asyncio.Event()
    release = asyncio.Event()

    class BlockingCouncilClient:
        async def evaluate(
            self,
            *,
            judge: CouncilJudgeSpec,
            system_prompt: str,
            user_prompt: str,
        ) -> str:
            _ = (judge, system_prompt, user_prompt)
            entered.set()
            await release.wait()
            return _vote_json(decision="accept", impact_tier="T2")

    storage = FakeStorage({f"{agent_id}/agent.tar.gz": tar_bytes})
    loop = PopiCouncilLoop(
        session_maker=session_maker,
        storage=storage,
        council_config=CouncilConfig(api_key="test-key", actor=COUNCIL_LOOP_ACTOR),
        client=BlockingCouncilClient(),
        now_fn=lambda: NOW,
        starter_kit_loader=lambda: {},
    )

    tick_task = asyncio.create_task(loop.tick())
    await asyncio.wait_for(entered.wait(), timeout=5.0)

    # Operator switches PoPI mode back to off while judges are still running.
    await _set_popi_mode(session_maker, mode="off", expected_version=1)
    release.set()

    counters = await asyncio.wait_for(tick_task, timeout=5.0)
    assert counters["evaluated"] == 0
    assert counters["skipped_existing"] == 0
    assert counters["skipped_mode_off"] == 1
    assert loop.runtime().enabled is False
    assert loop.runtime().last_skip_reason == "mode_off"

    async with session_maker() as session:
        assert (
            await session.scalar(select(func.count()).select_from(PopiEvaluation)) == 0
        )


async def test_retry_endpoint_supersedes_stale_eval_clears_backoff_and_requeues_loop(
    app: FastAPI,
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    """Retrying a stale single-vote needs_human_review row preserves it and requeues."""

    async def _session() -> AsyncIterator[AsyncSession]:
        async with session_maker() as session:
            yield session

    app.state.config = replace(app.state.config, admin_api_token=ADMIN_TOKEN)
    app.dependency_overrides[get_session] = _session

    await _set_popi_mode(session_maker, mode="shadow", expected_version=0)
    async with session_maker() as session:
        bench_v = await active_bench_version(session)

    tar_bytes, sha = _make_tar_gz({"src/agent.py": "def run(): return 'v1'\n"})
    agent_id = await _seed_scored_agent(
        session_maker, sha256=sha, composites=(0.82, 0.85, 0.88), bench_version=bench_v
    )
    storage = FakeStorage({f"{agent_id}/agent.tar.gz": tar_bytes})

    # Tick 1: Gemini times out, OpenAI accepts -> single-vote needs_human_review
    flaky_client = FakeCouncilClient(
        {
            "gemini": CouncilModelError("HTTP timeout after 60s"),
            "openai": _vote_json(decision="accept", impact_tier="T2"),
        }
    )
    loop = PopiCouncilLoop(
        session_maker=session_maker,
        storage=storage,
        council_config=CouncilConfig(api_key="test-key", actor=COUNCIL_LOOP_ACTOR),
        client=flaky_client,
        now_fn=lambda: NOW,
        starter_kit_loader=lambda: {},
    )
    app.state.popi_council_loop = loop

    c1 = await loop.tick()
    assert c1["evaluated"] == 1
    assert c1["needs_human_review"] == 1

    # Tick 2: already evaluated, so loop sees zero candidates
    c2 = await loop.tick()
    assert c2["candidates"] == 0

    async with session_maker() as session:
        stale_row = await session.scalar(
            select(PopiEvaluation).where(PopiEvaluation.submission_id == str(agent_id))
        )
    assert stale_row is not None
    assert stale_row.council_status == "needs_human_review"
    assert len(stale_row.council_votes_json) == 1

    # Seed an artificial backoff entry to prove retry clears it too
    loop._backoff[("agent", str(agent_id), sha)] = 1e18
    assert loop.runtime().backoff_count == 1

    # Operator retries via Admin API endpoint
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        retry_resp = await client.post(
            f"/api/v1/admin/popi/evaluations/{stale_row.evaluation_id}/retry",
            headers=ADMIN_HEADERS,
            json={
                "reason": "Requeue single-vote Gemini timeout after #3913",
                "actor": "peyton@heyditto.ai",
                "confirmation": f"RETRY POPI EVALUATION {stale_row.evaluation_id}",
            },
        )
    assert retry_resp.status_code == 200, retry_resp.text
    assert retry_resp.json()["superseded_by"] == "peyton@heyditto.ai"
    assert loop.runtime().backoff_count == 0

    # Tick 3: healthy judges pick up the submission and persist a fresh accept
    loop._client = FakeCouncilClient(
        {
            "gemini": _vote_json(decision="accept", impact_tier="T2"),
            "openai": _vote_json(decision="accept", impact_tier="T2"),
        }
    )
    c3 = await loop.tick()
    assert c3["candidates"] == 1
    assert c3["evaluated"] == 1
    assert c3["accepted"] == 1

    # Both rows exist in DB: historical superseded row + fresh active accepted row
    async with session_maker() as session:
        rows = (
            await session.scalars(
                select(PopiEvaluation)
                .where(PopiEvaluation.submission_id == str(agent_id))
                .order_by(PopiEvaluation.evaluated_at.asc())
            )
        ).all()
    assert len(rows) == 2
    superseded_rows = [r for r in rows if r.superseded_at is not None]
    active_rows = [r for r in rows if r.superseded_at is None]
    assert len(superseded_rows) == 1
    assert superseded_rows[0].evaluation_id == stale_row.evaluation_id
    assert len(active_rows) == 1
    assert active_rows[0].council_status == "accepted"
    assert len(active_rows[0].council_votes_json) == 2


async def test_retry_recovers_out_of_window_agent_and_generator_evaluations(
    app: FastAPI,
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    """Retries recover submissions aged past gate_window_days across both tracks."""

    async def _session() -> AsyncIterator[AsyncSession]:
        async with session_maker() as session:
            yield session

    app.state.config = replace(app.state.config, admin_api_token=ADMIN_TOKEN)
    app.dependency_overrides[get_session] = _session

    await _set_popi_mode(
        session_maker,
        mode="shadow",
        expected_version=0,
        gate_window_days=7,
    )
    async with session_maker() as session:
        bench_v = await active_bench_version(session)

    # Both submissions are 30 days old — outside the 7-day rolling discovery window.
    old_ts = NOW - timedelta(days=30)
    agent_tar, agent_sha = _make_tar_gz({"src/agent.py": "def run(): return 'old'\n"})
    old_agent_id = await _seed_scored_agent(
        session_maker,
        sha256=agent_sha,
        composites=(0.84, 0.85, 0.86),
        bench_version=bench_v,
        scored_at=old_ts,
    )

    gen_tar, gen_sha = _make_tar_gz(
        {"gen.go": "package gen\nfunc Build() int { return 42 }\n"}
    )
    old_gen_id = await _seed_generator(
        session_maker,
        tar_bytes=gen_tar,
        source_sha256=gen_sha,
        round_score=0.35,
        updated_at=old_ts,
        status="active",
    )

    inactive_tar, inactive_sha = _make_tar_gz(
        {"gen.go": "package gen\nfunc Build() int { return 99 }\n"}
    )
    inactive_gen_id = await _seed_generator(
        session_maker,
        tar_bytes=inactive_tar,
        source_sha256=inactive_sha,
        round_score=0.35,
        updated_at=NOW - timedelta(hours=1),
        status="superseded",
    )

    storage = FakeStorage({f"{old_agent_id}/agent.tar.gz": agent_tar})
    healthy_client = FakeCouncilClient(
        {
            "gemini": _vote_json(decision="accept", impact_tier="T2"),
            "openai": _vote_json(decision="accept", impact_tier="T2"),
        }
    )
    loop = PopiCouncilLoop(
        session_maker=session_maker,
        storage=storage,
        council_config=CouncilConfig(api_key="test-key", actor=COUNCIL_LOOP_ACTOR),
        client=healthy_client,
        now_fn=lambda: NOW,
        starter_kit_loader=lambda: {},
    )
    app.state.popi_council_loop = loop

    # Normal discovery skips all 3 (old_agent + old_gen out of window;
    # inactive_gen is not active).
    c0 = await loop.tick()
    assert c0["candidates"] == 0

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        # Seed historical single-vote needs_human_review rows for all 3 submissions.
        agent_ev_resp = await client.post(
            "/api/v1/admin/popi/evaluations",
            headers=ADMIN_HEADERS,
            json={
                "track": "agent",
                "submission_id": str(old_agent_id),
                "miner_coldkey": "5ColdkeyAgentOwner",
                "miner_hotkey": "5HotkeyAgentOwner",
                "source_sha256": agent_sha,
                "stage1_gate_passed": True,
                "stage1_score": 0.85,
                "council_votes": [],
                "override_status": "needs_human_review",
                "public_rationale": "Stale timeout before window rolled",
                "actor": COUNCIL_LOOP_ACTOR,
            },
        )
        assert agent_ev_resp.status_code == 201
        agent_ev_id = agent_ev_resp.json()["evaluation_id"]

        gen_ev_resp = await client.post(
            "/api/v1/admin/popi/evaluations",
            headers=ADMIN_HEADERS,
            json={
                "track": "generator",
                "submission_id": str(old_gen_id),
                "miner_coldkey": "ck_gen_owner",
                "miner_hotkey": "hk_gen_owner",
                "source_sha256": gen_sha,
                "stage1_gate_passed": True,
                "stage1_score": 0.35,
                "council_votes": [],
                "override_status": "needs_human_review",
                "public_rationale": "Stale timeout before window rolled",
                "actor": COUNCIL_LOOP_ACTOR,
            },
        )
        assert gen_ev_resp.status_code == 201
        gen_ev_id = gen_ev_resp.json()["evaluation_id"]

        inactive_ev_resp = await client.post(
            "/api/v1/admin/popi/evaluations",
            headers=ADMIN_HEADERS,
            json={
                "track": "generator",
                "submission_id": str(inactive_gen_id),
                "miner_coldkey": "ck_gen_owner",
                "miner_hotkey": "hk_gen_owner",
                "source_sha256": inactive_sha,
                "stage1_gate_passed": True,
                "stage1_score": 0.35,
                "council_votes": [],
                "override_status": "needs_human_review",
                "actor": COUNCIL_LOOP_ACTOR,
            },
        )
        assert inactive_ev_resp.status_code == 201
        inactive_ev_id = inactive_ev_resp.json()["evaluation_id"]

        # Retrying inactive generator fails with 409 without superseding.
        bad_retry = await client.post(
            f"/api/v1/admin/popi/evaluations/{inactive_ev_id}/retry",
            headers=ADMIN_HEADERS,
            json={
                "reason": "Should be rejected because generator is superseded",
                "actor": "peyton@heyditto.ai",
                "confirmation": f"RETRY POPI EVALUATION {inactive_ev_id}",
            },
        )
        assert bad_retry.status_code == 409

        # Retrying both out-of-window rows succeeds and queues them for the loop.
        for ev_id in (agent_ev_id, gen_ev_id):
            ok_retry = await client.post(
                f"/api/v1/admin/popi/evaluations/{ev_id}/retry",
                headers=ADMIN_HEADERS,
                json={
                    "reason": "Requeue out-of-window evaluation after timeout fix",
                    "actor": "peyton@heyditto.ai",
                    "confirmation": f"RETRY POPI EVALUATION {ev_id}",
                },
            )
            assert ok_retry.status_code == 200, ok_retry.text

    # Next tick recovers and re-evaluates BOTH out-of-window rows!
    c1 = await loop.tick()
    assert c1["candidates"] == 2
    assert c1["evaluated"] == 2
    assert c1["accepted"] == 2

    # Subsequent tick finds zero candidates (replacements are now active).
    c2 = await loop.tick()
    assert c2["candidates"] == 0

    async with session_maker() as session:
        for sub_id in (str(old_agent_id), str(old_gen_id)):
            rows = (
                await session.scalars(
                    select(PopiEvaluation).where(PopiEvaluation.submission_id == sub_id)
                )
            ).all()
            assert len(rows) == 2
            assert sum(1 for r in rows if r.superseded_at is not None) == 1
            active = [r for r in rows if r.superseded_at is None]
            assert len(active) == 1
            assert active[0].council_status == "accepted"

        inactive_row = await session.get(PopiEvaluation, UUID(inactive_ev_id))
        assert inactive_row is not None
        assert inactive_row.superseded_at is None


async def test_agent_stage1_quorum_1_under_enforce_runs_parallel(
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    """Under PoPI enforce with agent_stage1_quorum=1, 1-score agents run in parallel."""
    from fastapi import HTTPException

    async with session_maker() as session, session.begin():
        # Setting agent_stage1_quorum < 3 outside enforce is rejected.
        with pytest.raises(HTTPException) as exc_info:
            await popi_lane.apply_settings(
                session,
                PopiSettingsUpdate(
                    expected_version=0,
                    settings=PopiSettingsValues(mode="shadow", agent_stage1_quorum=1),
                    reason="Should fail outside enforce mode",
                    actor="ops@test",
                    confirmation=popi_settings_confirmation("shadow"),
                ),
                now=NOW,
            )
        assert exc_info.value.status_code == 422
        assert "agent_stage1_quorum" in str(exc_info.value.detail)

    async with session_maker() as session, session.begin():
        await popi_lane.apply_settings(
            session,
            PopiSettingsUpdate(
                expected_version=0,
                settings=PopiSettingsValues(mode="enforce", agent_stage1_quorum=1),
                reason="Enable fast single-score Stage-1 quorum under PoPI enforce",
                actor="ops@test",
                confirmation=popi_settings_confirmation("enforce"),
            ),
            now=NOW,
        )
        bench_v = await active_bench_version(session)

    # Seed 3 agents each with ONLY 1 score (not 3).
    objects: dict[str, bytes] = {}
    agent_ids: list[UUID] = []
    for idx in range(3):
        tar_bytes, sha = _make_tar_gz(
            {"src/agent.py": f"def run():\n    return {idx + 10}\n"}
        )
        agent_id = await _seed_scored_agent(
            session_maker,
            sha256=sha,
            composites=(0.82,),
            bench_version=bench_v,
            scored_at=NOW - timedelta(minutes=10 - idx),
        )
        objects[f"{agent_id}/agent.tar.gz"] = tar_bytes
        agent_ids.append(agent_id)

    in_flight = 0
    peak_in_flight = 0

    class _ConcurrentClient:
        async def evaluate(
            self,
            *,
            judge: CouncilJudgeSpec,
            system_prompt: str,
            user_prompt: str,
        ) -> str:
            nonlocal in_flight, peak_in_flight
            assert judge.model_id and system_prompt and user_prompt
            in_flight += 1
            peak_in_flight = max(peak_in_flight, in_flight)
            await asyncio.sleep(0.05)
            in_flight -= 1
            return _vote_json(decision="accept", impact_tier="T1")

    loop = PopiCouncilLoop(
        session_maker=session_maker,
        storage=FakeStorage(objects),
        council_config=CouncilConfig(api_key="test-key", actor=COUNCIL_LOOP_ACTOR),
        client=_ConcurrentClient(),
        now_fn=lambda: NOW,
        starter_kit_loader=lambda: {},
    )
    rt = loop.runtime(mode="enforce")
    assert rt.interval_seconds == 30.0
    assert rt.max_per_tick == 10
    assert rt.concurrency == 3

    counters = await loop.tick()
    assert counters["candidates"] == 3
    assert counters["evaluated"] == 3
    assert counters["accepted"] == 3
    # 3 submissions x 2 primary judges each running in parallel under semaphore(3)
    assert peak_in_flight >= 4

    # Emergency rollback from enforce to off is never blocked even while
    # agent_stage1_quorum is 1 (and effective_agent_stage1_quorum reverts to 3).
    async with session_maker() as session, session.begin():
        view = await popi_lane.apply_settings(
            session,
            PopiSettingsUpdate(
                expected_version=1,
                settings=PopiSettingsValues(mode="off", agent_stage1_quorum=1),
                reason="Emergency rollback to off must stay unblocked",
                actor="ops@test",
                confirmation=popi_settings_confirmation("off"),
            ),
            now=NOW,
        )
        assert popi_lane.effective_agent_stage1_quorum(view.settings) == 3


async def test_loop_disabled_by_settings_skips_cleanly_with_zero_calls(
    app: FastAPI,
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    """When council_loop_enabled is False, tick skips cleanly with zero LLM calls."""
    async with session_maker() as session, session.begin():
        await popi_lane.apply_settings(
            session,
            PopiSettingsUpdate(
                expected_version=0,
                settings=PopiSettingsValues(
                    mode="shadow",
                    council_loop_enabled=False,
                ),
                reason="Run PoPI council manually from desktop T3 Code",
                actor="peyton@heyditto.ai",
                confirmation=popi_settings_confirmation("shadow"),
            ),
            now=NOW,
        )
        bench_v = await active_bench_version(session)

    tar_bytes, sha = _make_tar_gz({"src/agent.py": "def run(): return 99\n"})
    agent_id = await _seed_scored_agent(
        session_maker, sha256=sha, composites=(0.82, 0.85, 0.88), bench_version=bench_v
    )

    storage = FakeStorage({f"{agent_id}/agent.tar.gz": tar_bytes})
    client = FakeCouncilClient(
        {
            "gemini": _vote_json(decision="accept"),
            "openai": _vote_json(decision="accept"),
        }
    )
    loop = PopiCouncilLoop(
        session_maker=session_maker,
        storage=storage,
        council_config=CouncilConfig(api_key="test-key", actor=COUNCIL_LOOP_ACTOR),
        client=client,
        now_fn=lambda: NOW,
        starter_kit_loader=lambda: {},
    )

    counters = await loop.tick()
    assert counters["evaluated"] == 0
    assert storage.calls == []
    assert client.calls == []
    rt = loop.runtime(mode="shadow", council_loop_enabled=False)
    assert rt.enabled is False
    assert rt.last_skip_reason == "disabled_by_settings"

    # GET /api/v1/admin/popi/status exposes council_loop_enabled=False / enabled=False.
    async def _session() -> AsyncIterator[AsyncSession]:
        async with session_maker() as session:
            yield session

    app.state.config = replace(app.state.config, admin_api_token=ADMIN_TOKEN)
    app.dependency_overrides[get_session] = _session
    app.state.popi_council_loop = loop

    transport = ASGITransport(app=app)
    async with AsyncClient(
        transport=transport, base_url="http://testserver"
    ) as http_cli:
        resp = await http_cli.get("/api/v1/admin/popi/status", headers=ADMIN_HEADERS)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["settings_view"]["settings"]["council_loop_enabled"] is False
    assert body["council_loop"]["enabled"] is False
    assert body["council_loop"]["last_skip_reason"] == "disabled_by_settings"
