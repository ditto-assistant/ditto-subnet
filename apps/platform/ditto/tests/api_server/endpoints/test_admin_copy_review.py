"""Durable ATH copy-review API regression coverage."""

import gzip
import hashlib
import io
import tarfile
from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
)

from ditto.api_models.ticket_status import TicketPurpose, TicketStatus
from ditto.api_server.dependencies import get_session, get_storage_client
from ditto.api_server.fingerprint import reference_corpus_provenance
from ditto.api_server.storage import ObjectDownloadFailedError
from ditto.db.models import (
    Agent,
    AgentKingship,
    AgentStatus,
    ArtifactFetchAudit,
    ArtifactReleaseSettingsRevision,
    AthReview,
    AthReviewAction,
    BenchmarkRollout,
    Score,
    ValidatorTicket,
)
from ditto.db.queries.benchmark_rollout import MIN_SCOREABLE_BENCH_VERSION
from ditto.db.queries.king_reign import KingEmissionProof, record_emission_confirmed
from ditto.db.queries.scores import list_eligible_ledger

_TOKEN = "test-admin-token-at-least-32-characters"
_HEADERS = {"Authorization": f"Bearer {_TOKEN}", "X-Admin-Actor": "operator"}
_T0 = datetime(2026, 7, 16, 12, tzinfo=UTC)
_CORPUS_ID = reference_corpus_provenance()["corpus_id"]


async def test_late_emission_proof_does_not_prove_historical_publication(
    app: FastAPI, maker: async_sessionmaker[AsyncSession]
) -> None:
    _install(app, maker)
    candidate_id, source_id = await _seed(maker)
    async with maker() as session, session.begin():
        source = await session.get(Agent, source_id)
        assert source is not None
        source.created_at = _T0 - timedelta(days=5)
        session.add(
            AgentKingship(
                agent_id=source_id,
                first_crowned_at=_T0 - timedelta(days=4),
            )
        )
        for index in range(3):
            session.add(
                Score(
                    agent_id=source_id,
                    validator_hotkey=f"late-proof-{index}",
                    run_id=f"late-proof-{index}",
                    seed=7,
                    bench_version=13,
                    composite=0.8,
                    tool_mean=0.8,
                    memory_mean=0.8,
                    median_ms=100,
                    n=350,
                    details={},
                    generated_at=_T0 - timedelta(days=4),
                    created_at=_T0 - timedelta(days=4),
                )
            )
    path = f"/api/v1/admin/agents/{source_id}/source-release-evidence"
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        before = await client.get(
            path, params={"candidate_agent_id": str(candidate_id)}, headers=_HEADERS
        )
        assert before.status_code == 200
        assert before.json()["derived_eligibility_at"] is None
        async with maker() as session, session.begin():
            await record_emission_confirmed(
                session,
                agent_id=source_id,
                proof=KingEmissionProof(
                    confirmed_at=_T0 - timedelta(days=3),
                    block=100,
                    block_hash="a" * 64,
                    epoch_index=1,
                    ledger_digest="b" * 64,
                ),
            )
        after = await client.get(
            path, params={"candidate_agent_id": str(candidate_id)}, headers=_HEADERS
        )
    assert after.status_code == 200
    body = after.json()
    assert datetime.fromisoformat(body["derived_eligibility_at"]) < _T0
    assert body["publication_evidence_at"] is None
    assert body["publication_proven_by_reference_time"] is False
    assert body["exact_sha_public_handoff_count"] == 0
    assert body["absence_proves_nonpublication"] is False


async def test_source_release_evidence_preserves_exact_public_handoffs(
    app: FastAPI, maker: async_sessionmaker[AsyncSession]
) -> None:
    _install(app, maker)
    candidate_id, source_id = await _seed(maker)
    sha = source_id.hex * 2
    async with maker() as session, session.begin():
        base_revision = (
            await session.scalar(
                select(func.max(ArtifactReleaseSettingsRevision.revision))
            )
        ) or 0
        session.add(
            ArtifactReleaseSettingsRevision(
                revision=base_revision + 1,
                parent_revision=base_revision,
                disclosure="public",
                embargo_hours=48,
                actor="operator",
                reason="Increase source embargo for future releases",
                created_at=_T0 - timedelta(minutes=1),
            )
        )
        session.add(
            ArtifactReleaseSettingsRevision(
                revision=base_revision + 2,
                parent_revision=base_revision + 1,
                disclosure="never",
                embargo_hours=72,
                actor="operator",
                reason="Suspend future publication after candidate upload",
                created_at=_T0 + timedelta(minutes=1),
            )
        )
        source = await session.get(Agent, source_id)
        assert source is not None
        source.status = AgentStatus.REJECTED
        for digest, kind, identity, endpoint, moment in (
            (sha, "public", None, "public.agent_artifact", _T0 - timedelta(minutes=30)),
            (sha, "public", None, "public.agent_artifact", _T0 + timedelta(hours=1)),
            (
                "0" * 64,
                "public",
                None,
                "public.agent_artifact",
                _T0 - timedelta(hours=1),
            ),
            (
                sha,
                "admin",
                "operator",
                "admin.get_screening_artifact",
                _T0 - timedelta(hours=2),
            ),
            (
                sha,
                "public",
                None,
                "public.other_artifact",
                _T0 - timedelta(hours=3),
            ),
        ):
            session.add(
                ArtifactFetchAudit(
                    agent_id=source_id,
                    artifact_sha256=digest,
                    requester_kind=kind,
                    requester_id=identity,
                    endpoint=endpoint,
                    fetched_at=moment,
                    source_ip="192.0.2.1",
                    detail={"private_url": "must-not-leak"},
                )
            )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.get(
            f"/api/v1/admin/agents/{source_id}/source-release-evidence",
            params={"candidate_agent_id": str(candidate_id)},
            headers=_HEADERS,
        )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["artifact_sha256"] == sha
    assert body["candidate_agent_id"] == str(candidate_id)
    assert body["policy_revision"] == base_revision + 1
    assert body["embargo_hours"] == 48
    assert body["publication_proven_by_reference_time"] is True
    assert body["exact_sha_public_handoff_count"] == 2
    assert datetime.fromisoformat(body["publication_evidence_at"]) == _T0 - timedelta(
        minutes=30
    )
    assert body["absence_proves_nonpublication"] is False
    assert "192.0.2.1" not in response.text
    assert "must-not-leak" not in response.text


async def test_artifact_fetch_audit_lists_fetchers_before_reference_by_sha(
    app: FastAPI, maker: async_sessionmaker[AsyncSession]
) -> None:
    _install(app, maker)
    first_id, second_id = uuid4(), uuid4()
    sha = "c" * 64
    async with maker() as session, session.begin():
        for agent_id in (first_id, second_id):
            session.add(
                Agent(
                    agent_id=agent_id,
                    miner_hotkey=f"5H{agent_id.hex[:8]}",
                    name="same-bytes",
                    sha256=sha,
                    status=AgentStatus.SCORED,
                    created_at=_T0 - timedelta(days=1),
                )
            )
        for agent_id, kind, identity, minutes, detail in (
            (first_id, "validator", "5Validator", 30, {"served_source": True}),
            (
                second_id,
                "screener",
                "node-1",
                20,
                {"served_source": False, "served_screened_image": True},
            ),
            (first_id, "validator", "5Validator", -5, None),
        ):
            session.add(
                ArtifactFetchAudit(
                    agent_id=agent_id,
                    endpoint="validator.agent_artifact",
                    requester_kind=kind,
                    requester_id=identity,
                    artifact_sha256=sha,
                    fetched_at=_T0 - timedelta(minutes=minutes),
                    source_ip="192.0.2.1",
                    detail={
                        **(detail or {}),
                        "claimed_forwarded_for": {"x-real-ip": "198.51.100.7"},
                    },
                )
            )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.get(
            "/api/v1/admin/artifact-fetch-audit",
            params={"artifact_sha256": sha, "before": _T0.isoformat()},
            headers=_HEADERS,
        )
        both = await client.get(
            "/api/v1/admin/artifact-fetch-audit",
            params={"artifact_sha256": sha, "agent_id": str(first_id)},
            headers=_HEADERS,
        )
    assert both.status_code == 422
    assert response.status_code == 200, response.text
    body = response.json()
    assert set(body["agent_ids"]) == {str(first_id), str(second_id)}
    assert body["total"] == 2 and body["truncated"] is False
    assert [row["requester_id"] for row in body["rows"]] == ["5Validator", "node-1"]
    assert [row["served_source"] for row in body["rows"]] == [True, False]
    assert (
        body["rows"][0]["source_ip_hash"] and body["rows"][0]["forwarded_claim_present"]
    )
    assert "192.0.2.1" not in response.text
    assert "198.51.100.7" not in response.text


async def test_validator_artifact_fetch_summary_aggregates_window_and_truncates_hotkeys(
    app: FastAPI, maker: async_sessionmaker[AsyncSession]
) -> None:
    _install(app, maker)
    val_a = "5SynthValA" + "1" * 38
    val_b = "5SynthValB" + "2" * 38
    agent_id = uuid4()
    async with maker() as session, session.begin():
        rows = [
            # In-window validator source + image fetches on ordinary route
            ArtifactFetchAudit(
                agent_id=agent_id,
                endpoint="validator.agent_artifact",
                requester_kind="validator",
                requester_id=val_a,
                fetched_at=_T0 - timedelta(days=2),
                detail={"served_source": True, "served_screened_image": True},
            ),
            # Legacy row without detail flags defaults to source=True, image=None.
            ArtifactFetchAudit(
                agent_id=agent_id,
                endpoint="validator.agent_artifact",
                requester_kind="validator",
                requester_id=val_a,
                fetched_at=_T0 - timedelta(days=1),
                detail=None,
            ),
            # In-window validator image-only fetch on confirmation route
            ArtifactFetchAudit(
                agent_id=agent_id,
                endpoint="validator_confirmation.artifact",
                requester_kind="validator",
                requester_id=val_b,
                fetched_at=_T0 - timedelta(days=3),
                detail={"served_source": False, "served_screened_image": True},
            ),
            # In-window validator source-only fetch (no screened image)
            ArtifactFetchAudit(
                agent_id=agent_id,
                endpoint="validator.agent_artifact",
                requester_kind="validator",
                requester_id=val_b,
                fetched_at=_T0 - timedelta(days=4),
                detail={"served_source": True, "served_screened_image": False},
            ),
            # Out-of-window validator fetch (> 30 days ago) — must be excluded
            ArtifactFetchAudit(
                agent_id=agent_id,
                endpoint="validator.agent_artifact",
                requester_kind="validator",
                requester_id=val_a,
                fetched_at=_T0 - timedelta(days=31),
                detail={"served_source": True, "served_screened_image": True},
            ),
            # Future fetch (>= before) — must be excluded
            ArtifactFetchAudit(
                agent_id=agent_id,
                endpoint="validator.agent_artifact",
                requester_kind="validator",
                requester_id=val_a,
                fetched_at=_T0 + timedelta(minutes=1),
                detail={"served_source": True, "served_screened_image": True},
            ),
            # Non-validator fetch inside window — must be excluded
            ArtifactFetchAudit(
                agent_id=agent_id,
                endpoint="screener.agent_artifact",
                requester_kind="screener",
                requester_id="node-1",
                fetched_at=_T0 - timedelta(days=1),
                detail={"served_source": True, "served_screened_image": False},
            ),
        ]
        session.add_all(rows)

    path = "/api/v1/admin/artifact-fetch-audit/validator-summary"
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        unauth = await client.get(path)
        assert unauth.status_code in {401, 403}

        bad_low = await client.get(path, params={"window_days": 0}, headers=_HEADERS)
        assert bad_low.status_code == 422
        bad_high = await client.get(path, params={"window_days": 91}, headers=_HEADERS)
        assert bad_high.status_code == 422

        response = await client.get(
            path,
            params={"window_days": 30, "before": _T0.isoformat()},
            headers=_HEADERS,
        )
        narrow = await client.get(
            path,
            params={"window_days": 2, "before": _T0.isoformat()},
            headers=_HEADERS,
        )

    assert response.status_code == 200, response.text
    # Full hotkeys must never appear anywhere in the summary payload.
    assert val_a not in response.text
    assert val_b not in response.text

    body = response.json()
    assert body["requester_kind"] == "validator"
    assert body["window_days"] == 30
    assert body["total_fetches"] == 4
    assert body["served_source_true_count"] == 3
    assert body["served_source_false_count"] == 1
    assert body["served_screened_image_true_count"] == 2
    assert body["served_screened_image_false_count"] == 1
    assert body["served_screened_image_unknown_count"] == 1
    assert body["distinct_validator_count"] == 2
    assert body["validators_truncated"] is False
    assert body["absence_proves_no_fetch"] is False
    assert "fail-open" in body["limitations"]

    by_endpoint = {
        (row["endpoint"], row["served_source"], row["served_screened_image"]): row[
            "fetch_count"
        ]
        for row in body["by_endpoint"]
    }
    assert by_endpoint == {
        ("validator.agent_artifact", True, True): 1,
        ("validator.agent_artifact", True, False): 1,
        ("validator.agent_artifact", True, None): 1,
        ("validator_confirmation.artifact", False, True): 1,
    }

    assert [row["validator_hotkey_prefix"] for row in body["by_validator"]] == [
        val_a[:8],
        val_b[:8],
    ]
    assert body["by_validator"][0]["served_source_true_count"] == 2
    assert body["by_validator"][0]["served_source_false_count"] == 0
    assert body["by_validator"][1]["served_source_true_count"] == 1
    assert body["by_validator"][1]["served_source_false_count"] == 1
    assert all(len(row["validator_hotkey_hash"]) == 12 for row in body["by_validator"])

    assert narrow.status_code == 200, narrow.text
    assert narrow.json()["total_fetches"] == 2
    assert narrow.json()["served_source_true_count"] == 2


async def test_source_release_evidence_absence_is_not_private_proof(
    app: FastAPI, maker: async_sessionmaker[AsyncSession]
) -> None:
    _install(app, maker)
    candidate_id, source_id = await _seed(maker)
    path = f"/api/v1/admin/agents/{source_id}/source-release-evidence"
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.get(
            path, params={"candidate_agent_id": str(candidate_id)}, headers=_HEADERS
        )
        assert response.status_code == 200
        body = response.json()
        assert body["publication_evidence_at"] is None
        assert body["exact_sha_public_handoff_count"] == 0
        assert body["publication_proven_by_reference_time"] is False
        assert body["absence_proves_nonpublication"] is False
        assert "fail-open" in body["limitations"]
        assert (await client.get(path)).status_code in {401, 403}
        assert (
            await client.get(
                path, params={"candidate_agent_id": str(uuid4())}, headers=_HEADERS
            )
        ).status_code == 404
        assert (
            await client.get(
                f"/api/v1/admin/agents/{uuid4()}/source-release-evidence",
                headers=_HEADERS,
            )
        ).status_code == 404


@pytest.fixture
def maker(
    session_maker: async_sessionmaker[AsyncSession],
) -> async_sessionmaker[AsyncSession]:
    """Local alias for the root Postgres ``session_maker``."""
    return session_maker


def _install(app: FastAPI, maker: async_sessionmaker[AsyncSession]) -> None:
    app.state.config = replace(app.state.config, admin_api_token=_TOKEN)

    async def _session() -> AsyncIterator[AsyncSession]:
        async with maker() as session:
            yield session

    app.dependency_overrides[get_session] = _session


async def _seed(
    maker: async_sessionmaker[AsyncSession],
    *,
    opened_at: datetime = _T0,
) -> tuple[UUID, UUID]:
    original_id, agent_id, review_id = uuid4(), uuid4(), uuid4()
    async with maker() as session, session.begin():
        session.add_all(
            [
                Agent(
                    agent_id=original_id,
                    miner_hotkey="5Original",
                    name="original",
                    sha256=original_id.hex * 2,
                    status=AgentStatus.SCORED,
                    created_at=_T0 - timedelta(hours=1),
                ),
                Agent(
                    agent_id=agent_id,
                    miner_hotkey="5Held",
                    name="held",
                    sha256=agent_id.hex * 2,
                    status=AgentStatus.ATH_PENDING_REVIEW,
                    duplicate_of=original_id,
                    review_reason="legacy near-copy signal",
                    screening_policy_version=8,
                    created_at=_T0,
                ),
                AthReview(
                    review_id=review_id,
                    agent_id=agent_id,
                    status="pending",
                    opened_at=opened_at,
                    original_duplicate_of=original_id,
                    original_reason="legacy near-copy signal",
                    original_policy_version=8,
                    original_evidence={
                        "content_fingerprint_version": 1,
                        "structural_fingerprint_version": 1,
                        "prompt_fingerprint_version": "p1",
                    },
                    algorithm_provenance={
                        "reference_provenance": "legacy",
                        "backfilled": True,
                    },
                ),
            ]
        )
    return agent_id, original_id


async def _score_review_for_generation(
    maker: async_sessionmaker[AsyncSession],
    *,
    agent_id: UUID,
    bench_version: int,
) -> None:
    async with maker() as session, session.begin():
        session.add(
            Score(
                agent_id=agent_id,
                validator_hotkey=f"validator-v{bench_version}",
                run_id=f"generation-{bench_version}",
                signature=None,
                seed=bench_version,
                bench_version=bench_version,
                composite=0.8,
                tool_mean=0.8,
                memory_mean=0.8,
                median_ms=100,
                n=114,
                details={"bench_version": bench_version},
                generated_at=_T0,
            )
        )


async def _activate_generation(
    maker: async_sessionmaker[AsyncSession], *, bench_version: int
) -> None:
    async with maker() as session, session.begin():
        session.add(
            BenchmarkRollout(
                rollout_id=uuid4(),
                from_version=bench_version - 1,
                desired_version=bench_version,
                status="activated",
                cohort_size=5,
                created_at=_T0 - timedelta(hours=2),
                activated_at=_T0 - timedelta(hours=1),
            )
        )


def _fingerprint(prefix: str, *, corpus: str = _CORPUS_ID) -> dict:
    values = [f"{prefix}{i:015x}" for i in range(12)]
    return {"v": 2, "corpus": corpus, "k": 256, "card": 12, "m": values}


async def _add_finalized_scores(
    maker: async_sessionmaker[AsyncSession], *, agent_ids: tuple[UUID, UUID]
) -> None:
    """Give both sides of the pair a quorum in the era the ledger is reading.

    The dedicated ``/current-comparison`` endpoint reads through
    ``list_scores_for_agent``, which filters to ``active_bench_version()``. On
    an empty database that answers ``DEFAULT_BENCH_VERSION`` (2), so scores
    written at the current era would simply not be seen and the endpoint would
    fail closed with a 409. This used to line up by accident -- the ``Score``
    model defaulted to 2 as well -- and stopped lining up when the retired-era
    floor moved that default to v7. Recording the v6 -> v7 activation puts the
    ledger's authority where production's is, so the pair is compared instead
    of being reported unavailable.
    """
    async with maker() as session, session.begin():
        session.add(
            BenchmarkRollout(
                rollout_id=uuid4(),
                from_version=MIN_SCOREABLE_BENCH_VERSION - 1,
                desired_version=MIN_SCOREABLE_BENCH_VERSION,
                status="activated",
                cohort_size=5,
                created_at=_T0 - timedelta(days=1),
                activated_at=_T0 - timedelta(hours=1),
            )
        )
        for agent_id in agent_ids:
            for index, composite in enumerate((0.79, 0.80, 0.81)):
                session.add(
                    Score(
                        agent_id=agent_id,
                        validator_hotkey=f"validator-{index}",
                        run_id=f"run-{index}",
                        signature=None,
                        seed=7,
                        bench_version=MIN_SCOREABLE_BENCH_VERSION,
                        composite=composite,
                        tool_mean=composite,
                        memory_mean=composite,
                        median_ms=100 + index,
                        n=114,
                        details={"bench_version": MIN_SCOREABLE_BENCH_VERSION},
                        generated_at=_T0 + timedelta(minutes=index),
                    )
                )


async def _seed_current_comparison(
    maker: async_sessionmaker[AsyncSession],
    *,
    reference_corpus: str = _CORPUS_ID,
) -> tuple[UUID, UUID]:
    agent_id, original_id = await _seed(maker)
    async with maker() as session, session.begin():
        candidate = await session.get(Agent, agent_id)
        reference = await session.get(Agent, original_id)
        assert candidate is not None and reference is not None
        candidate.content_fingerprint = _fingerprint("c")
        reference.content_fingerprint = _fingerprint("r", corpus=reference_corpus)
        candidate.size_bytes = 500_001
        reference.size_bytes = 500_000
        # The endpoint must use AthReview.original_duplicate_of, not this mutable
        # field, when it reconstructs current comparison evidence.
        candidate.duplicate_of = None
    await _add_finalized_scores(maker, agent_ids=(agent_id, original_id))
    return agent_id, original_id


async def _seed_scored_agent(
    maker: async_sessionmaker[AsyncSession],
    *,
    score_count: int = 3,
    status: AgentStatus = AgentStatus.SCORED,
) -> tuple[UUID, str]:
    agent_id = uuid4()
    sha256 = agent_id.hex * 2
    async with maker() as session, session.begin():
        session.add(
            Agent(
                agent_id=agent_id,
                miner_hotkey="5Benchmax",
                name="benchmax",
                sha256=sha256,
                status=status,
                screening_policy_version=8,
                created_at=_T0,
            )
        )
        for index in range(score_count):
            session.add(
                Score(
                    agent_id=agent_id,
                    validator_hotkey=f"validator-{index}",
                    run_id=f"manual-hold-run-{index}",
                    signature=None,
                    seed=7,
                    composite=0.97,
                    tool_mean=0.97,
                    memory_mean=0.90,
                    median_ms=100,
                    n=114,
                    details={"bench_version": MIN_SCOREABLE_BENCH_VERSION},
                    generated_at=_T0 + timedelta(minutes=index),
                )
            )
    return agent_id, sha256


async def test_manual_open_holds_exact_scored_artifact_and_removes_it_from_ledger(
    app: FastAPI, client: httpx.AsyncClient, maker: async_sessionmaker[AsyncSession]
) -> None:
    agent_id, sha256 = await _seed_scored_agent(maker)
    _install(app, maker)
    payload = {
        "expected_sha256": sha256,
        "expected_score_count": 3,
        "reason": "Deterministic benchmark-family routing requires ATH review",
    }

    response = await client.post(
        f"/api/v1/admin/copy-reviews/{agent_id}/open",
        json=payload,
        headers=_HEADERS,
    )

    assert response.status_code == 200
    body = response.json()
    assert body["agent_status"] == AgentStatus.ATH_PENDING_REVIEW
    assert body["idempotent"] is False
    assert body["review"]["original"]["review_kind"] == "benchmark_overfit"
    assert body["review"]["original"]["duplicate_of"] is None
    retry = await client.post(
        f"/api/v1/admin/copy-reviews/{agent_id}/open",
        json=payload,
        headers=_HEADERS,
    )
    assert retry.status_code == 200 and retry.json()["idempotent"] is True

    audit = await client.get(
        f"/api/v1/admin/copy-reviews/{agent_id}/audit", headers=_HEADERS
    )
    assert audit.status_code == 200
    audit_body = audit.json()
    assert audit_body["review"]["review_id"] == body["review"]["review_id"]
    assert audit_body["review"]["original"]["review_kind"] == "benchmark_overfit"
    assert audit_body["review"]["original"]["reason"] == payload["reason"]
    assert {key: value for key, value in audit_body.items() if key != "review"} == {
        "agent_status": AgentStatus.ATH_PENDING_REVIEW,
        "held_artifact_sha256": sha256,
        "held_score_count": 3,
        "previous_status": AgentStatus.SCORED,
        "opened_by": "operator",
        "action_history": [],
    }

    async with maker() as session:
        agent = await session.get(Agent, agent_id)
        review = await session.scalar(
            select(AthReview).where(AthReview.agent_id == agent_id)
        )
        ledger = await list_eligible_ledger(session)
        assert agent is not None and review is not None
        assert agent.status == AgentStatus.ATH_PENDING_REVIEW
        assert agent.review_reason == payload["reason"]
        assert review.original_evidence["sha256"] == sha256
        assert review.original_evidence["score_count"] == 3
        assert review.algorithm_provenance["opened_by"] == "operator"
        assert all(row.agent_id != agent_id for row in ledger)


@pytest.mark.parametrize(
    ("field", "value", "detail"),
    [
        ("expected_sha256", "0" * 64, "artifact sha256 changed"),
        ("expected_score_count", 2, "score count changed"),
    ],
)
async def test_manual_open_rejects_stale_identity_guards(
    app: FastAPI,
    client: httpx.AsyncClient,
    maker: async_sessionmaker[AsyncSession],
    field: str,
    value: str | int,
    detail: str,
) -> None:
    agent_id, sha256 = await _seed_scored_agent(maker)
    _install(app, maker)
    payload: dict[str, object] = {
        "expected_sha256": sha256,
        "expected_score_count": 3,
        "reason": "Manual benchmark-overfit review",
    }
    payload[field] = value

    response = await client.post(
        f"/api/v1/admin/copy-reviews/{agent_id}/open",
        json=payload,
        headers=_HEADERS,
    )

    assert response.status_code == 409
    assert detail in response.text
    async with maker() as session:
        agent = await session.get(Agent, agent_id)
        assert agent is not None and agent.status == AgentStatus.SCORED
        assert (
            await session.scalar(
                select(AthReview).where(AthReview.agent_id == agent_id)
            )
            is None
        )


async def test_clearing_manual_hold_restores_live_status(
    app: FastAPI, client: httpx.AsyncClient, maker: async_sessionmaker[AsyncSession]
) -> None:
    agent_id, sha256 = await _seed_scored_agent(maker, status=AgentStatus.LIVE)
    _install(app, maker)
    opened = await client.post(
        f"/api/v1/admin/copy-reviews/{agent_id}/open",
        json={
            "expected_sha256": sha256,
            "expected_score_count": 3,
            "reason": "Manual benchmark-overfit review",
        },
        headers=_HEADERS,
    )
    assert opened.status_code == 200

    resolved = await client.post(
        f"/api/v1/admin/copy-reviews/{agent_id}/resolve",
        json={"resolution": "clear", "reason": "General behavior confirmed"},
        headers=_HEADERS,
    )

    assert resolved.status_code == 200
    assert resolved.json()["agent_status"] == AgentStatus.LIVE


async def test_detailed_manual_hold_reasons_are_preserved_without_truncation(
    app: FastAPI, client: httpx.AsyncClient, maker: async_sessionmaker[AsyncSession]
) -> None:
    agent_id, sha256 = await _seed_scored_agent(maker)
    _install(app, maker)
    hold_reason = "Detailed source evidence for the hold. " + "h" * 1_000
    resolution_reason = (
        "Detailed adjudication evidence for the decision. " + "r" * 1_000
    )

    opened = await client.post(
        f"/api/v1/admin/copy-reviews/{agent_id}/open",
        json={
            "expected_sha256": sha256,
            "expected_score_count": 3,
            "reason": hold_reason,
        },
        headers=_HEADERS,
    )
    assert opened.status_code == 200
    assert opened.json()["review"]["original"]["reason"] == hold_reason

    resolved = await client.post(
        f"/api/v1/admin/copy-reviews/{agent_id}/resolve",
        json={"resolution": "clear", "reason": resolution_reason},
        headers=_HEADERS,
    )
    assert resolved.status_code == 200
    assert resolved.json()["review"]["resolution_reason"] == resolution_reason

    audit = await client.get(
        f"/api/v1/admin/copy-reviews/{agent_id}/audit", headers=_HEADERS
    )
    assert audit.status_code == 200
    assert audit.json()["action_history"][-1]["reason"] == resolution_reason

    async with maker() as session:
        agent = await session.get(Agent, agent_id)
        review = await session.scalar(
            select(AthReview).where(AthReview.agent_id == agent_id)
        )
        assert agent is not None and review is not None
        assert agent.review_reason == hold_reason
        assert review.resolution_reason == resolution_reason


async def test_resolved_review_reopens_without_rewriting_original_evidence(
    app: FastAPI, client: httpx.AsyncClient, maker: async_sessionmaker[AsyncSession]
) -> None:
    agent_id, sha256 = await _seed_scored_agent(maker, status=AgentStatus.LIVE)
    _install(app, maker)
    first_reason = "Deterministic benchmark-family routing"
    opened = await client.post(
        f"/api/v1/admin/copy-reviews/{agent_id}/open",
        json={
            "expected_sha256": sha256,
            "expected_score_count": 3,
            "reason": first_reason,
        },
        headers=_HEADERS,
    )
    assert opened.status_code == 200
    review_id = UUID(opened.json()["review"]["review_id"])
    initial_opened_at = datetime.fromisoformat(opened.json()["review"]["opened_at"])
    assert opened.json()["reopened"] is False
    cleared = await client.post(
        f"/api/v1/admin/copy-reviews/{agent_id}/resolve",
        json={"resolution": "clear", "reason": "Initial source review cleared it"},
        headers=_HEADERS,
    )
    assert cleared.status_code == 200

    reopen_payload = {
        "expected_sha256": sha256,
        "expected_score_count": 3,
        "reason": "New benchmark-overfit evidence requires another review",
    }
    reopened = await client.post(
        f"/api/v1/admin/copy-reviews/{agent_id}/open",
        json=reopen_payload,
        headers=_HEADERS,
    )
    assert reopened.status_code == 200
    assert reopened.json()["reopened"] is True
    assert reopened.json()["idempotent"] is False
    assert reopened.json()["review"]["review_id"] == str(review_id)
    # The active reason is the reconsideration; the reason the hold was first
    # opened with is preserved beside it, labelled as what it is.
    reopened_hold = reopened.json()["review"]["original"]
    assert reopened_hold["reason"] == reopen_payload["reason"]
    assert reopened_hold["reason_source"] == "reconsideration"
    assert reopened_hold["superseded_reason"] == first_reason
    assert reopened_hold["superseded_resolution"] == "clear"
    retry = await client.post(
        f"/api/v1/admin/copy-reviews/{agent_id}/open",
        json=reopen_payload,
        headers=_HEADERS,
    )
    assert retry.status_code == 200
    assert retry.json()["idempotent"] is True
    assert retry.json()["reopened"] is True

    audit = await client.get(
        f"/api/v1/admin/copy-reviews/{agent_id}/audit", headers=_HEADERS
    )
    assert audit.status_code == 200
    assert [event["action"] for event in audit.json()["action_history"]] == [
        "clear",
        "reopen",
    ]
    assert audit.json()["action_history"][1] == {
        "action": "reopen",
        "reason": reopen_payload["reason"],
        "actor": "operator",
        "created_at": audit.json()["action_history"][1]["created_at"],
        "previous_status": "live",
        "artifact_sha256": sha256,
        "score_count": 3,
        "reconciled_quarantine_ids": [],
    }

    recleared = await client.post(
        f"/api/v1/admin/copy-reviews/{agent_id}/resolve",
        json={"resolution": "clear", "reason": "Second review also cleared it"},
        headers=_HEADERS,
    )
    assert recleared.status_code == 200
    assert recleared.json()["agent_status"] == AgentStatus.LIVE
    async with maker() as session:
        review = await session.scalar(
            select(AthReview).where(AthReview.agent_id == agent_id)
        )
        actions = list(
            await session.scalars(
                select(AthReviewAction).where(AthReviewAction.review_id == review_id)
            )
        )
        assert review is not None and review.original_reason == first_reason
        assert review.opened_at.replace(tzinfo=UTC) == initial_opened_at
        assert review.reopened_at is not None and review.reopened_at > review.opened_at
        assert len(actions) == 3


@pytest.mark.parametrize(
    "previous_status",
    [
        AgentStatus.SCORED,
    ],
)
async def test_rejected_review_reopens_and_clear_restores_previous_status(
    app: FastAPI,
    client: httpx.AsyncClient,
    maker: async_sessionmaker[AsyncSession],
    previous_status: AgentStatus,
) -> None:
    agent_id, sha256 = await _seed_scored_agent(maker, status=previous_status)
    _install(app, maker)
    opened = await client.post(
        f"/api/v1/admin/copy-reviews/{agent_id}/open",
        json={
            "expected_sha256": sha256,
            "expected_score_count": 3,
            "reason": "Manual benchmark-overfit review",
        },
        headers=_HEADERS,
    )
    assert opened.status_code == 200
    rejected = await client.post(
        f"/api/v1/admin/copy-reviews/{agent_id}/resolve",
        json={"resolution": "reject", "reason": "Initial review rejected it"},
        headers=_HEADERS,
    )
    assert rejected.status_code == 200
    assert rejected.json()["agent_status"] == AgentStatus.BANNED

    reopen_payload = {
        "expected_sha256": sha256,
        "expected_score_count": 3,
        "reason": "Operator reconsideration requires a guarded reversal",
    }
    reopened = await client.post(
        f"/api/v1/admin/copy-reviews/{agent_id}/open",
        json=reopen_payload,
        headers=_HEADERS,
    )
    assert reopened.status_code == 200
    assert reopened.json()["reopened"] is True
    assert reopened.json()["idempotent"] is False
    assert reopened.json()["agent_status"] == AgentStatus.ATH_PENDING_REVIEW

    retry = await client.post(
        f"/api/v1/admin/copy-reviews/{agent_id}/open",
        json=reopen_payload,
        headers=_HEADERS,
    )
    assert retry.status_code == 200
    assert retry.json()["idempotent"] is True

    audit = await client.get(
        f"/api/v1/admin/copy-reviews/{agent_id}/audit", headers=_HEADERS
    )
    assert audit.status_code == 200
    assert [event["action"] for event in audit.json()["action_history"]] == [
        "reject",
        "reopen",
    ]
    assert audit.json()["action_history"][1]["previous_status"] == previous_status

    cleared = await client.post(
        f"/api/v1/admin/copy-reviews/{agent_id}/resolve",
        json={
            "resolution": "clear",
            "reason": "Reconsideration found no current-policy violation",
        },
        headers=_HEADERS,
    )
    assert cleared.status_code == 200
    assert cleared.json()["agent_status"] == previous_status
    async with maker() as session:
        agent = await session.get(Agent, agent_id)
        scores = list(
            await session.scalars(select(Score).where(Score.agent_id == agent_id))
        )
        assert agent is not None and agent.status == previous_status
        assert len(scores) == 3


async def test_reopened_queue_row_shows_the_reconsideration_not_the_withdrawn_reject(
    app: FastAPI, client: httpx.AsyncClient, maker: async_sessionmaker[AsyncSession]
) -> None:
    """A pending appeal must not advertise the finding that was withdrawn.

    Reproduces the lets_635 v1 report: ``get_ath_review`` showed ``pending``
    and carried the corrective reopen reason in action history while the
    operator queue still published the original I5 REJECT prose as the live
    ``hold.reason``, which reads as an active violation finding.
    """
    agent_id, sha256 = await _seed_scored_agent(maker)
    _install(app, maker)
    hold_reason = "Deferred source review qualified this submission for I5 inspection"
    reject_reason = "Reject under policy v13 for I5: benchmark-shaped answer assembly"
    reopen_reason = "I5 rejection withdrawn as unsupported; reconsidering under v13"
    guards = {"expected_sha256": sha256, "expected_score_count": 3}

    assert (
        await client.post(
            f"/api/v1/admin/copy-reviews/{agent_id}/open",
            json={**guards, "reason": hold_reason},
            headers=_HEADERS,
        )
    ).status_code == 200
    assert (
        await client.post(
            f"/api/v1/admin/copy-reviews/{agent_id}/resolve",
            json={"resolution": "reject", "reason": reject_reason},
            headers=_HEADERS,
        )
    ).status_code == 200
    assert (
        await client.post(
            f"/api/v1/admin/copy-reviews/{agent_id}/open",
            json={**guards, "reason": reopen_reason},
            headers=_HEADERS,
        )
    ).status_code == 200

    # The queue exactly as Backroom's get_screening_review_queue asks for it.
    queue = await client.get(
        "/api/v1/admin/copy-reviews?status=pending&generation=all",
        headers=_HEADERS,
    )
    assert queue.status_code == 200
    row = next(
        item for item in queue.json()["items"] if item["agent_id"] == str(agent_id)
    )
    hold = row["original"]
    assert hold["reason"] == reopen_reason
    assert hold["reason_source"] == "reconsideration"
    assert hold["superseded_reason"] == hold_reason
    assert hold["superseded_resolution"] == "reject"
    assert hold["superseded_resolution_reason"] == reject_reason
    assert hold["superseded_at"] is not None
    # Nothing on a pending row may read as a live decision.
    assert row["status"] == "pending"
    assert row["resolution"] is None and row["resolution_reason"] is None
    assert reject_reason not in (hold["reason"] or "")

    detail = await client.get(
        f"/api/v1/admin/copy-reviews/{agent_id}", headers=_HEADERS
    )
    assert detail.status_code == 200
    assert detail.json()["original"] == hold

    audit = await client.get(
        f"/api/v1/admin/copy-reviews/{agent_id}/audit", headers=_HEADERS
    )
    assert audit.status_code == 200
    assert audit.json()["review"]["original"] == hold
    # History is preserved verbatim, not rewritten, on both sides.
    assert [event["action"] for event in audit.json()["action_history"]] == [
        "reject",
        "reopen",
    ]
    assert audit.json()["action_history"][0]["reason"] == reject_reason
    assert audit.json()["action_history"][1]["reason"] == reopen_reason
    async with maker() as session:
        review = await session.scalar(
            select(AthReview).where(AthReview.agent_id == agent_id)
        )
        agent = await session.get(Agent, agent_id)
        assert review is not None and agent is not None
        # The immutable columns the lifecycle guards compare are untouched.
        assert review.original_reason == hold_reason
        assert agent.review_reason == hold_reason


async def test_active_rejection_and_open_hold_keep_their_own_reason(
    app: FastAPI, client: httpx.AsyncClient, maker: async_sessionmaker[AsyncSession]
) -> None:
    """The unreopened cases must be byte-identical to before this projection."""
    agent_id, sha256 = await _seed_scored_agent(maker)
    _install(app, maker)
    hold_reason = "Manual benchmark-overfit review of the champion artifact"
    assert (
        await client.post(
            f"/api/v1/admin/copy-reviews/{agent_id}/open",
            json={
                "expected_sha256": sha256,
                "expected_score_count": 3,
                "reason": hold_reason,
            },
            headers=_HEADERS,
        )
    ).status_code == 200

    queue = await client.get(
        "/api/v1/admin/copy-reviews?status=pending&generation=all",
        headers=_HEADERS,
    )
    row = next(
        item for item in queue.json()["items"] if item["agent_id"] == str(agent_id)
    )
    assert row["original"]["reason"] == hold_reason
    assert row["original"]["reason_source"] == "original_hold"
    assert row["original"]["superseded_reason"] is None
    assert row["original"]["superseded_resolution"] is None
    assert row["original"]["superseded_resolution_reason"] is None
    assert row["original"]["superseded_at"] is None

    reject_reason = "Reject under policy v13 for I5: transform-audited overfit"
    rejected = await client.post(
        f"/api/v1/admin/copy-reviews/{agent_id}/resolve",
        json={"resolution": "reject", "reason": reject_reason},
        headers=_HEADERS,
    )
    assert rejected.status_code == 200
    resolved = rejected.json()["review"]
    assert resolved["resolution"] == "reject"
    assert resolved["resolution_reason"] == reject_reason
    assert resolved["original"]["reason"] == hold_reason
    assert resolved["original"]["reason_source"] == "original_hold"
    assert resolved["original"]["superseded_reason"] is None


async def test_rejected_score_finalization_copy_hold_reopens_without_previous_status(
    app: FastAPI, client: httpx.AsyncClient, maker: async_sessionmaker[AsyncSession]
) -> None:
    """Auto-copy holds at quorum never stored previous_status.

    A later owner-link or operator voucher must still be able to reopen the
    rejected row and restore scored, rather than 409 and force a resubmit.
    """
    agent_id, original_id = await _seed(maker)
    _install(app, maker)
    async with maker() as session:
        agent = await session.get(Agent, agent_id)
        assert agent is not None
        sha256 = agent.sha256
    await _add_finalized_scores(maker, agent_ids=(agent_id, original_id))

    rejected = await client.post(
        f"/api/v1/admin/copy-reviews/{agent_id}/resolve",
        json={"resolution": "reject", "reason": "Third-party clone pending owner-link"},
        headers=_HEADERS,
    )
    assert rejected.status_code == 200
    assert rejected.json()["agent_status"] == AgentStatus.BANNED

    reopen_payload = {
        "expected_sha256": sha256,
        "expected_score_count": 3,
        "reason": "Signed owner-link proves same operator; reopen for engine review",
    }
    reopened = await client.post(
        f"/api/v1/admin/copy-reviews/{agent_id}/open",
        json=reopen_payload,
        headers=_HEADERS,
    )
    assert reopened.status_code == 200
    assert reopened.json()["reopened"] is True
    assert reopened.json()["agent_status"] == AgentStatus.ATH_PENDING_REVIEW

    audit = await client.get(
        f"/api/v1/admin/copy-reviews/{agent_id}/audit", headers=_HEADERS
    )
    assert audit.status_code == 200
    assert audit.json()["action_history"][-1]["previous_status"] == AgentStatus.SCORED

    cleared = await client.post(
        f"/api/v1/admin/copy-reviews/{agent_id}/resolve",
        json={
            "resolution": "clear",
            "reason": "Same-owner after owner-link; no current-policy violation",
        },
        headers=_HEADERS,
    )
    assert cleared.status_code == 200
    assert cleared.json()["agent_status"] == AgentStatus.SCORED
    async with maker() as session:
        agent = await session.get(Agent, agent_id)
        assert agent is not None and agent.status == AgentStatus.SCORED


async def test_reject_expires_live_retest_leases(
    app: FastAPI, client: httpx.AsyncClient, maker: async_sessionmaker[AsyncSession]
) -> None:
    agent_id, sha256 = await _seed_scored_agent(maker)
    _install(app, maker)
    opened = await client.post(
        f"/api/v1/admin/copy-reviews/{agent_id}/open",
        json={
            "expected_sha256": sha256,
            "expected_score_count": 3,
            "reason": "Manual benchmark-overfit review",
        },
        headers=_HEADERS,
    )
    assert opened.status_code == 200
    async with maker() as session, session.begin():
        session.add(
            ValidatorTicket(
                agent_id=agent_id,
                validator_hotkey="5RetestValidator",
                slot_id="slot-0",
                status=TicketStatus.ISSUED,
                purpose=TicketPurpose.CONTINUAL_RETEST,
                purpose_revision=1,
                issued_at=datetime.now(UTC),
                deadline=datetime.now(UTC) + timedelta(hours=7),
                bench_version=MIN_SCOREABLE_BENCH_VERSION,
                attempt_count=1,
            )
        )
    rejected = await client.post(
        f"/api/v1/admin/copy-reviews/{agent_id}/resolve",
        json={"resolution": "reject", "reason": "Family compiler on served /run"},
        headers=_HEADERS,
    )
    assert rejected.status_code == 200
    assert rejected.json()["agent_status"] == AgentStatus.BANNED
    async with maker() as session:
        ticket = await session.get(
            ValidatorTicket,
            (agent_id, MIN_SCOREABLE_BENCH_VERSION, "5RetestValidator"),
        )
        agent = await session.get(Agent, agent_id)
    assert agent is not None and agent.status == AgentStatus.BANNED
    assert ticket is not None
    assert ticket.status == TicketStatus.EXPIRED


async def test_resolved_clear_does_not_reopen_an_unrelated_ban(
    app: FastAPI, client: httpx.AsyncClient, maker: async_sessionmaker[AsyncSession]
) -> None:
    agent_id, sha256 = await _seed_scored_agent(maker)
    _install(app, maker)
    opened = await client.post(
        f"/api/v1/admin/copy-reviews/{agent_id}/open",
        json={
            "expected_sha256": sha256,
            "expected_score_count": 3,
            "reason": "Manual benchmark-overfit review",
        },
        headers=_HEADERS,
    )
    assert opened.status_code == 200
    cleared = await client.post(
        f"/api/v1/admin/copy-reviews/{agent_id}/resolve",
        json={"resolution": "clear", "reason": "Initial evidence was clear"},
        headers=_HEADERS,
    )
    assert cleared.status_code == 200
    async with maker() as session, session.begin():
        agent = await session.get(Agent, agent_id)
        assert agent is not None
        agent.status = AgentStatus.BANNED

    response = await client.post(
        f"/api/v1/admin/copy-reviews/{agent_id}/open",
        json={
            "expected_sha256": sha256,
            "expected_score_count": 3,
            "reason": "This unrelated ban must remain in force",
        },
        headers=_HEADERS,
    )
    assert response.status_code == 409
    assert "agent is banned" in response.text


async def test_list_is_bounded_oldest_first_and_private(
    app: FastAPI, client: httpx.AsyncClient, maker: async_sessionmaker[AsyncSession]
) -> None:
    await _seed(maker, opened_at=_T0 + timedelta(hours=1))
    oldest, _ = await _seed(maker, opened_at=_T0)
    _install(app, maker)
    response = await client.get(
        "/api/v1/admin/copy-reviews?generation=all&limit=1&offset=0",
        headers=_HEADERS,
    )
    assert response.status_code == 200
    body = response.json()
    assert (body["count"], body["limit"], body["offset"]) == (2, 1, 0)
    assert body["items"][0]["agent_id"] == str(oldest)
    serialized = response.text.lower()
    assert "sha256" not in serialized and '"m":' not in serialized


async def _publish_reference(
    maker: async_sessionmaker[AsyncSession], reference_id: UUID, *, at: datetime
) -> None:
    """Record an exact-SHA unauthenticated public fetch of ``reference_id``."""
    async with maker() as session, session.begin():
        session.add(
            ArtifactFetchAudit(
                agent_id=reference_id,
                artifact_sha256=reference_id.hex * 2,
                requester_kind="public",
                requester_id=None,
                endpoint="public.agent_artifact",
                fetched_at=at,
                source_ip="192.0.2.1",
                detail={},
            )
        )


async def test_public_reference_holds_sort_first_and_carry_the_release(
    app: FastAPI, client: httpx.AsyncClient, maker: async_sessionmaker[AsyncSession]
) -> None:
    """SN-499: a fork of a public release is ruled before older private matches."""
    oldest_private, _ = await _seed(maker, opened_at=_T0)
    newer_public, public_reference = await _seed(
        maker, opened_at=_T0 + timedelta(hours=2)
    )
    late_public, late_reference = await _seed(maker, opened_at=_T0 + timedelta(hours=1))
    await _publish_reference(maker, public_reference, at=_T0 - timedelta(minutes=5))
    # Published only after the held upload: not public when the miner forked.
    await _publish_reference(maker, late_reference, at=_T0 + timedelta(hours=3))
    _install(app, maker)

    ordered = await client.get(
        "/api/v1/admin/copy-reviews",
        params={
            "status": "pending",
            "generation": "all",
            "order": "public_reference_first",
        },
        headers=_HEADERS,
    )
    assert ordered.status_code == 200, ordered.text
    body = ordered.json()
    assert body["order"] == "public_reference_first"
    assert [item["agent_id"] for item in body["items"]] == [
        str(newer_public),
        str(oldest_private),
        str(late_public),
    ]
    first = body["items"][0]["original"]["reference_public_release"]
    assert first["reference_agent_id"] == str(public_reference)
    assert first["public_before_upload"] is True
    assert first["source"] == "derived"
    late = body["items"][2]["original"]["reference_public_release"]
    assert late["public_before_upload"] is False
    assert late["published_at"] is not None

    paged = await client.get(
        "/api/v1/admin/copy-reviews",
        params={
            "status": "pending",
            "generation": "all",
            "order": "public_reference_first",
            "limit": 1,
            "offset": 1,
        },
        headers=_HEADERS,
    )
    assert [item["agent_id"] for item in paged.json()["items"]] == [str(oldest_private)]

    # The default order is unchanged: oldest first, still annotated.
    default = await client.get(
        "/api/v1/admin/copy-reviews?generation=all", headers=_HEADERS
    )
    assert [item["agent_id"] for item in default.json()["items"]] == [
        str(oldest_private),
        str(late_public),
        str(newer_public),
    ]
    assert default.json()["order"] == "oldest"
    assert (
        default.json()["items"][0]["original"]["reference_public_release"][
            "public_before_upload"
        ]
        is False
    )


async def test_recorded_reference_release_wins_over_derivation(
    app: FastAPI, client: httpx.AsyncClient, maker: async_sessionmaker[AsyncSession]
) -> None:
    held, reference = await _seed(maker)
    async with maker() as session, session.begin():
        review = await session.scalar(
            select(AthReview).where(AthReview.agent_id == held)
        )
        assert review is not None
        review.algorithm_provenance = {
            **review.algorithm_provenance,
            "reference_public_release": {
                "reference_agent_id": str(reference),
                "published_at": (_T0 - timedelta(days=1)).isoformat(),
                "public_before_upload": True,
            },
        }
    _install(app, maker)
    response = await client.get(
        f"/api/v1/admin/copy-reviews/{held}/audit", headers=_HEADERS
    )
    assert response.status_code == 200, response.text
    release = response.json()["review"]["original"]["reference_public_release"]
    assert release["source"] == "recorded"
    assert release["public_before_upload"] is True


async def test_public_reference_order_is_for_the_pending_queue_only(
    app: FastAPI, client: httpx.AsyncClient, maker: async_sessionmaker[AsyncSession]
) -> None:
    _install(app, maker)
    response = await client.get(
        "/api/v1/admin/copy-reviews",
        params={"status": "all", "order": "public_reference_first"},
        headers=_HEADERS,
    )
    assert response.status_code == 400


async def _set_review_kind(
    maker: async_sessionmaker[AsyncSession], *, agent_id: UUID, review_kind: str
) -> None:
    async with maker() as session, session.begin():
        review = (
            await session.scalars(
                select(AthReview).where(AthReview.agent_id == agent_id)
            )
        ).one()
        review.algorithm_provenance = dict(review.algorithm_provenance) | {
            "review_kind": review_kind
        }


async def test_list_filters_by_review_kind_without_hiding_legacy_copy_holds(
    app: FastAPI, client: httpx.AsyncClient, maker: async_sessionmaker[AsyncSession]
) -> None:
    """A kind filter must agree with the kind the rows report.

    ``review_kind`` lives in ``algorithm_provenance`` and postdates the holds it
    describes, so the oldest rows carry no key and the list renders them as
    ``copy``. A filter matching only the literal string would drop exactly
    those rows while every row it returned still said ``copy`` -- an omission
    with nothing on its face to reveal it.
    """
    legacy_copy, _ = await _seed(maker, opened_at=_T0)
    deferred, _ = await _seed(maker, opened_at=_T0 + timedelta(hours=1))
    overfit, _ = await _seed(maker, opened_at=_T0 + timedelta(hours=2))
    explicit_copy, _ = await _seed(maker, opened_at=_T0 + timedelta(hours=3))
    await _set_review_kind(
        maker, agent_id=deferred, review_kind="deferred_source_review"
    )
    await _set_review_kind(maker, agent_id=overfit, review_kind="benchmark_overfit")
    await _set_review_kind(maker, agent_id=explicit_copy, review_kind="copy")
    _install(app, maker)

    async def _agent_ids(query: str) -> list[str]:
        response = await client.get(
            f"/api/v1/admin/copy-reviews?generation=all&{query}", headers=_HEADERS
        )
        assert response.status_code == 200
        return [item["agent_id"] for item in response.json()["items"]]

    assert await _agent_ids("review_kind=deferred_source_review") == [str(deferred)]
    assert await _agent_ids("review_kind=benchmark_overfit") == [str(overfit)]
    assert await _agent_ids("review_kind=copy") == [
        str(legacy_copy),
        str(explicit_copy),
    ]
    assert len(await _agent_ids("limit=200")) == 4

    filtered = await client.get(
        "/api/v1/admin/copy-reviews?generation=all&review_kind=copy", headers=_HEADERS
    )
    body = filtered.json()
    # count must describe the filtered set, not the table.
    assert body["count"] == 2
    assert body["review_kind"] == "copy"
    assert {item["original"]["review_kind"] for item in body["items"]} == {"copy"}


async def test_list_rows_carry_the_live_agent_status(
    app: FastAPI, client: httpx.AsyncClient, maker: async_sessionmaker[AsyncSession]
) -> None:
    """A pending review whose agent moved on is a stranded hold, not a queue row.

    ``ath_reviews.status`` and ``agents.status`` are separate columns; several
    paths can move the agent and leave the review pending. Without the agent's
    status on the row, a listing cannot distinguish an agent actually waiting
    for adjudication from one that already left the hold -- and ``resolve``
    rejects the second with a 409.
    """
    held, _ = await _seed(maker, opened_at=_T0)
    stranded, _ = await _seed(maker, opened_at=_T0 + timedelta(hours=1))
    async with maker() as session, session.begin():
        agent = await session.get(Agent, stranded)
        assert agent is not None
        agent.status = AgentStatus.SCORED
    _install(app, maker)

    response = await client.get(
        "/api/v1/admin/copy-reviews?generation=all", headers=_HEADERS
    )
    assert response.status_code == 200
    statuses = {
        item["agent_id"]: item["agent_status"] for item in response.json()["items"]
    }
    assert statuses[str(held)] == "ath_pending_review"
    assert statuses[str(stranded)] == "scored"


async def test_list_defaults_to_active_generation_and_filters_count_and_pages(
    app: FastAPI, client: httpx.AsyncClient, maker: async_sessionmaker[AsyncSession]
) -> None:
    historical, _ = await _seed(maker, opened_at=_T0 - timedelta(hours=1))
    active_oldest, _ = await _seed(maker, opened_at=_T0)
    active_newest, _ = await _seed(maker, opened_at=_T0 + timedelta(hours=1))
    await _score_review_for_generation(
        maker, agent_id=historical, bench_version=MIN_SCOREABLE_BENCH_VERSION
    )
    await _score_review_for_generation(
        maker, agent_id=active_oldest, bench_version=MIN_SCOREABLE_BENCH_VERSION + 1
    )
    await _score_review_for_generation(
        maker, agent_id=active_newest, bench_version=MIN_SCOREABLE_BENCH_VERSION + 1
    )
    await _activate_generation(maker, bench_version=MIN_SCOREABLE_BENCH_VERSION + 1)
    _install(app, maker)

    first = await client.get(
        "/api/v1/admin/copy-reviews?limit=1&offset=0", headers=_HEADERS
    )
    second = await client.get(
        "/api/v1/admin/copy-reviews?limit=1&offset=1", headers=_HEADERS
    )
    history = await client.get(
        "/api/v1/admin/copy-reviews?generation=history", headers=_HEADERS
    )
    all_generations = await client.get(
        "/api/v1/admin/copy-reviews?generation=all", headers=_HEADERS
    )

    assert first.status_code == second.status_code == history.status_code == 200
    assert first.json()["generation"] == "active"
    assert first.json()["active_bench_version"] == MIN_SCOREABLE_BENCH_VERSION + 1
    assert first.json()["count"] == second.json()["count"] == 2
    page_ids = [
        first.json()["items"][0]["agent_id"],
        second.json()["items"][0]["agent_id"],
    ]
    assert page_ids == [
        str(active_oldest),
        str(active_newest),
    ]
    assert history.json()["generation"] == "history"
    assert history.json()["count"] == 1
    assert history.json()["items"][0]["agent_id"] == str(historical)
    assert all_generations.json()["count"] == 3


async def test_default_generation_tracks_a_benchmark_authority_bump(
    app: FastAPI, client: httpx.AsyncClient, maker: async_sessionmaker[AsyncSession]
) -> None:
    prior, _ = await _seed(maker)
    current, _ = await _seed(maker, opened_at=_T0 + timedelta(hours=1))
    await _score_review_for_generation(
        maker, agent_id=prior, bench_version=MIN_SCOREABLE_BENCH_VERSION
    )
    await _score_review_for_generation(
        maker, agent_id=current, bench_version=MIN_SCOREABLE_BENCH_VERSION + 1
    )
    await _activate_generation(maker, bench_version=MIN_SCOREABLE_BENCH_VERSION + 1)
    _install(app, maker)

    response = await client.get("/api/v1/admin/copy-reviews", headers=_HEADERS)

    assert response.status_code == 200
    assert response.json()["active_bench_version"] == MIN_SCOREABLE_BENCH_VERSION + 1
    assert response.json()["count"] == 1
    assert response.json()["items"][0]["agent_id"] == str(current)


async def test_rollout_generation_surfaces_target_reviews_without_mixing_history(
    app: FastAPI, client: httpx.AsyncClient, maker: async_sessionmaker[AsyncSession]
) -> None:
    active, _ = await _seed(maker, opened_at=_T0)
    rollout_target, _ = await _seed(maker, opened_at=_T0 + timedelta(hours=1))
    historical, _ = await _seed(maker, opened_at=_T0 + timedelta(hours=2))
    active_version = MIN_SCOREABLE_BENCH_VERSION + 1
    target_version = active_version + 1
    await _score_review_for_generation(
        maker, agent_id=active, bench_version=active_version
    )
    await _score_review_for_generation(
        maker, agent_id=rollout_target, bench_version=target_version
    )
    await _score_review_for_generation(
        maker, agent_id=historical, bench_version=MIN_SCOREABLE_BENCH_VERSION
    )
    await _activate_generation(maker, bench_version=active_version)
    async with maker() as session, session.begin():
        session.add(
            BenchmarkRollout(
                rollout_id=uuid4(),
                from_version=active_version,
                desired_version=target_version,
                status="collecting",
                cohort_size=5,
                created_at=_T0,
            )
        )
    _install(app, maker)

    active_response = await client.get(
        "/api/v1/admin/copy-reviews?generation=active", headers=_HEADERS
    )
    rollout_response = await client.get(
        "/api/v1/admin/copy-reviews?generation=rollout", headers=_HEADERS
    )
    history_response = await client.get(
        "/api/v1/admin/copy-reviews?generation=history", headers=_HEADERS
    )

    assert active_response.status_code == 200
    assert rollout_response.status_code == 200
    assert history_response.status_code == 200
    assert active_response.json()["rollout_bench_version"] == target_version
    assert [item["agent_id"] for item in rollout_response.json()["items"]] == [
        str(rollout_target)
    ]
    assert [item["agent_id"] for item in history_response.json()["items"]] == [
        str(historical)
    ]


async def test_rollout_generation_is_empty_without_open_transition(
    app: FastAPI, client: httpx.AsyncClient, maker: async_sessionmaker[AsyncSession]
) -> None:
    active, _ = await _seed(maker)
    await _score_review_for_generation(
        maker, agent_id=active, bench_version=MIN_SCOREABLE_BENCH_VERSION
    )
    await _activate_generation(maker, bench_version=MIN_SCOREABLE_BENCH_VERSION)
    _install(app, maker)

    response = await client.get(
        "/api/v1/admin/copy-reviews?generation=rollout", headers=_HEADERS
    )

    assert response.status_code == 200
    assert response.json()["rollout_bench_version"] is None
    assert response.json()["count"] == 0
    assert response.json()["items"] == []


async def test_original_evidence_names_the_matched_submission(
    app: FastAPI, client: httpx.AsyncClient, maker: async_sessionmaker[AsyncSession]
) -> None:
    agent_id, original_id = await _seed(maker)
    _install(app, maker)
    listing = await client.get(
        "/api/v1/admin/copy-reviews?generation=all", headers=_HEADERS
    )
    assert listing.status_code == 200
    original = listing.json()["items"][0]["original"]
    assert original["duplicate_of"] == str(original_id)
    assert original["duplicate_of_name"] == "original"
    assert original["duplicate_of_hotkey"] == "5Original"
    assert original["duplicate_of_submitted_at"] is not None
    detail = await client.get(
        f"/api/v1/admin/copy-reviews/{agent_id}", headers=_HEADERS
    )
    assert detail.status_code == 200
    assert detail.json()["original"]["duplicate_of_name"] == "original"


async def test_matched_identity_is_null_when_reference_row_is_gone(
    app: FastAPI, client: httpx.AsyncClient, maker: async_sessionmaker[AsyncSession]
) -> None:
    agent_id, _ = await _seed(maker)
    async with maker() as session, session.begin():
        review = (
            await session.execute(
                select(AthReview).where(AthReview.agent_id == agent_id)
            )
        ).scalar_one()
        review.original_duplicate_of = None
    _install(app, maker)
    detail = await client.get(
        f"/api/v1/admin/copy-reviews/{agent_id}", headers=_HEADERS
    )
    assert detail.status_code == 200
    original = detail.json()["original"]
    assert original["duplicate_of"] is None
    assert original["duplicate_of_name"] is None
    assert original["duplicate_of_hotkey"] is None


async def test_list_can_embed_current_comparisons_in_one_request(
    app: FastAPI, client: httpx.AsyncClient, maker: async_sessionmaker[AsyncSession]
) -> None:
    comparable, _ = await _seed_current_comparison(maker)
    scoreless, _ = await _seed(maker, opened_at=_T0 + timedelta(hours=1))
    _install(app, maker)
    response = await client.get(
        "/api/v1/admin/copy-reviews?generation=all&include=current_comparison",
        headers=_HEADERS,
    )
    assert response.status_code == 200
    by_agent = {item["agent_id"]: item for item in response.json()["items"]}
    embedded = by_agent[str(comparable)]["current_comparison"]
    assert embedded["availability"] == "available"
    assert embedded["algorithm_version"] == "reference-aware-v2"
    assert embedded["current_decision"] in {"clear", "hold", "inconclusive_review"}
    # A row the dedicated endpoint would 409 embeds the fail-closed state.
    failed_closed = by_agent[str(scoreless)]["current_comparison"]
    assert failed_closed == {
        "availability": "unavailable",
        "bulk_eligible": False,
        "reason": "current comparison unavailable",
    }
    # No fingerprint material leaks through the embedded form either.
    serialized = response.text.lower()
    assert "sha256" not in serialized and '"m":' not in serialized


async def test_public_reference_order_embeds_comparisons_for_the_page(
    app: FastAPI, client: httpx.AsyncClient, maker: async_sessionmaker[AsyncSession]
) -> None:
    """The ranking scan skips the fingerprint columns; the page reloads them."""
    comparable, comparable_reference = await _seed_current_comparison(maker)
    await _seed(maker, opened_at=_T0 + timedelta(hours=1))
    await _publish_reference(maker, comparable_reference, at=_T0 - timedelta(minutes=5))
    _install(app, maker)
    response = await client.get(
        "/api/v1/admin/copy-reviews",
        params={
            "status": "pending",
            "generation": "all",
            "order": "public_reference_first",
            "include": "current_comparison",
            "limit": 1,
        },
        headers=_HEADERS,
    )
    assert response.status_code == 200, response.text
    [item] = response.json()["items"]
    assert item["agent_id"] == str(comparable)
    assert item["original"]["reference_public_release"]["public_before_upload"]
    assert item["current_comparison"]["availability"] == "available"


async def test_legacy_references_derive_in_one_ledger_read(
    app: FastAPI,
    client: httpx.AsyncClient,
    maker: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Many legacy holds under one release policy cost one release read."""
    from ditto.db.queries import copy_hold_reference

    for hours in range(4):
        await _seed(maker, opened_at=_T0 + timedelta(hours=hours))
    calls: list[int] = []
    real = copy_hold_reference.list_public_source_releases

    async def counting(session, *, agent_ids, quorum, policy):  # type: ignore[no-untyped-def]
        calls.append(len(list(agent_ids)))
        return await real(session, agent_ids=agent_ids, quorum=quorum, policy=policy)

    monkeypatch.setattr(copy_hold_reference, "list_public_source_releases", counting)
    _install(app, maker)
    response = await client.get(
        "/api/v1/admin/copy-reviews",
        params={
            "status": "pending",
            "generation": "all",
            "order": "public_reference_first",
        },
        headers=_HEADERS,
    )
    assert response.status_code == 200, response.text
    assert len(response.json()["items"]) == 4
    assert calls == [4]


async def test_embedded_comparison_matches_the_dedicated_endpoint(
    app: FastAPI, client: httpx.AsyncClient, maker: async_sessionmaker[AsyncSession]
) -> None:
    agent_id, _ = await _seed_current_comparison(maker)
    _install(app, maker)
    dedicated = await client.get(
        f"/api/v1/admin/copy-reviews/{agent_id}/current-comparison", headers=_HEADERS
    )
    listing = await client.get(
        "/api/v1/admin/copy-reviews?include=current_comparison", headers=_HEADERS
    )
    assert dedicated.status_code == 200 and listing.status_code == 200
    embedded = listing.json()["items"][0]["current_comparison"]
    assert embedded == dedicated.json()


async def test_current_comparison_is_unavailable_without_finalized_scores(
    app: FastAPI, client: httpx.AsyncClient, maker: async_sessionmaker[AsyncSession]
) -> None:
    agent_id, _ = await _seed(maker)
    _install(app, maker)
    detail = await client.get(
        f"/api/v1/admin/copy-reviews/{agent_id}", headers=_HEADERS
    )
    assert detail.status_code == 200
    comparison = await client.get(
        f"/api/v1/admin/copy-reviews/{agent_id}/current-comparison", headers=_HEADERS
    )
    assert comparison.status_code == 409
    assert "current comparison unavailable" in comparison.text


async def test_current_comparison_returns_only_corrected_aggregate_wire(
    app: FastAPI, client: httpx.AsyncClient, maker: async_sessionmaker[AsyncSession]
) -> None:
    agent_id, _ = await _seed_current_comparison(maker)
    _install(app, maker)
    response = await client.get(
        f"/api/v1/admin/copy-reviews/{agent_id}/current-comparison", headers=_HEADERS
    )

    assert response.status_code == 200
    body = response.json()
    assert body["availability"] == "available"
    assert body["bulk_eligible"] is True
    assert body["current_decision"] == "clear"
    assert body["chronology_direction"] == "reference_earlier"
    assert body["lexical"]["candidate_cardinality"] == 12
    serialized = response.text.lower()
    for forbidden in (
        "sha256",
        "normalized_source_hash",
        "artifact",
        "source_path",
        '"m"',
        "credential",
    ):
        assert forbidden not in serialized
    async with maker() as session:
        agent = await session.get(Agent, agent_id)
        review = await session.scalar(
            select(AthReview).where(AthReview.agent_id == agent_id)
        )
        assert agent is not None and review is not None
        assert agent.status == AgentStatus.ATH_PENDING_REVIEW
        assert agent.duplicate_of is None
        assert review.algorithm_provenance == {
            "reference_provenance": "legacy",
            "backfilled": True,
        }


async def test_current_comparison_carries_label_only_language_inventory(
    app: FastAPI, client: httpx.AsyncClient, maker: async_sessionmaker[AsyncSession]
) -> None:
    agent_id, _ = await _seed_current_comparison(maker)
    async with maker() as session, session.begin():
        candidate = await session.get(Agent, agent_id)
        assert candidate is not None
        candidate.content_fingerprint = {
            **_fingerprint("c"),
            "languages": {
                "v": "lang1",
                "files": {"python": 4, "typescript": 1, "agent/secret.py": 1},
                "bytes": {"python": 9000, "typescript": 300},
                "excluded_files": 3,
                "excluded_bytes": 1200,
            },
        }
    _install(app, maker)
    response = await client.get(
        f"/api/v1/admin/copy-reviews/{agent_id}/current-comparison", headers=_HEADERS
    )

    assert response.status_code == 200
    body = response.json()
    assert body["candidate_languages"] == {
        "version": "lang1",
        "files": {"python": 4, "typescript": 1},
        "bytes": {"python": 9000, "typescript": 300},
        "excluded_files": 3,
        "excluded_bytes": 1200,
    }
    # The reference was fingerprinted before the inventory existed.
    assert body["reference_languages"] is None
    assert body["current_decision"] == "clear"
    assert "secret" not in response.text


async def test_incompatible_current_comparison_is_never_bulk_eligible(
    app: FastAPI, client: httpx.AsyncClient, maker: async_sessionmaker[AsyncSession]
) -> None:
    agent_id, _ = await _seed_current_comparison(maker, reference_corpus="older-corpus")
    _install(app, maker)
    response = await client.get(
        f"/api/v1/admin/copy-reviews/{agent_id}/current-comparison", headers=_HEADERS
    )

    assert response.status_code == 200
    assert response.json()["current_decision"] == "clear"
    assert response.json()["triggered"] is False
    assert response.json()["bulk_eligible"] is False


async def test_clear_is_durable_preserves_evidence_and_retries_idempotently(
    app: FastAPI, client: httpx.AsyncClient, maker: async_sessionmaker[AsyncSession]
) -> None:
    agent_id, original_id = await _seed(maker)
    _install(app, maker)
    payload = {"resolution": "release", "reason": "Corrected comparison clears it"}
    first = await client.post(
        f"/api/v1/admin/copy-reviews/{agent_id}/resolve", json=payload, headers=_HEADERS
    )
    assert first.status_code == 200 and first.json()["idempotent"] is False
    retry = await client.post(
        f"/api/v1/admin/copy-reviews/{agent_id}/resolve", json=payload, headers=_HEADERS
    )
    assert retry.status_code == 200 and retry.json()["idempotent"] is True
    async with maker() as session:
        agent = await session.get(Agent, agent_id)
        review = await session.scalar(
            select(AthReview).where(AthReview.agent_id == agent_id)
        )
        assert agent is not None and review is not None
        assert agent.status == AgentStatus.SCORED
        assert agent.duplicate_of == original_id and agent.review_reason is not None
        assert review.resolution == "clear" and review.resolved_by == "operator"
        assert review.resolution_reason == payload["reason"]


async def test_conflicting_retry_and_changed_snapshot_fail_closed(
    app: FastAPI, client: httpx.AsyncClient, maker: async_sessionmaker[AsyncSession]
) -> None:
    agent_id, _ = await _seed(maker)
    _install(app, maker)
    async with maker() as session, session.begin():
        agent = await session.get(Agent, agent_id)
        assert agent is not None
        agent.duplicate_of = None
    mismatch = await client.post(
        f"/api/v1/admin/copy-reviews/{agent_id}/resolve",
        json={"resolution": "ban", "reason": "Confirmed copied implementation"},
        headers=_HEADERS,
    )
    assert mismatch.status_code == 409


async def test_whitespace_actor_and_reason_are_rejected(
    app: FastAPI, client: httpx.AsyncClient, maker: async_sessionmaker[AsyncSession]
) -> None:
    agent_id, _ = await _seed(maker)
    _install(app, maker)
    actor = await client.post(
        f"/api/v1/admin/copy-reviews/{agent_id}/resolve",
        json={"resolution": "clear", "reason": "valid reason"},
        headers={**_HEADERS, "X-Admin-Actor": "   "},
    )
    reason = await client.post(
        f"/api/v1/admin/copy-reviews/{agent_id}/resolve",
        json={"resolution": "clear", "reason": "   "},
        headers=_HEADERS,
    )
    assert actor.status_code == 422 and reason.status_code == 422


async def test_changed_hold_reason_fails_closed(
    app: FastAPI, client: httpx.AsyncClient, maker: async_sessionmaker[AsyncSession]
) -> None:
    agent_id, _ = await _seed(maker)
    _install(app, maker)
    async with maker() as session, session.begin():
        agent = await session.get(Agent, agent_id)
        assert agent is not None
        agent.review_reason = "different evidence"
    response = await client.post(
        f"/api/v1/admin/copy-reviews/{agent_id}/resolve",
        json={"resolution": "clear", "reason": "Operator cleared evidence"},
        headers=_HEADERS,
    )
    assert response.status_code == 409


def _tarball(files: dict[str, str]) -> bytes:
    """Build a gzip tarball of ``path -> text`` files, like an agent artifact."""
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w") as archive:
        for path, text in files.items():
            data = text.encode("utf-8")
            info = tarfile.TarInfo(name=path)
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
    return gzip.compress(raw.getvalue())


async def _seed_diff_pair(
    maker: async_sessionmaker[AsyncSession],
    candidate_files: dict[str, str],
    reference_files: dict[str, str],
) -> tuple[UUID, UUID, dict[str, bytes]]:
    """Seed a held/reference pair whose sha256 match real tarball bytes.

    Returns the ids plus the ``key -> tar bytes`` map the storage stub serves.
    """
    candidate_tar = _tarball(candidate_files)
    reference_tar = _tarball(reference_files)
    reference_id, candidate_id, review_id = uuid4(), uuid4(), uuid4()
    objects = {
        f"{candidate_id}/agent.tar.gz": candidate_tar,
        f"{reference_id}/agent.tar.gz": reference_tar,
    }
    async with maker() as session, session.begin():
        session.add_all(
            [
                Agent(
                    agent_id=reference_id,
                    miner_hotkey="5Original",
                    name="original",
                    sha256=hashlib.sha256(reference_tar).hexdigest(),
                    status=AgentStatus.SCORED,
                    created_at=_T0 - timedelta(hours=1),
                ),
                Agent(
                    agent_id=candidate_id,
                    miner_hotkey="5Held",
                    name="held",
                    sha256=hashlib.sha256(candidate_tar).hexdigest(),
                    status=AgentStatus.ATH_PENDING_REVIEW,
                    duplicate_of=reference_id,
                    review_reason="near-copy signal",
                    screening_policy_version=8,
                    created_at=_T0,
                ),
                AthReview(
                    review_id=review_id,
                    agent_id=candidate_id,
                    status="pending",
                    opened_at=_T0,
                    original_duplicate_of=reference_id,
                    original_reason="near-copy signal",
                    original_policy_version=8,
                    original_evidence={},
                    algorithm_provenance={},
                ),
            ]
        )
    return candidate_id, reference_id, objects


def _install_storage(app: FastAPI, objects: dict[str, bytes]) -> None:
    storage = MagicMock()

    async def _get_object(*, key: str, max_bytes: int) -> bytes:
        del max_bytes
        if key not in objects:
            raise ObjectDownloadFailedError(key)
        return objects[key]

    storage.get_object = AsyncMock(side_effect=_get_object)

    async def _fake_storage() -> MagicMock:
        return storage

    app.dependency_overrides[get_storage_client] = _fake_storage


async def test_source_diff_manifest_classifies_files(
    app: FastAPI, client: httpx.AsyncClient, maker: async_sessionmaker[AsyncSession]
) -> None:
    candidate_id, reference_id, objects = await _seed_diff_pair(
        maker,
        candidate_files={
            "src/main.rs": "fn main() {}\n",
            "src/util.rs": "fn util() -> i32 { 1 }\n",
            "src/new.rs": "fn extra() {}\n",
        },
        reference_files={
            "src/main.rs": "fn main() {}\n",
            "src/util.rs": "fn util() -> i32 { 2 }\n",
            "src/gone.rs": "fn gone() {}\n",
        },
    )
    _install(app, maker)
    _install_storage(app, objects)
    response = await client.get(
        f"/api/v1/admin/copy-reviews/{candidate_id}/source-diff", headers=_HEADERS
    )
    assert response.status_code == 200
    body = response.json()
    assert body["reference_agent_id"] == str(reference_id)
    assert (body["identical_count"], body["modified_count"]) == (1, 1)
    assert (body["added_count"], body["removed_count"]) == (1, 1)
    by_path = {entry["path"]: entry for entry in body["files"]}
    assert by_path["src/main.rs"]["status"] == "identical"
    assert by_path["src/util.rs"]["status"] == "modified"
    assert by_path["src/new.rs"]["status"] == "added"
    assert by_path["src/gone.rs"]["status"] == "removed"


async def test_source_diff_reports_budget_skipped_files_as_omitted(
    app: FastAPI, client: httpx.AsyncClient, maker: async_sessionmaker[AsyncSession]
) -> None:
    """A file the bounded read skipped is not compared, so it is never removed.

    The candidate's text exceeds the combined snapshot budget, so its largest
    file is skipped there while the reference loads it. Before issue #480 was
    fixed that one-sided load was classified as a whole-file removal.
    """
    shared_big = "x" * 1_200_000 + "\n"
    candidate_id, _reference_id, objects = await _seed_diff_pair(
        maker,
        candidate_files={
            "assets/big.txt": shared_big,
            "assets/medium.txt": "m" * 1_000_000 + "\n",
            "src/main.rs": "fn main() {}\n",
        },
        reference_files={
            "assets/big.txt": shared_big,
            "src/main.rs": "fn main() {}\n",
        },
    )
    _install(app, maker)
    _install_storage(app, objects)
    response = await client.get(
        f"/api/v1/admin/copy-reviews/{candidate_id}/source-diff", headers=_HEADERS
    )
    assert response.status_code == 200
    body = response.json()
    by_path = {entry["path"]: entry for entry in body["files"]}
    assert "assets/big.txt" not in by_path
    assert body["removed_count"] == 0
    assert body["omitted_file_count"] == 1
    assert body["omitted_paths"] == ["assets/big.txt"]
    assert by_path["assets/medium.txt"]["status"] == "added"
    assert by_path["src/main.rs"]["status"] == "identical"

    detail = await client.get(
        f"/api/v1/admin/copy-reviews/{candidate_id}/source-diff/file",
        params={"path": "assets/big.txt"},
        headers=_HEADERS,
    )
    assert detail.status_code == 200
    detail_body = detail.json()
    assert detail_body["candidate_present"] is True
    assert detail_body["reference_present"] is True
    assert detail_body["identical"] is True


async def test_source_diff_audits_both_agents_whose_source_was_read(
    app: FastAPI, client: httpx.AsyncClient, maker: async_sessionmaker[AsyncSession]
) -> None:
    """A diff exposes two miners' source, so it must record two fetches.

    The reference agent never asked to be part of anyone else's review. If only
    the candidate were audited, "who read this submission's source" would come
    back empty for the agent that was actually copied *from*.
    """
    candidate_id, reference_id, objects = await _seed_diff_pair(
        maker,
        candidate_files={"src/main.rs": "fn main() {}\n"},
        reference_files={"src/main.rs": "fn main() {}\n"},
    )
    _install(app, maker)
    _install_storage(app, objects)

    response = await client.get(
        f"/api/v1/admin/copy-reviews/{candidate_id}/source-diff", headers=_HEADERS
    )

    assert response.status_code == 200
    async with maker() as s:
        rows = (await s.scalars(select(ArtifactFetchAudit))).all()
    assert {row.agent_id for row in rows} == {candidate_id, reference_id}
    assert all(row.endpoint == "admin.get_copy_review_source_diff" for row in rows)
    assert all(row.requester_kind == "admin" for row in rows)
    roles = {row.agent_id: (row.detail or {}).get("role") for row in rows}
    assert roles[candidate_id] == "candidate"
    assert roles[reference_id] == "reference"


async def test_source_diff_file_audits_the_path_that_was_read(
    app: FastAPI, client: httpx.AsyncClient, maker: async_sessionmaker[AsyncSession]
) -> None:
    candidate_id, reference_id, objects = await _seed_diff_pair(
        maker,
        candidate_files={"src/util.rs": "fn util() -> i32 { 1 }\n"},
        reference_files={"src/util.rs": "fn util() -> i32 { 2 }\n"},
    )
    _install(app, maker)
    _install_storage(app, objects)

    response = await client.get(
        f"/api/v1/admin/copy-reviews/{candidate_id}/source-diff/file",
        headers=_HEADERS,
        params={"path": "src/util.rs"},
    )

    assert response.status_code == 200
    async with maker() as s:
        rows = (await s.scalars(select(ArtifactFetchAudit))).all()
    assert len(rows) == 2
    assert {row.agent_id for row in rows} == {candidate_id, reference_id}
    assert all((row.detail or {}).get("path") == "src/util.rs" for row in rows)


async def test_source_diff_requires_admin_actor(
    app: FastAPI, client: httpx.AsyncClient, maker: async_sessionmaker[AsyncSession]
) -> None:
    candidate_id, _, objects = await _seed_diff_pair(
        maker, {"a.rs": "x\n"}, {"a.rs": "y\n"}
    )
    _install(app, maker)
    _install_storage(app, objects)
    response = await client.get(
        f"/api/v1/admin/copy-reviews/{candidate_id}/source-diff",
        headers={"Authorization": f"Bearer {_TOKEN}"},
    )
    assert response.status_code == 422


async def test_source_diff_missing_file_is_404(
    app: FastAPI, client: httpx.AsyncClient, maker: async_sessionmaker[AsyncSession]
) -> None:
    candidate_id, _, objects = await _seed_diff_pair(
        maker, {"a.rs": "x\n"}, {"a.rs": "y\n"}
    )
    _install(app, maker)
    _install_storage(app, objects)
    response = await client.get(
        f"/api/v1/admin/copy-reviews/{candidate_id}/source-diff/file",
        params={"path": "ghost.rs"},
        headers=_HEADERS,
    )
    assert response.status_code == 404


async def _seed_lineage_pair(
    maker: async_sessionmaker[AsyncSession],
    candidate_files: dict[str, str],
    ancestor_files: dict[str, str],
) -> tuple[UUID, UUID, dict[str, bytes]]:
    """Seed a resubmission and its rejected ancestor with NO copy review.

    The lineage diff is artifact-scoped: neither agent needs an ``AthReview``
    row or a ``duplicate_of`` link for the pair to be diffable.
    """
    candidate_tar = _tarball(candidate_files)
    ancestor_tar = _tarball(ancestor_files)
    ancestor_id, candidate_id = uuid4(), uuid4()
    objects = {
        f"{candidate_id}/agent.tar.gz": candidate_tar,
        f"{ancestor_id}/agent.tar.gz": ancestor_tar,
    }
    async with maker() as session, session.begin():
        session.add_all(
            [
                Agent(
                    agent_id=ancestor_id,
                    miner_hotkey="5Lineage",
                    name="lineage-v6",
                    sha256=hashlib.sha256(ancestor_tar).hexdigest(),
                    status=AgentStatus.REJECTED,
                    created_at=_T0 - timedelta(days=2),
                ),
                Agent(
                    agent_id=candidate_id,
                    miner_hotkey="5Lineage",
                    name="lineage-v8",
                    sha256=hashlib.sha256(candidate_tar).hexdigest(),
                    status=AgentStatus.SCORED,
                    created_at=_T0,
                ),
            ]
        )
    return candidate_id, ancestor_id, objects


def _lineage_url(agent_id: UUID, *, file: bool = False) -> str:
    suffix = "/file" if file else ""
    return f"/api/v1/admin/agents/{agent_id}/lineage-source-diff{suffix}"


async def test_lineage_diff_manifest_pairs_any_two_agents_without_a_review(
    app: FastAPI, client: httpx.AsyncClient, maker: async_sessionmaker[AsyncSession]
) -> None:
    candidate_id, ancestor_id, objects = await _seed_lineage_pair(
        maker,
        candidate_files={
            "src/main.rs": "fn main() {}\n",
            "src/util.rs": "fn util() -> i32 { 1 }\n",
            "src/renamed.rs": "fn kept() -> i32 {\n    41 + 1\n}\n",
        },
        ancestor_files={
            "src/main.rs": "fn main() {}\n",
            "src/util.rs": "fn util() -> i32 { 2 }\n",
            "src/original.rs": "fn kept() -> i32 {\n    41 + 1\n}\n",
            "src/mechanism.rs": "fn rejected_mechanism() {}\n",
        },
    )
    _install(app, maker)
    _install_storage(app, objects)

    response = await client.get(
        _lineage_url(candidate_id),
        params={"reference_agent_id": str(ancestor_id)},
        headers=_HEADERS,
    )

    assert response.status_code == 200
    body = response.json()
    assert body["agent_id"] == str(candidate_id)
    assert body["reference_agent_id"] == str(ancestor_id)
    by_path = {entry["path"]: entry for entry in body["files"]}
    assert by_path["src/main.rs"]["status"] == "identical"
    assert by_path["src/util.rs"]["status"] == "modified"
    assert by_path["src/mechanism.rs"]["status"] == "removed"
    renamed = by_path["src/renamed.rs"]
    assert renamed["status"] == "renamed"
    assert renamed["from_path"] == "src/original.rs"
    assert (body["removed_count"], body["renamed_count"]) == (1, 1)


async def test_lineage_diff_matches_copy_review_manifest_for_the_same_pair(
    app: FastAPI, client: httpx.AsyncClient, maker: async_sessionmaker[AsyncSession]
) -> None:
    """Same pair, same manifest: the lineage route is the generalised diff."""
    candidate_id, reference_id, objects = await _seed_diff_pair(
        maker,
        candidate_files={"a.rs": "x\n", "b.rs": "new\n"},
        reference_files={"a.rs": "y\n", "c.rs": "gone\n"},
    )
    _install(app, maker)
    _install_storage(app, objects)

    copy_review = await client.get(
        f"/api/v1/admin/copy-reviews/{candidate_id}/source-diff", headers=_HEADERS
    )
    lineage = await client.get(
        _lineage_url(candidate_id),
        params={"reference_agent_id": str(reference_id)},
        headers=_HEADERS,
    )

    assert copy_review.status_code == lineage.status_code == 200
    assert lineage.json() == copy_review.json()


async def test_lineage_diff_audits_both_agents_under_its_own_endpoint(
    app: FastAPI, client: httpx.AsyncClient, maker: async_sessionmaker[AsyncSession]
) -> None:
    candidate_id, ancestor_id, objects = await _seed_lineage_pair(
        maker, {"src/main.rs": "fn main() {}\n"}, {"src/main.rs": "fn main() {}\n"}
    )
    _install(app, maker)
    _install_storage(app, objects)

    response = await client.get(
        _lineage_url(candidate_id),
        params={"reference_agent_id": str(ancestor_id)},
        headers=_HEADERS,
    )

    assert response.status_code == 200
    async with maker() as s:
        rows = (await s.scalars(select(ArtifactFetchAudit))).all()
    assert {row.agent_id for row in rows} == {candidate_id, ancestor_id}
    assert all(row.endpoint == "admin.get_lineage_source_diff" for row in rows)
    assert all(row.requester_kind == "admin" for row in rows)
    assert all(row.requester_id == "operator" for row in rows)
    by_agent = {row.agent_id: row for row in rows}
    assert (by_agent[candidate_id].detail or {}).get("role") == "candidate"
    assert (by_agent[ancestor_id].detail or {}).get("role") == "reference"
    assert (by_agent[ancestor_id].detail or {}).get("counterpart_agent_id") == str(
        candidate_id
    )


async def test_lineage_diff_file_returns_unified_body_and_audits_the_path(
    app: FastAPI, client: httpx.AsyncClient, maker: async_sessionmaker[AsyncSession]
) -> None:
    candidate_id, ancestor_id, objects = await _seed_lineage_pair(
        maker,
        {"src/util.rs": "fn util() -> i32 { 1 }\n"},
        {"src/util.rs": "fn util() -> i32 { 2 }\n"},
    )
    _install(app, maker)
    _install_storage(app, objects)

    response = await client.get(
        _lineage_url(candidate_id, file=True),
        params={"reference_agent_id": str(ancestor_id), "path": "./src/util.rs"},
        headers=_HEADERS,
    )

    assert response.status_code == 200
    body = response.json()
    assert body["path"] == "src/util.rs"
    assert body["candidate_present"] and body["reference_present"]
    joined = "\n".join(body["diff_lines"])
    assert "{ 2 }" in joined and "{ 1 }" in joined
    async with maker() as s:
        rows = (await s.scalars(select(ArtifactFetchAudit))).all()
    assert len(rows) == 2
    assert all(row.endpoint == "admin.get_lineage_source_diff_file" for row in rows)
    assert all((row.detail or {}).get("path") == "src/util.rs" for row in rows)


async def test_lineage_diff_rejects_a_pair_of_one_agent(
    app: FastAPI, client: httpx.AsyncClient, maker: async_sessionmaker[AsyncSession]
) -> None:
    candidate_id, _ancestor_id, objects = await _seed_lineage_pair(
        maker, {"a.rs": "x\n"}, {"a.rs": "y\n"}
    )
    _install(app, maker)
    _install_storage(app, objects)

    for url, params in (
        (_lineage_url(candidate_id), {}),
        (_lineage_url(candidate_id, file=True), {"path": "a.rs"}),
    ):
        response = await client.get(
            url,
            params={"reference_agent_id": str(candidate_id), **params},
            headers=_HEADERS,
        )
        assert response.status_code == 400
    async with maker() as s:
        assert (await s.scalars(select(ArtifactFetchAudit))).all() == []


async def test_lineage_diff_missing_agent_or_reference_is_404(
    app: FastAPI, client: httpx.AsyncClient, maker: async_sessionmaker[AsyncSession]
) -> None:
    candidate_id, ancestor_id, objects = await _seed_lineage_pair(
        maker, {"a.rs": "x\n"}, {"a.rs": "y\n"}
    )
    _install(app, maker)
    _install_storage(app, objects)

    missing_agent = await client.get(
        _lineage_url(uuid4()),
        params={"reference_agent_id": str(ancestor_id)},
        headers=_HEADERS,
    )
    missing_reference = await client.get(
        _lineage_url(candidate_id),
        params={"reference_agent_id": str(uuid4())},
        headers=_HEADERS,
    )
    missing_file = await client.get(
        _lineage_url(candidate_id, file=True),
        params={"reference_agent_id": str(ancestor_id), "path": "ghost.rs"},
        headers=_HEADERS,
    )

    assert missing_agent.status_code == 404
    assert missing_reference.status_code == 404
    assert missing_file.status_code == 404
    async with maker() as s:
        assert (await s.scalars(select(ArtifactFetchAudit))).all() == []


async def test_lineage_diff_requires_admin_and_actor_and_reference(
    app: FastAPI, client: httpx.AsyncClient, maker: async_sessionmaker[AsyncSession]
) -> None:
    candidate_id, ancestor_id, objects = await _seed_lineage_pair(
        maker, {"a.rs": "x\n"}, {"a.rs": "y\n"}
    )
    _install(app, maker)
    _install_storage(app, objects)
    params = {"reference_agent_id": str(ancestor_id)}

    no_token = await client.get(
        _lineage_url(candidate_id),
        params=params,
        headers={"X-Admin-Actor": "operator"},
    )
    no_actor = await client.get(
        _lineage_url(candidate_id),
        params=params,
        headers={"Authorization": f"Bearer {_TOKEN}"},
    )
    no_reference = await client.get(_lineage_url(candidate_id), headers=_HEADERS)

    assert no_token.status_code == 401
    assert no_actor.status_code == 422
    assert no_reference.status_code == 422
    async with maker() as s:
        assert (await s.scalars(select(ArtifactFetchAudit))).all() == []


async def test_lineage_diff_missing_or_tampered_artifact_is_502(
    app: FastAPI, client: httpx.AsyncClient, maker: async_sessionmaker[AsyncSession]
) -> None:
    candidate_id, ancestor_id, objects = await _seed_lineage_pair(
        maker, {"a.rs": "x\n"}, {"a.rs": "y\n"}
    )
    _install(app, maker)
    tampered = {
        **objects,
        f"{candidate_id}/agent.tar.gz": _tarball({"a.rs": "tampered\n"}),
    }
    _install_storage(app, tampered)
    mismatch = await client.get(
        _lineage_url(candidate_id),
        params={"reference_agent_id": str(ancestor_id)},
        headers=_HEADERS,
    )
    _install_storage(
        app, {f"{candidate_id}/agent.tar.gz": objects[f"{candidate_id}/agent.tar.gz"]}
    )
    absent = await client.get(
        _lineage_url(candidate_id),
        params={"reference_agent_id": str(ancestor_id)},
        headers=_HEADERS,
    )

    assert mismatch.status_code == 502
    assert absent.status_code == 502


async def _seed_precedent(
    maker: async_sessionmaker[AsyncSession],
    *,
    name: str,
    version: int,
    hotkey: str,
    original_reason: str,
    resolution: str,
    resolution_reason: str,
    review_kind: str | None = "benchmark_overfit",
    resolved_at: datetime = _T0,
    pending: bool = False,
) -> UUID:
    agent_id, review_id = uuid4(), uuid4()
    provenance: dict[str, object] = {"backfilled": False}
    if review_kind is not None:
        provenance["review_kind"] = review_kind
    async with maker() as session, session.begin():
        session.add_all(
            [
                Agent(
                    agent_id=agent_id,
                    miner_hotkey=hotkey,
                    name=name,
                    version=version,
                    sha256=agent_id.hex * 2,
                    status=(
                        AgentStatus.ATH_PENDING_REVIEW
                        if pending
                        else AgentStatus.BANNED
                        if resolution == "reject"
                        else AgentStatus.SCORED
                    ),
                    created_at=_T0,
                ),
                AthReview(
                    review_id=review_id,
                    agent_id=agent_id,
                    status="pending" if pending else "resolved",
                    opened_at=_T0 - timedelta(hours=1),
                    resolved_at=None if pending else resolved_at,
                    resolved_by=None if pending else "operator@omniaura.ai",
                    resolution=None if pending else resolution,
                    resolution_reason=None if pending else resolution_reason,
                    original_reason=original_reason,
                    original_policy_version=9,
                    original_evidence={"sha256": agent_id.hex * 2},
                    algorithm_provenance=provenance,
                ),
            ]
        )
    return agent_id


async def test_precedents_search_resolved_holdings_and_ignore_like_wildcards(
    app: FastAPI, client: httpx.AsyncClient, maker: async_sessionmaker[AsyncSession]
) -> None:
    rejected = await _seed_precedent(
        maker,
        name="Omar-miner",
        version=20,
        hotkey="5OmarHotkey",
        original_reason="phrase table plus character-match corrections",
        resolution="reject",
        resolution_reason="v19 phrase table and v10_open_program_evidence remain",
        resolved_at=_T0 + timedelta(hours=2),
    )
    cleared = await _seed_precedent(
        maker,
        name="Hogwarts_v1",
        version=17,
        hotkey="5HogwartsHotkey",
        original_reason="same-owner near-duplicate of rejected v16",
        resolution="clear",
        resolution_reason="v16 zero-token glossary bypass removed; model authors",
        review_kind="copy",
        resolved_at=_T0 + timedelta(hours=1),
    )
    await _seed_precedent(
        maker,
        name="pending-hold",
        version=1,
        hotkey="5Pending",
        original_reason="phrase table still under review",
        resolution="reject",
        resolution_reason="placeholder",
        pending=True,
    )
    _install(app, maker)

    by_reason = await client.get(
        "/api/v1/admin/copy-reviews/precedents",
        params={"q": "phrase table"},
        headers=_HEADERS,
    )
    assert by_reason.status_code == 200
    body = by_reason.json()
    assert body["count"] == 1
    assert body["items"][0]["agent_id"] == str(rejected)
    assert body["items"][0]["resolution"] == "reject"
    assert body["items"][0]["review_kind"] == "benchmark_overfit"
    assert "v10_open_program_evidence" in body["items"][0]["resolution_reason"]

    by_name = await client.get(
        "/api/v1/admin/copy-reviews/precedents",
        params={"q": "Hogwarts"},
        headers=_HEADERS,
    )
    assert [item["agent_id"] for item in by_name.json()["items"]] == [str(cleared)]

    by_version = await client.get(
        "/api/v1/admin/copy-reviews/precedents",
        params={"q": "20"},
        headers=_HEADERS,
    )
    assert [item["agent_id"] for item in by_version.json()["items"]] == [str(rejected)]

    clears = await client.get(
        "/api/v1/admin/copy-reviews/precedents",
        params={"resolution": "clear"},
        headers=_HEADERS,
    )
    assert [item["agent_id"] for item in clears.json()["items"]] == [str(cleared)]
    assert clears.json()["resolution"] == "clear"

    # A literal %% must not become a wildcard that matches every holding.
    wildcard = await client.get(
        "/api/v1/admin/copy-reviews/precedents",
        params={"q": "%%"},
        headers=_HEADERS,
    )
    assert wildcard.status_code == 200
    assert wildcard.json()["count"] == 0

    newest = await client.get(
        "/api/v1/admin/copy-reviews/precedents",
        headers=_HEADERS,
    )
    assert [item["agent_id"] for item in newest.json()["items"]] == [
        str(rejected),
        str(cleared),
    ]
    assert newest.json()["status"] == "resolved"
    assert newest.json()["count"] == 2

    including_pending = await client.get(
        "/api/v1/admin/copy-reviews/precedents",
        params={"status": "all", "q": "phrase table"},
        headers=_HEADERS,
    )
    assert including_pending.json()["count"] == 2


async def test_precedents_path_is_not_captured_as_an_agent_id(
    app: FastAPI, client: httpx.AsyncClient, maker: async_sessionmaker[AsyncSession]
) -> None:
    _install(app, maker)
    response = await client.get(
        "/api/v1/admin/copy-reviews/precedents",
        headers=_HEADERS,
    )
    assert response.status_code == 200
    assert response.json() == {
        "items": [],
        "count": 0,
        "limit": 20,
        "offset": 0,
        "q": None,
        "resolution": "all",
        "review_kind": None,
        "status": "resolved",
    }
