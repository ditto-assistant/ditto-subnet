"""Unit tests for :mod:`ditto.api_server.endpoints.public`.

``GET /api/v1/public/leaderboard`` is open (no validator auth) and aggregate-only:
it must rank miners by composite, expose tool/memory means, and NEVER leak the
integrity-internal fields (``signature``, ``sha256``, ``validator_hotkey``) or
per-case detail.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Literal, cast
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import FastAPI
from pydantic import BaseModel
from sqlalchemy import event, func, select
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
)

from ditto.api_models.agent_status import AgentStatus
from ditto.api_models.confirmation_bundles import (
    ConfirmationBundleMode,
)
from ditto.api_models.continual_retest_settings import ContinualRetestSettings
from ditto.api_models.public import (
    PublicBenchmarkProgress,
    PublicSystemMetrics,
    PublicV9BaseEvidence,
    PublicValidatorScore,
    ValidatorRunHealth,
    public_validation_failure_code,
)
from ditto.api_models.screener import (
    SourceReviewEvidenceItem,
    SourceReviewFinding,
)
from ditto.api_models.screener_review_settings import ScreenerReviewSettings
from ditto.api_models.stack_health import (
    ComponentHealthState,
    ValidatorComponentHealth,
    ValidatorStackHealth,
)
from ditto.api_models.ticket_status import TicketPurpose, TicketStatus
from ditto.api_server.crn import champion_anchored_seeds
from ditto.api_server.datapipeline import DataPipelineError
from ditto.api_server.dependencies import (
    get_dataset_generator,
    get_session,
    get_storage_client,
)
from ditto.api_server.endpoints import public as public_endpoint
from ditto.api_server.koth import TOP5_MAX_CONFIRMATION_SEEDS
from ditto.api_server.storage import ObjectDownloadFailedError
from ditto.api_server.validator_names import ValidatorNamesSnapshot
from ditto.api_server.validator_slot_settings import (
    DEFAULT_SETTINGS as SLOT_SETTINGS_DEFAULT,
)
from ditto.chain import ChainError
from ditto.chain.models import (
    ChainEpoch,
    ChainWeight,
    ChainWeightsSnapshot,
    ChainWeightVector,
)
from ditto.db.models import (
    Agent,
    AgentKingship,
    ArtifactReleaseSettingsRevision,
    AthReview,
    AthReviewAction,
    BenchmarkDataset,
    BenchmarkRollout,
    BenchmarkRolloutAudit,
    BenchmarkRolloutMember,
    ContinualRetestSettingsRevision,
    EvaluationPayment,
    LedgerEpochSnapshot,
    Score,
    ScreenerReviewSettingsRevision,
    ScreeningAttempt,
    ScreeningQuarantine,
    ValidatorHeartbeat,
    ValidatorQueueWithdrawal,
    ValidatorSlotSettingsRevision,
    ValidatorTicket,
)
from ditto.db.queries.audit import (
    EVENT_SCORE,
    GENESIS_HASH,
    append_audit_entry,
)
from ditto.db.queries.benchmark_rollout import (
    DEFAULT_BENCH_VERSION,
    LEGACY_BENCH_VERSION,
    MIN_DESIRED_AUTHORITY_AGENTS,
    MIN_SCOREABLE_BENCH_VERSION,
    PRIORITY_COHORT_SIZE,
    SCORING_QUORUM,
)
from ditto.db.queries.confirmation_bundles import (
    ActiveConfirmationWork,
)
from ditto.db.queries.scores import (
    LedgerRow,
    V9ConfirmationPublicProjection,
    upsert_score,
)
from ditto.tests.legacy_era import (
    grandfather_active_era,
    retired_era_writes_allowed,
)
from ditto_screening_protocol import SCREENING_FLOOR_POLICY_VERSION
from ditto_screening_protocol.models import (
    ScreenReviewAudit,
    SourceReviewNote,
    source_review_notes_digest,
)

# Every use of SCREENING_POLICY_VERSION in this module means "the version the
# platform REQUIRES," which — with no scheduled activation written — is the
# floor, not the newest text the deployed build implements. The runtime reads
# the effective snapshot, which defaults to the floor.
SCREENING_POLICY_VERSION = SCREENING_FLOOR_POLICY_VERSION


_MINER_A = "5DhaT8U7LVwnnJNUU8VL1XEipicatoaDVVq7cHo227gogVZm"
_MINER_B = "5FHneW46xGXgs5mUiveU4sbTyGBzmstUspZC92UhjJM694ty"
_VALIDATOR_C = "5GrwvaEF5zXb26Fz9rcQpDWS57CtERHpNehXCPcNoHGKutQY"
# SS58-shaped witnesses that sort below and above every fixture hotkey, so the
# fixture validator stays the lower-median row of a full quorum.
_QUORUM_WITNESSES = ("5" + "1" * 47, "5" + "z" * 47)


def _fake_validator_hotkey(index: int) -> str:
    """A distinct SS58-shaped hotkey; the public models validate the pattern."""
    return f"5{'BCDEFGH'[index]}" + "A" * 46


# The era every generic fixture in this file sits on. Almost nothing here is
# about a particular benchmark generation -- these tests need *a* score, and v2
# was only ever the value ``DEFAULT_BENCH_VERSION`` happened to hold. The
# bench-version floor refuses to write anything below
# ``MIN_SCOREABLE_BENCH_VERSION``, so a fixture that wants a score the ledger
# can still serve has to write one on an era that can still be scored.
_ERA = MIN_SCOREABLE_BENCH_VERSION
# A second, distinct era for the handful of tests that separate one generation
# from another. Raw ``scores``/``confirmation_scores`` rows are only floored, so
# a version above the newest shipped contract is fine there -- but never feed
# this to ticket issuance or a rollout target, because ``benchmark_contract(8)``
# does not exist.
_NEXT_ERA = _ERA + 1
# The newest *retired* era: the last generation below the floor. Rows on it can
# only be written through ``retired_era_writes_allowed``, which is the point --
# production still holds and still publishes its pre-floor history, so a test
# about "the previous generation" is a test about a version the ledger would
# now refuse. Never a generic fixture value; use ``_ERA`` for that.
_PREV_ERA = _ERA - 1


async def _activate_era(
    maker: async_sessionmaker[AsyncSession], version: int = _ERA
) -> None:
    """Record the activated rollout that makes ``version`` the ledger authority.

    ``list_eligible_ledger`` serves exactly one version -- the active one -- so
    a board built from scores on any other era comes back empty. Production
    reaches an era through an activated rollout, and a fixture that scores on
    one has to say so as well rather than leaning on whatever the no-activation
    fallback happens to answer.

    Keep this explicit even for ``_ERA``, where the fallback currently agrees by
    coincidence: the floor is a floor, and it will move again.
    """
    async with maker() as s, s.begin():
        s.add(
            BenchmarkRollout(
                rollout_id=uuid4(),
                from_version=DEFAULT_BENCH_VERSION,
                desired_version=version,
                status="activated",
                cohort_size=5,
                created_at=datetime(2026, 6, 1, tzinfo=UTC),
                activated_at=datetime(2026, 6, 1, tzinfo=UTC),
            )
        )


def _screened_image(agent_id: UUID, verified_at: datetime) -> dict:
    """The verified screened-image columns the live contract demands.

    From v7 on, ``queue_candidate_predicate`` filters out every submission that
    has no fully verified screened image, so a fixture that omits these columns
    is not merely missing metadata -- its agent silently leaves the queue and
    the rank being asserted is a rank nobody is standing in.
    """
    return {
        "screened_image_sha256": "12" * 32,
        "screened_image_size_bytes": 123,
        "screened_image_id": "sha256:" + "34" * 32,
        "screened_image_ref": f"ditto-screen/{agent_id}:latest",
        "screened_image_upload_id": uuid4(),
        "screened_image_verified_at": verified_at,
    }


def _dataset_pin(
    agent_id: UUID,
    bench_version: int = _ERA,
    *,
    seed: int = 1,
    sha256: str = "cd" * 32,
    run_size: str = "full",
) -> BenchmarkDataset:
    """The per-agent dataset pin every post-v2 contract requires to lease."""
    return BenchmarkDataset(
        agent_id=agent_id,
        bench_version=bench_version,
        seed=seed,
        sha256=sha256,
        run_size=run_size,
    )


async def _take_authority(
    maker: async_sessionmaker[AsyncSession],
    *,
    rollout_id: UUID,
    at: datetime,
) -> None:
    """Hand ledger authority to a rollout that is still collecting.

    ``persisted_active_bench_version`` honours an ``authority_selected`` audit
    event as well as an activation, which is how a transition can be the era in
    force while its qualification is still settling -- the state these fixtures
    describe. They used to reach it for free, because the era in force was
    ``DEFAULT_BENCH_VERSION`` and the rollout happened to target it; now that
    the target sits above the default, the transfer has to be written down.
    """
    async with maker() as s, s.begin():
        s.add(
            BenchmarkRolloutAudit(
                audit_id=uuid4(),
                rollout_id=rollout_id,
                event="authority_selected",
                payload={},
                recorded_at=at,
            )
        )


def _anchor_seeds(champion_id: str, count: int = 3) -> tuple[int, ...]:
    """The first ``count`` CRN seeds the given champion's reign anchors on.

    Fixtures cannot invent seed values any more. The fold is scoped to the
    reigning champion's anchor, so rows on seeds no champion would ever issue
    are precisely the stale-reign evidence that scoping exists to exclude --
    a fixture using them would assert against a wave the lane cannot produce.
    """
    return tuple(
        champion_anchored_seeds(
            UUID(champion_id),
            version=_ERA,
            max_seeds=TOP5_MAX_CONFIRMATION_SEEDS,
        )[:count]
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


def test_v5_token_telemetry_public_parser_is_typed_and_fail_closed() -> None:
    details = {
        "token_usage": {
            "accounting_version": 2,
            "status": "complete",
            "source": "model_proxy_provider_response",
            "provider": "openrouter",
            "profile_revision": "profile-v1",
            "model": "qwen/qwen3-32b",
            "prompt_tokens": 1800,
            "prompt_bytes": 7200,
            "completion_tokens": 200,
            "total_tokens": 2000,
            "requests": 10,
            "successes": 10,
            "usage_available": 10,
            "usage_unavailable": 0,
            "provider_latency_ms": 2500,
            "ttft_status": "unavailable_non_streaming",
        },
        "token_efficiency": {
            "formula_version": "v5-relay-token-waste-p90-v1",
            "baseline_id": "v5-baseline",
            "baseline_prompt_tokens": 900,
            "baseline_completion_tokens": 100,
            "baseline_total_tokens": 1000,
            "budget_percentile": 0.9,
            "observed_prompt_tokens": 1800,
            "observed_completion_tokens": 200,
            "observed_total_tokens": 2000,
            "excess_ratio": 1.0,
            "maximum_penalty": 0.1,
            "minimum_multiplier": 0.9,
            "multiplier": 0.95,
            "raw_composite": 0.9,
            "adjusted_composite": 0.855,
            "penalty_applied": True,
            "decision_reason": "above_budget",
        },
    }
    usage = public_endpoint._safe_token_usage(details)
    decision = public_endpoint._safe_token_efficiency(details)
    assert usage is not None and usage.total_tokens == 2000
    assert decision is not None and decision.adjusted_composite == 0.855
    assert decision.penalty_applied is True

    details["token_efficiency"]["multiplier"] = 1.001
    assert public_endpoint._safe_token_efficiency(details) is None


def test_composite_breakdown_exposes_public_safe_quality_factor_telemetry() -> None:
    breakdown = public_endpoint._composite_breakdown(
        tool_mean=0.9,
        memory_mean=0.7,
        final_composite=0.64,
        details={
            "raw_composite": 0.64,
            "tool_efficiency": 0.8,
            "metamorphic_consistency": 0.75,
            "conversational_sanity": 0.9,
            "transform_robustness": 0.8,
            "audit_case_count": 12,
            "expected": "must never leak",
        },
    )

    assert breakdown is not None
    factors = {factor.key: factor for factor in breakdown.quality_factors}
    assert factors["tool_efficiency"].multiplier == pytest.approx(0.8)
    assert factors["metamorphic_consistency"].metric == pytest.approx(0.75)
    assert factors["conversational_sanity"].metric == pytest.approx(0.9)
    assert factors["transform_robustness"].audit_count == 12
    assert "other_quality_effects" not in factors
    assert "expected" not in breakdown.model_dump_json()


def _gate_factor_score(details: dict) -> PublicValidatorScore:
    return public_endpoint._public_validator_score(
        SimpleNamespace(
            validator_hotkey=_VALIDATOR_C,
            composite=0.8,
            tool_mean=0.9,
            memory_mean=0.8,
            median_ms=500,
            n=120,
            seed=42,
            run_id="run-gate-factors",
            signature="ab" * 64,
            generated_at=datetime(2026, 10, 9, tzinfo=UTC),
            details=details,
        )
    )


def test_public_validator_score_publishes_every_stored_gate_factor() -> None:
    score = _gate_factor_score(
        {
            "bench_version": 14,
            "tool_efficiency": 0.995152,
            "metamorphic_consistency": 0.961538,
            "memory_over_call": 0.984615,
            "conversational_sanity": 1,
            "transform_robustness": 0.888889,
            "audit_case_count": 9,
            "audit_pairs": {
                "both_correct": 7,
                "base_only": 1,
                "transform_only": 0,
                "both_wrong": 1,
            },
            "audit_pairs_pooled": {
                "both_correct": 20,
                "base_only": 3,
                "transform_only": 1,
                "both_wrong": 2,
            },
        }
    )

    published = score.model_dump(mode="json")
    assert published["tool_efficiency"] == pytest.approx(0.995152)
    assert published["metamorphic_consistency"] == pytest.approx(0.961538)
    assert published["memory_over_call"] == pytest.approx(0.984615)
    assert published["conversational_sanity"] == 1.0
    assert published["transform_robustness"] == pytest.approx(0.888889)
    assert published["audit_case_count"] == 9
    # Per-run counts, never the validator's cross-run pool.
    assert published["audit_pairs"] == {
        "both_correct": 7,
        "base_only": 1,
        "transform_only": 0,
        "both_wrong": 1,
    }


def test_public_validator_score_gate_factors_are_optional_and_fail_closed() -> None:
    legacy = _gate_factor_score({"bench_version": 8}).model_dump(mode="json")
    for key in (
        "audit_pairs",
        "tool_efficiency",
        "metamorphic_consistency",
        "memory_over_call",
        "conversational_sanity",
    ):
        assert legacy[key] is None

    malformed = _gate_factor_score(
        {
            "tool_efficiency": True,
            "metamorphic_consistency": 1.5,
            "memory_over_call": "0.9",
            "conversational_sanity": float("nan"),
            "audit_pairs": {"both_correct": 3, "base_only": -1},
        }
    )
    assert malformed.tool_efficiency is None
    assert malformed.metamorphic_consistency is None
    assert malformed.memory_over_call is None
    assert malformed.conversational_sanity is None
    assert malformed.audit_pairs is None
    assert _gate_factor_score({"audit_pairs": {}}).audit_pairs is None


def test_composite_breakdown_publishes_neutral_quality_only_token_multiplier() -> None:
    # Byte shape of DittoBench's efficiency.ApplyForVersion for bench v7+: no
    # baseline, and a zero budget percentile because no budget exists.
    token_efficiency = {
        "formula_version": "v7-quality-only-v1",
        "budget_percentile": 0,
        "observed_prompt_tokens": 1_000_000,
        "observed_completion_tokens": 283_639,
        "observed_total_tokens": 1_283_639,
        "excess_ratio": 0,
        "maximum_penalty": 0,
        "minimum_multiplier": 1,
        "multiplier": 1,
        "raw_composite": 0.834978,
        "adjusted_composite": 0.834978,
        "raw_composite_stderr": 0.01,
        "adjusted_composite_stderr": 0.01,
        "penalty_applied": False,
        "decision_reason": "v7_quality_only_contract",
    }
    details = {"token_efficiency": token_efficiency}

    decision = public_endpoint._safe_token_efficiency(details)
    breakdown = public_endpoint._composite_breakdown(
        tool_mean=0.95,
        memory_mean=0.9768707482,
        final_composite=0.834978,
        details=details,
    )

    assert decision is not None and decision.budget_percentile == 0.0
    assert breakdown is not None
    assert breakdown.pre_token_composite == 0.834978
    assert breakdown.token_efficiency_multiplier == 1.0
    assert breakdown.token_penalty == 0.0
    assert breakdown.maximum_token_penalty == 0.0

    # The zero percentile is accepted only on a record that stayed neutral.
    token_efficiency["multiplier"] = 0.95
    assert public_endpoint._safe_token_efficiency(details) is None
    token_efficiency["multiplier"] = 1
    token_efficiency["penalty_applied"] = True
    assert public_endpoint._safe_token_efficiency(details) is None


def test_budgeted_token_record_still_requires_a_budget_percentile() -> None:
    details = {
        "token_efficiency": {
            "formula_version": "v5-relay-token-waste-p90-v1",
            "baseline_id": "v5-baseline",
            "baseline_total_tokens": 1_491_793,
            "budget_percentile": 0,
            "observed_prompt_tokens": 1_000_000,
            "observed_completion_tokens": 283_639,
            "observed_total_tokens": 1_283_639,
            "excess_ratio": 0.0,
            "maximum_penalty": 0.1,
            "minimum_multiplier": 0.9,
            "multiplier": 1.0,
            "raw_composite": 0.493952,
            "adjusted_composite": 0.493952,
            "penalty_applied": False,
            "decision_reason": "within_budget",
        },
    }

    assert public_endpoint._safe_token_efficiency(details) is None
    breakdown = public_endpoint._composite_breakdown(
        tool_mean=0.8, memory_mean=0.8, final_composite=0.493952, details=details
    )
    assert breakdown is not None
    assert breakdown.token_efficiency_multiplier is None


@pytest.mark.parametrize("fold_enabled", [False, True])
def test_v9_factor_stays_visible_as_audit_evidence_before_authority(
    fold_enabled: bool,
) -> None:
    """Observe mode and a not-yet-ready fleet expose arithmetic, not rank it."""
    agent_id = UUID(int=90)
    vector_path = (
        Path(__file__).resolve().parents[6]
        / "services/dittobench-api/testdata/v9_base_contract_vectors.json"
    )
    details = json.loads(vector_path.read_text())["vectors"][0]["details"]
    row = LedgerRow(
        miner_hotkey=_MINER_A,
        agent_id=agent_id,
        composite=0.8,
        tool_mean=0.8,
        memory_mean=0.8,
        first_seen=datetime(2026, 8, 8, tzinfo=UTC),
        sha256="ab" * 32,
        size_bytes=123,
        run_id="run-v9",
        seed=42,
        validator_hotkey=_VALIDATOR_C,
        signature=None,
        status=AgentStatus.SCORED,
        bench_version=9,
        n=280,
        eligible=True,
        details={"v9_base": details},
        v9_confirmation=None,
    )
    view = cast(
        public_endpoint.EfficiencyBoardView,
        SimpleNamespace(
            preview=False,
            snapshot=SimpleNamespace(curve_version=3),
            bonuses={
                agent_id: SimpleNamespace(factor=1.0, bonus=0.0, snapshot_id=uuid4())
            },
        ),
    )

    displayed = public_endpoint._displayed_efficiency_factors(view, {agent_id: row})
    _legacy, official = public_endpoint._fleet_safe_efficiency_adjustments(
        {},
        displayed if fold_enabled else {},
        factor_fleet_ready=False,
    )
    entry = public_endpoint._public_entry(
        1,
        row,
        "v9-agent",
        1,
        official_composite=0.8,
        pre_efficiency_composite=0.8,
        efficiency_factor=displayed[agent_id],
        efficiency_fold_applied=agent_id in official,
        v9_confirmation=V9ConfirmationPublicProjection(result_status="base_only"),
    )

    assert displayed == {agent_id: 1.0}
    assert official == {}
    assert entry.efficiency_factor == pytest.approx(1.0)
    assert entry.effective_composite == pytest.approx(0.8)
    assert entry.official_composite == pytest.approx(0.8)
    assert entry.efficiency_fold_applied is False


@pytest.mark.parametrize(
    ("projection", "expected_status", "expected_full"),
    [
        (None, "base_only", None),
        (
            V9ConfirmationPublicProjection(result_status="provisional"),
            "provisional",
            None,
        ),
        (
            V9ConfirmationPublicProjection(
                result_status="full_confirmed",
                full_confirmed_composite=0.65,
                evidence_sha256="ab" * 32,
            ),
            "full_confirmed",
            0.65,
        ),
    ],
)
def test_public_leaderboard_serializes_unambiguous_v9_confirmation_state(
    projection: V9ConfirmationPublicProjection | None,
    expected_status: str,
    expected_full: float | None,
) -> None:
    row = LedgerRow(
        miner_hotkey=_MINER_A,
        agent_id=UUID(int=9),
        composite=0.75,
        tool_mean=0.75,
        memory_mean=0.75,
        first_seen=datetime(2026, 8, 8, tzinfo=UTC),
        sha256="ab" * 32,
        size_bytes=123,
        run_id="v9-public-projection",
        seed=42,
        validator_hotkey=_VALIDATOR_C,
        signature=None,
        status=AgentStatus.SCORED,
        bench_version=9,
        n=280,
        eligible=True,
    )

    payload = public_endpoint._public_entry(
        1,
        row,
        "v9-agent",
        1,
        finalized=expected_status == "full_confirmed",
        v9_confirmation=projection,
    ).model_dump(mode="json")

    assert payload["v9_confirmation_status"] == expected_status
    assert payload.get("v9_full_confirmed_composite") == expected_full
    assert payload["finalized"] is (expected_status == "full_confirmed")
    assert payload["rank"] == (1 if expected_status == "full_confirmed" else None)


def test_public_leaderboard_serializes_router_shadow_state() -> None:
    """The router shadow surface is display-only: measured composite keyed by
    hotkey, queued marker when a ledger exists, nothing at all without one."""
    row = LedgerRow(
        miner_hotkey=_MINER_A,
        agent_id=UUID(int=9),
        composite=0.75,
        tool_mean=0.75,
        memory_mean=0.75,
        first_seen=datetime(2026, 8, 8, tzinfo=UTC),
        sha256="ab" * 32,
        size_bytes=123,
        run_id="router-shadow-serialization",
        seed=42,
        validator_hotkey=_VALIDATOR_C,
        signature=None,
        status=AgentStatus.SCORED,
        bench_version=9,
        n=280,
        eligible=True,
    )
    measured = public_endpoint._public_entry(
        1,
        row,
        "v9-agent",
        1,
        finalized=True,
        router_shadow_by_hotkey={_MINER_A: 0.4285},
    ).model_dump(mode="json")
    assert measured["router_shadow_composite"] == pytest.approx(0.4285)
    assert measured["router_shadow_status"] == "measured"

    queued = public_endpoint._public_entry(
        1,
        row,
        "v9-agent",
        1,
        finalized=True,
        router_shadow_by_hotkey={_MINER_B: 0.9},
        router_shadow_queued=True,
    ).model_dump(mode="json")
    assert "router_shadow_composite" not in queued
    assert queued["router_shadow_status"] == "queued"

    off = public_endpoint._public_entry(
        1,
        row,
        "v9-agent",
        1,
        finalized=True,
    ).model_dump(mode="json")
    assert "router_shadow_composite" not in off
    assert "router_shadow_status" not in off


def test_public_v9_base_projection_is_typed_and_fails_closed() -> None:
    vector_path = (
        Path(__file__).resolve().parents[6]
        / "services/dittobench-api/testdata/v9_base_contract_vectors.json"
    )
    details = json.loads(vector_path.read_text())["vectors"][0]["details"]

    projected = public_endpoint._safe_v9_base({"v9_base": details})

    assert projected is not None
    assert projected.score_gates.model_use.result == "passed"
    assert projected.score_gates.authoritative_tool.result == "passed"
    assert public_endpoint._safe_v9_base({"v9_base": {"bench_version": 9}}) is None

    score = public_endpoint._public_validator_score(
        SimpleNamespace(
            validator_hotkey=_VALIDATOR_C,
            composite=details["effective_composite_micros"] / 1_000_000,
            tool_mean=0.8,
            memory_mean=0.7,
            median_ms=500,
            n=114,
            seed=42,
            run_id=details["run_id"],
            signature="ab" * 64,
            generated_at=datetime(2026, 8, 8, tzinfo=UTC),
            details={
                "bench_version": 9,
                "dataset_sha256": details["dataset_sha256"],
                "transcript_sha256": details["transcript_sha256"],
                "v9_base": details,
            },
        )
    )
    assert score.v9_base is not None
    assert (
        score.model_dump(mode="json")["v9_base"]["score_gates"]["model_use"]["result"]
        == "passed"
    )


# Passing v12 model-dependence: required on every bench_version>=12 digest.
# Pre-v12 vectors omit it; restamping the epoch without this block is invalid.
_PASSING_V12_MODEL_DEPENDENCE = {
    "administered_cases": 10,
    "eligible_cases": 10,
    "dependent_cases": 10,
    "independent_cases": 0,
    "slice_attribution_complete": True,
    "dependence_bps": 10000,
    "threshold_bps": 1,
    "result": "passed",
    "factor_bps": 10000,
}


# Passing v13 claim-provenance summary: required on every bench_version>=13
# digest (the scorer attaches it to every v13 run). Identity factor.
_PASSING_V13_CLAIM_PROVENANCE = {
    "administered_cases": 10,
    "eligible_cases": 10,
    "not_model_emitted_cases": 0,
    "answer_in_prompt_cases": 0,
    "flagged_cases": 0,
    "unattributed_call_cases": 0,
    "unsettled_cases": 0,
    "zeroed_cases": 0,
    "attribution_complete": True,
    "posture": "shadow",
    "flagged_bps": 0,
    "result": "passed",
    "factor_bps": 10000,
}


def _score_gates_for_version(score_gates: dict, bench_version: int) -> dict:
    """Rewrite a v9+ gate payload for another epoch of the same contract."""
    payload = dict(score_gates)
    payload["bench_version"] = bench_version
    if bench_version >= 12:
        payload.setdefault("model_dependence", dict(_PASSING_V12_MODEL_DEPENDENCE))
    else:
        payload.pop("model_dependence", None)
        payload.pop("inference_latency", None)
        payload.pop("answer_stuffing", None)
    if bench_version >= 13:
        payload.setdefault("claim_provenance", dict(_PASSING_V13_CLAIM_PROVENANCE))
    else:
        payload.pop("claim_provenance", None)
    return payload


def _restamped_v9_base(details: dict, bench_version: int) -> dict:
    """The same signed root re-derived for another epoch of the same contract.

    The evidence binds ``score_gates.bench_version`` to its own and pins the
    gate digest. A bump through v11 rewrites those fields together; v12 also
    binds ``model_dependence``, which is the shape a carried-forward validator
    reports.
    """
    from ditto_screening_protocol.bench_v9 import V9ScoreGateEvidence

    stamped = json.loads(json.dumps(details))
    stamped["bench_version"] = bench_version
    stamped["score_gates"] = _score_gates_for_version(
        stamped["score_gates"], bench_version
    )
    stamped["score_gates_sha256"] = V9ScoreGateEvidence.model_validate(
        stamped["score_gates"]
    ).digest_hex()
    return stamped


def _upper_bound(model: type[BaseModel], field: str) -> float | None:
    """The declared ``le`` on a model field, or None when it is unbounded."""
    for meta in model.model_fields[field].metadata:
        bound = getattr(meta, "le", None)
        if bound is not None:
            return float(bound)
    return None


def _zero_inference_v9_base(details: dict, bench_version: int) -> dict:
    """The signed root a proven zero-inference run now produces on v9/v10/v11.

    Mirrors what ``applyV9BaseEvidence`` emits once the model-use gate reads
    ``zero_inference``: every relay counter at zero, factor ``0``, and the
    enforce multiplier collapsing the effective composite to ``0``.
    """
    from ditto_screening_protocol.bench_v9 import V9ScoreGateEvidence

    stamped = _restamped_v9_base(details, bench_version)
    model_use = stamped["score_gates"]["model_use"]
    model_use.update(
        successful_inference_cases=0,
        missing_inference_cases=model_use["eligible_cases"],
        observed_requests=0,
        successful_requests=0,
        prompt_tokens=0,
        completion_tokens=0,
        request_coverage_bps=0,
        coverage_bps=0,
        result="zero_inference",
        factor_bps=0,
    )
    stamped["score_gates_sha256"] = V9ScoreGateEvidence.model_validate(
        stamped["score_gates"]
    ).digest_hex()
    stamped["semantic_gate_factor_bps"] = 0
    stamped["applied_gate_factor_bps"] = 0
    stamped["effective_composite_micros"] = 0
    stamped["effective_stderr_micros"] = 0
    return stamped


def test_public_v9_base_projection_degrades_instead_of_raising(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A drift that does slip through must cost a panel, not the endpoint.

    Stands in a public model narrower than the signed contract -- the exact
    shape of the ``Literal[9]`` regression -- and asserts the projection
    swallows it. Without this the next carried-forward epoch takes both public
    detail endpoints down again before anyone reads the contract test above.
    """
    vector_path = (
        Path(__file__).resolve().parents[6]
        / "services/dittobench-api/testdata/v9_base_contract_vectors.json"
    )
    details = json.loads(vector_path.read_text())["vectors"][0]["details"]

    class _DriftedPublicV9BaseEvidence(PublicV9BaseEvidence):
        bench_version: Literal[9999]  # type: ignore[assignment]

    monkeypatch.setattr(
        public_endpoint, "PublicV9BaseEvidence", _DriftedPublicV9BaseEvidence
    )

    with caplog.at_level(logging.ERROR):
        assert public_endpoint._safe_public_v9_base({"v9_base": details}) is None
    assert "public allowlist has drifted" in caplog.text


# The generator release each bench version pins, and the version flag that
# release accepts. These are not cosmetic: v0.7.0 predates `-bench-version` and
# fails with "flag provided but not defined" if it is passed, while every
# release from v0.8.0 on requires it (the flag defaults to 0 and the binary
# exits 2 with "-bench-version is required"). Each row below was verified by
# running the rendered command against the real generator and confirming it
# exits 0 and prints a dataset_sha256.
_EXPECTED_DATASET_COMMANDS = (
    (2, "v0.7.0", ""),
    (7, "v0.12.0", " -bench-version 7"),
)


@pytest.mark.parametrize(
    ("bench_version", "datagen_version", "version_flag"), _EXPECTED_DATASET_COMMANDS
)
def test_dataset_command_renders_a_runnable_generator_invocation(
    bench_version: int, datagen_version: str, version_flag: str
) -> None:
    """Both public commands must actually run, not just look plausible.

    A command that exits 2 is worse than no command at all: it still reads as
    auditable to anyone skimming the leaderboard.
    """
    base = (
        "go run github.com/ditto-assistant/dittobench-datagen/cmd/"
        f"generate@{datagen_version}{version_flag} -seed 987654321 -run-size full"
    )

    verification = public_endpoint._dataset_command(
        seed=987654321,
        run_size="full",
        bench_version=bench_version,
        sha_only=True,
    )
    reproduction = public_endpoint._dataset_command(
        seed=987654321,
        run_size="full",
        bench_version=bench_version,
        sha_only=False,
    )

    assert verification == f"{base} -sha"
    assert reproduction == f"{base} -out dataset.json"


def test_future_dataset_command_uses_exact_monorepo_source(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setitem(
        public_endpoint._DATAGEN_MONOREPO_REF_BY_BENCH_VERSION,
        8,
        "v1.2.3",
    )
    command = public_endpoint._dataset_command(
        seed=17, run_size="full", bench_version=8, sha_only=False
    )

    assert command is not None
    assert "https://github.com/ditto-assistant/ditto-subnet.git" in command
    assert "fetch --depth=1 origin v1.2.3" in command
    assert 'cd "$tmp/ditto-subnet/research/dittobench-datagen"' in command
    assert "go run ./cmd/generate -bench-version 8" in command
    assert '-out "$output"' in command


def _install_db(app: FastAPI, maker: async_sessionmaker[AsyncSession]) -> None:
    async def _session() -> AsyncIterator[AsyncSession]:
        async with maker() as s:
            yield s

    app.dependency_overrides[get_session] = _session


async def _seed_scored(
    maker: async_sessionmaker[AsyncSession],
    *,
    miner: str,
    composite: float,
    tool_mean: float,
    memory_mean: float,
    status: AgentStatus = AgentStatus.SCORED,
    median_ms: int = 500,
    generated_at: datetime = datetime(2026, 6, 8, 12, 0, 0, tzinfo=UTC),
    recorded_at: datetime | None = None,
    details: dict | None = None,
    bench_version: int = _ERA,
) -> None:
    async with maker() as s, s.begin():
        agent = Agent(
            agent_id=uuid4(),
            miner_hotkey=miner,
            name="agent",
            sha256="ab" * 32,
            size_bytes=524288,
            status=status,
            created_at=datetime.now(UTC),
        )
        s.add(agent)
        await s.flush()
        # A full quorum: authority ledger reads omit sub-quorum rows.
        for quorum_hotkey in (_VALIDATOR_C, *_QUORUM_WITNESSES):
            await upsert_score(
                s,
                agent_id=agent.agent_id,
                validator_hotkey=quorum_hotkey,
                run_id="run_1",
                seed=42,
                composite=composite,
                tool_mean=tool_mean,
                memory_mean=memory_mean,
                median_ms=median_ms,
                n=20,
                generated_at=generated_at,
                signature="ab" * 64,
                details=details,
                bench_version=bench_version,
            )
        if recorded_at is not None:
            for quorum_hotkey in (_VALIDATOR_C, *_QUORUM_WITNESSES):
                score = await s.get(
                    Score, (agent.agent_id, bench_version, quorum_hotkey)
                )
                assert score is not None
                score.created_at = recorded_at
                score.updated_at = recorded_at


async def _seed_k3(
    maker: async_sessionmaker[AsyncSession],
    *,
    miner: str,
    composites: list[float],
    status: AgentStatus = AgentStatus.SCORED,
    dataset_seed: int | None = 987654321,
    dataset_sha256: str | None = "cd" * 32,
    dataset_run_size: str | None = "full",
    dataset_seed_block: int | None = 4321,
    dataset_seed_block_hash: str | None = "0x" + "9f" * 32,
    details: dict | None = None,
    base_time: datetime = datetime(2026, 6, 8, 12, 0, 0, tzinfo=UTC),
    created_at: datetime | None = None,
    accepted_tickets: bool = True,
    queue_ready: bool = True,
    sha256: str = "ab" * 32,
) -> str:
    """Seed one agent scored by ``len(composites)`` distinct validators.

    Returns the agent_id (hex str) so a test can hit the detail endpoint.

    ``accepted_tickets`` records the SCORED ticket each score came from, which
    is the only shape production ever has: a validator cannot post a score
    without holding a ticket for the submission. It matters because the
    allocator's contender lane counts *accepted tickets*, not recorded scores,
    so a fixture with scores and no tickets silently disables the lane it is
    trying to exercise.

    ``queue_ready`` writes the verified screened image and the dataset pin the
    live contract requires of a queue candidate. Same reasoning: from v7 on, a
    submission missing either is filtered out of the queue entirely, so a
    fixture without them quietly stops exercising the lane it set up. Pass
    ``False`` only when the submission is meant to be unservable.
    """
    validators = [
        "5GrwvaEF5zXb26Fz9rcQpDWS57CtERHpNehXCPcNoHGKutQY",
        "5FHneW46xGXgs5mUiveU4sbTyGBzmstUspZC92UhjJM694ty",
        "5DhaT8U7LVwnnJNUU8VL1XEipicatoaDVVq7cHo227gogVZm",
        "5CZq6MdanxF3j8ACp8oVtiaphTeyrA7QFPU92ke2jEFzK1mp",
    ]
    agent_id = uuid4()
    bench_version = int(details.get("bench_version", _ERA)) if details else _ERA
    async with maker() as s, s.begin():
        agent = Agent(
            agent_id=agent_id,
            miner_hotkey=miner,
            name="agent",
            sha256=sha256,
            size_bytes=524288,
            status=status,
            dataset_seed=dataset_seed,
            dataset_sha256=dataset_sha256,
            dataset_run_size=dataset_run_size,
            dataset_seed_block=dataset_seed_block,
            dataset_seed_block_hash=dataset_seed_block_hash,
            created_at=created_at or datetime.now(UTC),
            **(
                _screened_image(agent_id, created_at or datetime.now(UTC))
                if queue_ready
                else {}
            ),
        )
        s.add(agent)
        await s.flush()
        # The pin mirrors the agent's own dataset columns: a fixture that says
        # this submission has no dataset must not be handed one through the
        # back door, because "no pinned dataset" is a state the pipeline
        # reports on.
        if queue_ready and dataset_seed is not None and dataset_sha256 is not None:
            s.add(
                _dataset_pin(
                    agent_id,
                    bench_version,
                    seed=dataset_seed,
                    sha256=dataset_sha256,
                    run_size=dataset_run_size or "full",
                )
            )
        for i, composite in enumerate(composites):
            await upsert_score(
                s,
                agent_id=agent_id,
                validator_hotkey=validators[i],
                run_id=f"run_{i}",
                seed=dataset_seed or 0,
                composite=composite,
                tool_mean=composite,
                memory_mean=composite,
                median_ms=500,
                n=110,
                generated_at=base_time + timedelta(minutes=i),
                signature="ab" * 64,
                details=details,
                bench_version=bench_version,
            )
            if accepted_tickets:
                s.add(
                    ValidatorTicket(
                        agent_id=agent_id,
                        bench_version=bench_version,
                        validator_hotkey=validators[i],
                        slot_id="slot-0",
                        status=TicketStatus.SCORED,
                        purpose=TicketPurpose.CANONICAL_QUORUM,
                        purpose_revision=1,
                        issued_at=base_time + timedelta(minutes=i),
                        deadline=base_time + timedelta(minutes=i + 90),
                        attempt_count=1,
                        manual_retry_grants=0,
                    )
                )
    return str(agent_id)


async def _seed_top_five_floor(
    maker: async_sessionmaker[AsyncSession],
    *,
    fifth_place: float = 0.80,
    bench_version: int = _ERA,
) -> None:
    for rank, marker in enumerate(("A", "B", "C", "D", "E")):
        composite = fifth_place + (4 - rank) * 0.01
        await _seed_k3(
            maker,
            miner="5" + marker * 47,
            composites=[composite, composite, composite],
            details={"bench_version": bench_version},
        )


async def _seed_top_ten_floor(
    maker: async_sessionmaker[AsyncSession],
    *,
    tenth_place: float = 0.60,
    bench_version: int = _ERA,
) -> None:
    for rank, marker in enumerate("ABCDEFGHJK"):
        composite = tenth_place + (9 - rank) * 0.01
        await _seed_k3(
            maker,
            miner="5" + marker * 47,
            composites=[composite, composite, composite],
            details={"bench_version": bench_version},
        )


async def _seed_agent(
    maker: async_sessionmaker[AsyncSession],
    *,
    miner: str,
    status: AgentStatus = AgentStatus.UPLOADED,
    name: str = "agent",
    created_at: datetime | None = None,
    screening_reason: str | None = None,
    duplicate_of: UUID | None = None,
    review_reason: str | None = None,
    screening_policy_version: int = 0,
    queue_ready: bool = True,
) -> str:
    """Seed a submission with no score (e.g. still uploaded/evaluating)."""
    agent_id = uuid4()
    arrived_at = created_at or datetime.now(UTC)
    async with maker() as s, s.begin():
        s.add(
            Agent(
                agent_id=agent_id,
                miner_hotkey=miner,
                name=name,
                sha256="cd" * 32,
                size_bytes=524288,
                status=status,
                created_at=arrived_at,
                screening_reason=screening_reason,
                duplicate_of=duplicate_of,
                review_reason=review_reason,
                screening_policy_version=screening_policy_version,
                **(_screened_image(agent_id, arrived_at) if queue_ready else {}),
            )
        )
        if queue_ready:
            s.add(_dataset_pin(agent_id))
    return str(agent_id)


async def _seed_payment(
    maker: async_sessionmaker[AsyncSession],
    *,
    agent_id: str,
    miner_hotkey: str,
    miner_coldkey: str,
    index: int,
) -> None:
    """Attach a payment-time coldkey to a seeded submission.

    The owner identity the validator ticket allocator and the emission ledger
    both partition on lives here, not on the agent row.
    """
    async with maker() as s, s.begin():
        s.add(
            EvaluationPayment(
                block_hash=f"0xpayment-{index}",
                extrinsic_index=index,
                agent_id=UUID(agent_id),
                miner_hotkey=miner_hotkey,
                miner_coldkey=miner_coldkey,
                amount_rao=1,
                tao_usd_rate=Decimal("1"),
                dest_address="5Destination",
                timestamp=datetime.now(UTC),
            )
        )


async def _drain_weight_refreshes(app: FastAPI) -> None:
    """Await any in-flight background weight-matrix refresh.

    The endpoint refreshes off the request path, so a test that wants to observe
    the *result* of a refresh has to wait for it rather than assume the next
    request sees it.
    """
    tasks = getattr(app.state, "public_chain_weights_tasks", None)
    if isinstance(tasks, set) and tasks:
        await asyncio.gather(*list(tasks), return_exceptions=True)


def _weights_snapshot(epoch: ChainEpoch | None = None) -> ChainWeightsSnapshot:
    """One revealed vector, enough to assert the projection and the cache."""
    return ChainWeightsSnapshot(
        netuid=118,
        block=8_639_503,
        block_hash="0x" + "ab" * 32,
        owner_hotkey=_MINER_B,
        vectors=(
            ChainWeightVector(
                validator_uid=25,
                validator_hotkey=_VALIDATOR_C,
                weights=(ChainWeight(uid=169, hotkey=_MINER_A, value=14745),),
            ),
        ),
        epoch=epoch,
        block_timestamp=None if epoch is None else 1_787_342_712,
    )


def _chain_epoch() -> ChainEpoch:
    """SN118's real cadence: a 360-block tempo with 15 blocks left to run."""
    return ChainEpoch(
        tempo=360,
        last_step_block=8_639_158,
        blocks_since_last_step=345,
        next_epoch_block=8_639_518,
        blocks_until_next_epoch=15,
        commit_reveal_enabled=True,
        reveal_period_epochs=1,
        weights_rate_limit=100,
    )


async def _seed_pin(
    maker: async_sessionmaker[AsyncSession],
    *,
    epoch_index: int,
    champion: tuple[UUID, str],
    tail: tuple[UUID, str],
    incumbent: UUID | None = None,
    crown_mode: str | None = None,
    popi_weight_envelope: dict | None = None,
) -> None:
    """One pin whose stored entries fold to ``champion`` then ``tail``."""
    first_seen = datetime(2026, 9, 1, tzinfo=UTC)

    def entry(agent_id: UUID, hotkey: str, composite: float, seen: datetime) -> dict:
        return {
            "miner_hotkey": hotkey,
            "agent_id": str(agent_id),
            "composite": composite,
            "n": 120,
            "first_seen": seen.isoformat(),
            "sha256": "ab" * 32,
            "run_id": "run",
            "seed": 1,
            "validator_hotkey": _VALIDATOR_C,
            "status": "scored",
            "bench_version": _ERA,
        }

    served: dict = {"crown_mode": crown_mode, "burn_share": 0.0}
    if popi_weight_envelope is not None:
        served["popi_weight_envelope"] = popi_weight_envelope

    async with maker() as session, session.begin():
        session.add(
            LedgerEpochSnapshot(
                snapshot_id=uuid4(),
                netuid=118,
                epoch_index=epoch_index,
                last_epoch_block=epoch_index * 360,
                pinned_block=epoch_index * 360 + 2,
                pinned_block_hash="0x" + "ab" * 32,
                pinned_at=datetime(2026, 9, 10, tzinfo=UTC),
                bench_version=_ERA,
                entries=[
                    entry(champion[0], champion[1], 0.80, first_seen),
                    entry(tail[0], tail[1], 0.79, first_seen + timedelta(hours=1)),
                ],
                context={
                    "served": served,
                    "schedule": {"next_epoch_block": epoch_index * 360 + 360},
                },
                champion_agent_id=champion[0],
                champion_owner_root="owner:" + champion[1],
                incumbent_agent_id=incumbent,
                ledger_digest=f"{epoch_index:064x}",
            )
        )


class TestPublicLedgerEpochs:
    async def test_live_mode_reports_itself_and_board_omits_the_pin(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        _install_db(app, session_maker)
        app.state.session_maker = session_maker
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
                    reason="serve the live ledger read",
                    actor="operator@example.com",
                )
            )
        app.state.continual_retest_settings.invalidate()
        response = await client.get("/api/v1/public/ledger-epochs")
        assert response.status_code == 200
        assert response.json() == {
            "generated_at": response.json()["generated_at"],
            "mode": "live",
            "count": 0,
            "epochs": [],
        }


class TestPublicWeightsPinAgreement:
    async def test_vectors_are_classified_against_the_current_pin(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        _install_db(app, session_maker)
        app.state.session_maker = session_maker
        a, b = uuid4(), uuid4()
        # Pin 25_028 folds to A 65 / B 14; pin 25_027 was the other way around.
        await _seed_pin(
            session_maker,
            epoch_index=25_027,
            champion=(b, _MINER_B),
            tail=(a, _MINER_A),
        )
        await _seed_pin(
            session_maker,
            epoch_index=25_028,
            champion=(a, _MINER_A),
            tail=(b, _MINER_B),
        )
        now = datetime.now(UTC)
        async with session_maker() as session, session.begin():
            session.add(
                ValidatorHeartbeat(
                    validator_hotkey=_VALIDATOR_C,
                    software_version="0.250.0",
                    protocol_version=27,
                    code_digest="ab" * 32,
                    state="idle",
                    reported_at=now,
                    seen_at=now,
                    signature="cd" * 64,
                    weights_fold={
                        "epoch_index": 25_028,
                        "ledger_digest": f"{25_028:064x}",
                        "vector_digest": "ef" * 32,
                        "folded_at": int(now.timestamp()),
                    },
                )
            )
        snapshot = ChainWeightsSnapshot(
            netuid=118,
            block=9_033_500,
            block_hash="0x" + "ab" * 32,
            owner_hotkey=None,
            vectors=(
                ChainWeightVector(
                    validator_uid=25,
                    validator_hotkey=_VALIDATOR_C,
                    weights=(
                        ChainWeight(uid=1, hotkey=_MINER_A, value=42598),
                        ChainWeight(uid=2, hotkey=_MINER_B, value=9175),
                    ),
                ),
                ChainWeightVector(
                    validator_uid=26,
                    validator_hotkey="5" + "D" * 47,
                    weights=(
                        ChainWeight(uid=2, hotkey=_MINER_B, value=42598),
                        ChainWeight(uid=1, hotkey=_MINER_A, value=9175),
                    ),
                ),
                ChainWeightVector(
                    validator_uid=27,
                    validator_hotkey="5" + "E" * 47,
                    weights=(ChainWeight(uid=1, hotkey=_MINER_A, value=65535),),
                ),
            ),
        )
        app.state.chain = SimpleNamespace(get_weights=AsyncMock(return_value=snapshot))

        body = (await client.get("/api/v1/public/weights")).json()
        by_uid = {vector["validator_uid"]: vector for vector in body["vectors"]}
        assert by_uid[25]["matches_pin"] == "current"
        assert by_uid[25]["fold"]["epoch_index"] == 25_028
        assert by_uid[26]["matches_pin"] == "previous"
        assert by_uid[26]["fold"] is None
        assert by_uid[27]["matches_pin"] == "diverged"
        assert body["pin_agreement"] == {
            "epoch_index": 25_028,
            "previous_epoch_index": 25_027,
            "matching": 1,
            "total": 3,
        }

    async def test_without_a_pin_agreement_is_unknown(
        self, app: FastAPI, client: httpx.AsyncClient
    ) -> None:
        app.state.chain = SimpleNamespace(
            get_weights=AsyncMock(return_value=_weights_snapshot())
        )
        body = (await client.get("/api/v1/public/weights")).json()
        assert body["pin_agreement"] is None
        assert body["vectors"][0]["matches_pin"] == "unknown"
        assert body["vectors"][0]["fold"] is None

    async def test_popi_enforce_pins_match_popi_vectors_and_flag_stale_legacy(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        _install_db(app, session_maker)
        app.state.session_maker = session_maker
        a, b = uuid4(), uuid4()
        popi_1 = "5" + "P" * 47
        popi_2 = "5" + "Q" * 47
        popi_dereg = "5" + "R" * 47
        burn = "5" + "Z" * 47
        # Pin 27140 and 27141 both store legacy entries alongside PoPI enforce.
        await _seed_pin(
            session_maker,
            epoch_index=27_140,
            champion=(a, _MINER_A),
            tail=(b, _MINER_B),
            popi_weight_envelope={
                "mode": "enforce",
                "weights": {popi_1: 0.45, popi_2: 0.35},
                "burn_fraction": 0.20,
                "effective_burn_bps": 2000,
            },
        )
        await _seed_pin(
            session_maker,
            epoch_index=27_141,
            champion=(a, _MINER_A),
            tail=(b, _MINER_B),
            popi_weight_envelope={
                "mode": "enforce",
                "weights": {popi_1: 0.60, popi_2: 0.20, popi_dereg: 0.10},
                "burn_fraction": 0.10,
                "effective_burn_bps": 1000,
            },
        )
        # Registered hotkeys omit popi_dereg, so validators normalize 0.6/0.2 -> 75/25.
        snapshot = ChainWeightsSnapshot(
            netuid=118,
            block=9_794_160,
            block_hash="0x" + "ab" * 32,
            owner_hotkey=burn,
            registered_hotkeys=frozenset({popi_1, popi_2, _MINER_A, _MINER_B, burn}),
            vectors=(
                # Healthy validator on current PoPI pin (75/25 + burn).
                ChainWeightVector(
                    validator_uid=25,
                    validator_hotkey=_VALIDATOR_C,
                    weights=(
                        ChainWeight(uid=85, hotkey=popi_1, value=65535),
                        ChainWeight(uid=60, hotkey=popi_2, value=21845),
                        ChainWeight(uid=0, hotkey=burn, value=9709),
                    ),
                ),
                # Healthy validator one pin behind (previous PoPI pin 45/35 + burn).
                ChainWeightVector(
                    validator_uid=26,
                    validator_hotkey="5" + "D" * 47,
                    weights=(
                        ChainWeight(uid=85, hotkey=popi_1, value=65535),
                        ChainWeight(uid=60, hotkey=popi_2, value=50972),
                        ChainWeight(uid=0, hotkey=burn, value=29127),
                    ),
                ),
                # Genuinely stale validator still emitting legacy KOTH weights.
                ChainWeightVector(
                    validator_uid=70,
                    validator_hotkey="5" + "E" * 47,
                    weights=(
                        ChainWeight(uid=1, hotkey=_MINER_A, value=42598),
                        ChainWeight(uid=2, hotkey=_MINER_B, value=9175),
                    ),
                ),
            ),
        )
        app.state.chain = SimpleNamespace(get_weights=AsyncMock(return_value=snapshot))

        body = (await client.get("/api/v1/public/weights")).json()
        by_uid = {vector["validator_uid"]: vector for vector in body["vectors"]}
        assert by_uid[25]["matches_pin"] == "current"
        assert by_uid[26]["matches_pin"] == "previous"
        assert by_uid[70]["matches_pin"] == "diverged"
        assert body["pin_agreement"] == {
            "epoch_index": 27_141,
            "previous_epoch_index": 27_140,
            "matching": 1,
            "total": 3,
        }

    async def test_popi_hybrid_pins_match_blended_vectors(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        _install_db(app, session_maker)
        app.state.session_maker = session_maker
        a, b = uuid4(), uuid4()
        popi_1 = "5" + "P" * 47
        burn = "5" + "Z" * 47
        # Legacy folds to A=65/79, B=14/79; 50/50 hybrid with PoPI burn=0 ->
        # A=0.5*(65/79), B=0.5*(14/79), popi_1=0.5.
        await _seed_pin(
            session_maker,
            epoch_index=27_142,
            champion=(a, _MINER_A),
            tail=(b, _MINER_B),
            popi_weight_envelope={
                "mode": "hybrid",
                "hybrid_popi_share_bps": 5000,
                "weights": {popi_1: 1.0},
                "burn_fraction": 0.0,
            },
        )
        snapshot = ChainWeightsSnapshot(
            netuid=118,
            block=9_794_520,
            block_hash="0x" + "cd" * 32,
            owner_hotkey=burn,
            registered_hotkeys=frozenset({popi_1, _MINER_A, _MINER_B, burn}),
            vectors=(
                ChainWeightVector(
                    validator_uid=25,
                    validator_hotkey=_VALIDATOR_C,
                    weights=(
                        ChainWeight(uid=85, hotkey=popi_1, value=65535),
                        ChainWeight(
                            uid=1,
                            hotkey=_MINER_A,
                            value=round(65535 * (65 / 79)),
                        ),
                        ChainWeight(
                            uid=2,
                            hotkey=_MINER_B,
                            value=round(65535 * (14 / 79)),
                        ),
                    ),
                ),
                ChainWeightVector(
                    validator_uid=70,
                    validator_hotkey="5" + "E" * 47,
                    weights=(
                        ChainWeight(uid=1, hotkey=_MINER_A, value=42598),
                        ChainWeight(uid=2, hotkey=_MINER_B, value=9175),
                    ),
                ),
            ),
        )
        app.state.chain = SimpleNamespace(get_weights=AsyncMock(return_value=snapshot))

        body = (await client.get("/api/v1/public/weights")).json()
        by_uid = {vector["validator_uid"]: vector for vector in body["vectors"]}
        assert by_uid[25]["matches_pin"] == "current"
        assert by_uid[70]["matches_pin"] == "diverged"
        assert body["pin_agreement"] == {
            "epoch_index": 27_142,
            "previous_epoch_index": None,
            "matching": 1,
            "total": 2,
        }


class TestPublicValidationFailureCode:
    def test_exact_agent_and_infra_codes(self) -> None:
        assert (
            public_validation_failure_code("inference_allowance_exhausted")
            == "inference_allowance_exhausted"
        )
        assert (
            public_validation_failure_code("inference_lane_saturated")
            == "inference_lane_saturated"
        )

    def test_seed_deadline_is_published_without_attribution(self) -> None:
        assert (
            public_validation_failure_code("seed_deadline_exceeded")
            == "seed_deadline_exceeded"
        )
        assert (
            public_validation_failure_code(
                "model_relay_unavailable:seed_deadline_exceeded"
            )
            is None
        )

    def test_prefixed_admission_code(self) -> None:
        assert (
            public_validation_failure_code(
                "inference_request_rejected:request_too_large"
            )
            == "request_too_large"
        )

    def test_unknown_detail_stays_private(self) -> None:
        assert public_validation_failure_code(None) is None
        assert public_validation_failure_code("model_relay_unavailable") is None
        assert (
            public_validation_failure_code("model_relay_unavailable:not_a_public_cause")
            is None
        )
        assert (
            public_validation_failure_code("database error: concurrent use forbidden")
            is None
        )


class TestPublicChainWeights:
    async def test_publishes_the_countdown_to_the_next_emission(
        self, app: FastAPI, client: httpx.AsyncClient
    ) -> None:
        """Miners ask when they get paid; the epoch tick is the honest answer."""
        app.state.chain = SimpleNamespace(
            get_weights=AsyncMock(return_value=_weights_snapshot(_chain_epoch()))
        )

        response = await client.get("/api/v1/public/weights")

        assert response.status_code == 200
        epoch = response.json()["epoch"]
        assert epoch["tempo_blocks"] == 360
        assert epoch["block_seconds"] == 12.0
        assert epoch["epoch_seconds"] == 4320.0
        assert epoch["last_epoch_block"] == 8_639_158
        assert epoch["next_epoch_block"] == 8_639_518
        assert epoch["blocks_since_last_epoch"] == 345
        assert epoch["blocks_until_next_epoch"] == 15
        assert epoch["commit_reveal_enabled"] is True
        assert epoch["reveal_period_epochs"] == 1
        assert epoch["weights_rate_limit_blocks"] == 100
        # Anchored on the snapshot block's own on-chain clock (1787342712) plus
        # 15 blocks of 12s, NOT on the API server's clock: the target has to be
        # the same instant for every reader, including one served from cache.
        assert epoch["next_epoch_at"] == "2026-08-21T20:08:12Z"

    async def test_caches_the_matrix_instead_of_reading_chain_per_request(
        self, app: FastAPI, client: httpx.AsyncClient
    ) -> None:
        app.state.chain = SimpleNamespace(
            get_weights=AsyncMock(return_value=_weights_snapshot())
        )

        first = await client.get("/api/v1/public/weights")
        second = await client.get("/api/v1/public/weights")

        assert first.status_code == 200
        assert second.status_code == 200
        assert second.json()["block"] == 8_639_503
        assert second.json()["stale"] is False
        # The whole point: N dashboard polls must not become N substrate reads.
        app.state.chain.get_weights.assert_awaited_once_with(118)

    async def test_serves_last_known_good_when_refresh_times_out(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        get_weights = AsyncMock(return_value=_weights_snapshot())
        app.state.chain = SimpleNamespace(get_weights=get_weights)
        assert (await client.get("/api/v1/public/weights")).status_code == 200

        async def _never_returns(_netuid: int) -> ChainWeightsSnapshot:
            await asyncio.Event().wait()
            raise AssertionError("unreachable")

        monkeypatch.setattr(public_endpoint, "_CHAIN_WEIGHTS_CACHE_TTL_SECONDS", 0.0)
        monkeypatch.setattr(public_endpoint, "_CHAIN_WEIGHTS_TIMEOUT_SECONDS", 0.001)
        monkeypatch.setattr(
            public_endpoint, "_CHAIN_WEIGHTS_FAILURE_BACKOFF_SECONDS", 0.0
        )
        app.state.chain = SimpleNamespace(get_weights=_never_returns)

        assert (await client.get("/api/v1/public/weights")).status_code == 200
        await _drain_weight_refreshes(app)
        response = await client.get("/api/v1/public/weights")

        assert response.status_code == 200
        assert response.json()["stale"] is True

    async def test_backs_off_instead_of_retrying_a_failing_read_per_request(
        self, app: FastAPI, client: httpx.AsyncClient
    ) -> None:
        get_weights = AsyncMock(side_effect=ChainError("rpc unavailable"))
        app.state.chain = SimpleNamespace(get_weights=get_weights)

        first = await client.get("/api/v1/public/weights")
        second = await client.get("/api/v1/public/weights")

        assert [first.status_code, second.status_code] == [503, 503]
        # A 503 is not stored by the response cache, so without this backoff the
        # next poll would immediately run another doomed multi-second read — the
        # loop that made this endpoint fail a quarter of the time in prod.
        assert get_weights.await_count == 1

    async def test_reverts_to_503_once_the_cached_matrix_is_too_old(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        get_weights = AsyncMock(return_value=_weights_snapshot())
        app.state.chain = SimpleNamespace(get_weights=get_weights)
        assert (await client.get("/api/v1/public/weights")).status_code == 200

        monkeypatch.setattr(public_endpoint, "_CHAIN_WEIGHTS_CACHE_TTL_SECONDS", 0.0)
        monkeypatch.setattr(public_endpoint, "_CHAIN_WEIGHTS_MAX_STALE_SECONDS", -1.0)
        monkeypatch.setattr(
            public_endpoint, "_CHAIN_WEIGHTS_FAILURE_BACKOFF_SECONDS", 0.0
        )
        get_weights.side_effect = ChainError("rpc unavailable")

        response = await client.get("/api/v1/public/weights")

        # Serving indefinitely-old chain state would misrepresent it; past the
        # ceiling the endpoint says nothing rather than something wrong.
        assert response.status_code == 503


class TestPublicBenchmarkTimeline:
    async def test_new_competition_is_visible_while_awaiting_its_first_quorum(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        for version in range(10, 15):
            await _seed_k3(
                session_maker,
                miner=_MINER_A,
                composites=[0.61, 0.62] if version == 14 else [0.61, 0.62, 0.63],
                details={"bench_version": version},
            )
        _install_db(app, session_maker)
        body = (await client.get("/api/v1/public/bench/timeline")).json()
        assert [r["bench_version"] for r in body["releases"]] == [11, 12, 13, 14]
        assert {p["bench_version"] for p in body["points"]} == {11, 12, 13}

    async def test_concurrent_score_removal_keeps_remaining_dated_competitions(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        for version in (12, 13):
            await _seed_k3(
                session_maker,
                miner=_MINER_A,
                composites=[0.61, 0.62, 0.63],
                details={"bench_version": version},
            )
        original_execute = AsyncSession.execute
        removed = False

        async def remove_score_before_timestamp_read(
            session, statement, *args, **kwargs
        ):
            nonlocal removed
            if not removed and "min(scores.created_at)" in str(statement):
                removed = True
                async with session_maker() as concurrent, concurrent.begin():
                    await concurrent.execute(
                        Score.__table__.delete().where(Score.bench_version == 13)
                    )
            return await original_execute(session, statement, *args, **kwargs)

        monkeypatch.setattr(AsyncSession, "execute", remove_score_before_timestamp_read)
        _install_db(app, session_maker)
        response = await client.get("/api/v1/public/bench/timeline")
        assert removed
        assert response.status_code == 200
        body = response.json()
        assert [r["bench_version"] for r in body["releases"]] == [12]
        assert {p["bench_version"] for p in body["points"]} == {12}


def _check_finalized_admission_parity(monkeypatch):
    """Reuse public-board scenarios to check the admission contract fields."""
    original = public_endpoint.build_public_leaderboard

    async def checked(*args, **kwargs):
        full = await original(*args, **kwargs)
        # Admission consumes only the default live board; historical callers
        # keep their existing query-count contract and are outside this mode.
        if kwargs.get("bench_version") is not None or (
            len(args) > 3 and args[3] is not None
        ):
            return full
        compact = await original(*args, **kwargs, admission_only=True)

        def admission_rows(board):
            return [
                (
                    entry.rank,
                    entry.agent_id,
                    entry.bench_version,
                    entry.official_composite,
                )
                for entry in board.entries
                if entry.finalized
            ]

        assert admission_rows(compact) == admission_rows(full)
        return full

    monkeypatch.setattr(public_endpoint, "build_public_leaderboard", checked)


async def test_admission_keeps_full_confirmation_authority_and_skips_display(
    app, session_maker, record_property
):
    from fastapi import Request, Response
    from sqlalchemy import event

    from ditto.tests.api_server.endpoints.test_admin_confirmation_bundles import (
        activate_bench_version,
        seed_completed_bundle,
    )

    confirmed, _ = await seed_completed_bundle(session_maker)
    unconfirmed = await _seed_k3(
        session_maker,
        miner=_MINER_B,
        composites=[0.99] * 3,
        details={"bench_version": 9},
    )
    unconfirmed = UUID(unconfirmed)
    base_only = UUID(
        await _seed_k3(
            session_maker,
            miner="5" + "F" * 47,
            composites=[0.97] * 3,
            details={"bench_version": 9},
        )
    )
    now = datetime.now(UTC)
    async with session_maker() as session, session.begin():
        agent = await session.get(Agent, confirmed)
        assert agent is not None
        agent.miner_hotkey = _MINER_A
        for index in range(3):
            session.add(
                Score(
                    agent_id=confirmed,
                    validator_hotkey=f"validator-{index}",
                    bench_version=9,
                    run_id=f"confirmed-{index}",
                    seed=index,
                    composite=0.75,
                    tool_mean=0.75,
                    memory_mean=0.75,
                    median_ms=500,
                    n=114,
                    generated_at=now,
                )
            )
    for index, (agent_id, hotkey) in enumerate(
        ((confirmed, _MINER_A), (unconfirmed, _MINER_B))
    ):
        await _seed_payment(
            session_maker,
            agent_id=str(agent_id),
            miner_hotkey=hotkey,
            miner_coldkey="5SharedConfirmationOwner",
            index=index,
        )
    await activate_bench_version(session_maker, 9)
    _install_db(app, session_maker)
    app.state.session_maker = session_maker
    request = Request({"type": "http", "app": app})
    counts = []
    for admission_only in (False, True):
        statements = []
        async with session_maker() as session:
            bind = session.get_bind()

            def before_execute(*args, observed=statements):
                observed.append(args[2])

            event.listen(bind, "before_cursor_execute", before_execute)
            try:
                board = await public_endpoint.build_public_leaderboard(
                    request,
                    Response(),
                    session,
                    admission_only=admission_only,
                )
            finally:
                event.remove(bind, "before_cursor_execute", before_execute)
        counts.append(len(statements))
        finalized = [entry for entry in board.entries if entry.finalized]
        assert [
            (entry.rank, entry.agent_id, entry.bench_version) for entry in finalized
        ] == [(1, confirmed, 9)]
        assert finalized[0].official_composite == pytest.approx(0.65)
        assert all(entry.agent_id != unconfirmed for entry in board.entries)
        if not admission_only:
            assert any(
                entry.agent_id == base_only and not entry.finalized
                for entry in board.entries
            )
        else:
            assert len(board.entries) == 1
    record_property("admission_statement_counts", counts)
    assert counts[1] < counts[0]


class TestPublicLeaderboard:
    @pytest.fixture(autouse=True)
    def admission_parity(self, monkeypatch):
        _check_finalized_admission_parity(monkeypatch)

    async def test_leaderboard_surfaces_shared_seed_confirmation_depth(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        from ditto.db.queries.confirmation_scores import (
            ConfirmationSeedScore,
            append_confirmation_scores,
        )

        champion_id = await _seed_k3(
            session_maker,
            miner=_MINER_A,
            composites=[0.90, 0.90, 0.90],
            details={"bench_version": _ERA},
            created_at=datetime(2026, 6, 1, tzinfo=UTC),
        )
        tail_id = await _seed_k3(
            session_maker,
            miner=_MINER_B,
            composites=[0.80, 0.80, 0.80],
            details={"bench_version": _ERA},
            created_at=datetime(2026, 6, 2, tzinfo=UTC),
        )
        # A wave counts only after every emission-set member has the seed.
        async with session_maker() as s, s.begin():
            now = datetime.now(UTC)
            s.add(
                ValidatorHeartbeat(
                    validator_hotkey=_VALIDATOR_C,
                    software_version="0.27.0",
                    protocol_version=13,
                    code_digest="ab" * 32,
                    state="idle",
                    reported_at=now,
                    seen_at=now,
                    signature="cd" * 64,
                    capabilities=_scorer_capabilities(now, versions=[_ERA]),
                )
            )
            await append_confirmation_scores(
                s,
                rows=[
                    ConfirmationSeedScore(
                        UUID(agent_id),
                        _VALIDATOR_C,
                        seed,
                        0.90,
                        f"r{agent_id}-{seed}",
                        None,
                    )
                    for agent_id in (champion_id, tail_id)
                    for seed in _anchor_seeds(champion_id)
                ],
                bench_version=_ERA,
                created_at=datetime.now(UTC),
            )
        await _activate_era(session_maker)
        _install_db(app, session_maker)

        mixed = (await client.get("/api/v1/public/leaderboard")).json()
        mixed_entries = {entry["agent_id"]: entry for entry in mixed["entries"]}
        assert mixed["continual_aggregate_active"] is False
        assert mixed_entries[tail_id]["official_composite"] == pytest.approx(0.80)
        assert mixed_entries[tail_id]["aggregate_method"] == "canonical_median"
        assert mixed_entries[tail_id]["completed_wave_count"] == 3
        mixed_recipients = {
            recipient["agent_id"]: recipient
            for recipient in mixed["emissions"]["recipients"]
        }
        assert mixed_recipients[champion_id]["shared_seed_confirmations"] == 0

        async with session_maker() as s, s.begin():
            heartbeat = await s.get(ValidatorHeartbeat, _VALIDATOR_C)
            assert heartbeat is not None
            heartbeat.protocol_version = 14
            heartbeat.software_version = "0.28.0"

        body = (await client.get("/api/v1/public/leaderboard")).json()
        assert body["continual_aggregate_active"] is True
        assert body["continual_aggregate_required_protocol"] == 14
        recipients = {r["agent_id"]: r for r in body["emissions"]["recipients"]}
        entries = {entry["agent_id"]: entry for entry in body["entries"]}
        assert recipients[champion_id]["shared_seed_confirmations"] == 3
        assert entries[champion_id]["composite"] == pytest.approx(0.90)
        assert entries[champion_id]["official_composite"] == pytest.approx(0.90)
        assert entries[champion_id]["aggregate_method"] == "continual_mean"
        assert entries[champion_id]["aggregate_sample_count"] == 6
        assert entries[champion_id]["completed_wave_count"] == 3
        assert "initial_quorum_composites" not in entries[champion_id]
        assert "completed_wave_composites" not in entries[champion_id]
        assert entries[tail_id]["composite"] == pytest.approx(0.80)
        assert entries[tail_id]["official_composite"] == pytest.approx(0.85)

        # Raw quorum and per-seed evidence are detail data. They load only when
        # the user opens an agent instead of riding every leaderboard row.
        pipeline = (
            await client.get(f"/api/v1/public/agent/{champion_id}/pipeline")
        ).json()
        assert len(pipeline["provisional_scores"]) == 3
        assert [score["composite"] for score in pipeline["confirmation_scores"]] == (
            pytest.approx([0.90, 0.90, 0.90])
        )

    async def test_cross_reign_history_remains_per_agent_evidence(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        """Rows from a previous reign remain evidence only for their owner.

        Production, 2026-07-27: the board showed every emission recipient at
        ``shared_seed_confirmations: 0`` and "wave pending" while the lane was
        demonstrably running -- one member carried 39 accepted seeds against a
        16-seed-per-reign cap, i.e. three champions' worth of trail.

        The anchor is a pure function of the champion's agent id, so successive
        reigns produce disjoint seed sets. The fold intersected the RAW trail,
        so that deep member was admitted by the ``participants`` predicate on
        rows the current champion never anchored, and then intersected to
        nothing. Board-wide zero, ``official_composite`` reverted to the quorum
        median, and the fold's accumulated evidence silently stopped counting --
        while the lane kept spending validator slots refilling a wave that could
        never complete.

        The reproduction below is that shape exactly: two members holding the
        live anchor's seeds, and a third holding ONLY a foreign anchor's. The
        third is the one that did the damage -- deep enough to look like a
        participant, holding nothing the intersection could keep.
        """
        from ditto.db.models import ContinualRetestSettingsRevision
        from ditto.db.queries.confirmation_scores import (
            ConfirmationSeedScore,
            append_confirmation_scores,
        )

        champion_id = await _seed_k3(
            session_maker,
            miner=_MINER_A,
            composites=[0.90, 0.90, 0.90],
            details={"bench_version": _ERA},
            created_at=datetime(2026, 6, 1, tzinfo=UTC),
        )
        tail_id = await _seed_k3(
            session_maker,
            miner=_MINER_B,
            composites=[0.80, 0.80, 0.80],
            details={"bench_version": _ERA},
            created_at=datetime(2026, 6, 2, tzinfo=UTC),
        )
        # The lihai analogue: deep trail, none of it on the current anchor.
        stale_only_id = await _seed_k3(
            session_maker,
            miner="5Cq" + "z" * 45,
            composites=[0.70, 0.70, 0.70],
            details={"bench_version": _ERA},
            created_at=datetime(2026, 6, 3, tzinfo=UTC),
        )
        # A reign this board never had: seeds anchored on some other agent, the
        # way a dethroned champion's trail survives in the append-only table.
        # Seven stale seeds plus the three live ones fill exactly the 10-seed
        # board-wide active window, so the work cap trims nothing here.
        stale_seeds = _anchor_seeds(str(uuid4()), count=7)
        live_seeds = _anchor_seeds(champion_id)
        assert not set(stale_seeds) & set(live_seeds)

        async with session_maker() as s, s.begin():
            now = datetime.now(UTC)
            s.add(
                ValidatorHeartbeat(
                    validator_hotkey=_VALIDATOR_C,
                    software_version="0.28.0",
                    protocol_version=14,
                    code_digest="ab" * 32,
                    state="idle",
                    reported_at=now,
                    seen_at=now,
                    signature="cd" * 64,
                    capabilities=_scorer_capabilities(now, versions=[_ERA]),
                )
            )
            s.add(
                ContinualRetestSettingsRevision(
                    parent_revision=0,
                    scope="*",
                    settings={
                        "aggregate_mode": "fleet_ready",
                        "idle_retests_enabled": False,
                        "wave_membership": "participants",
                    },
                    checksum="f" * 64,
                    reason="anchor-scoped fold",
                    actor="operator@example.com",
                )
            )
            await append_confirmation_scores(
                s,
                rows=[
                    ConfirmationSeedScore(
                        UUID(agent_id),
                        "5V1",
                        seed,
                        0.60,
                        f"r{agent_id}-{seed}",
                        None,
                    )
                    for agent_id in (champion_id, tail_id)
                    for seed in live_seeds
                ]
                + [
                    ConfirmationSeedScore(
                        UUID(stale_only_id),
                        "5V1",
                        seed,
                        0.10,
                        f"stale-{stale_only_id}-{seed}",
                        None,
                    )
                    for seed in stale_seeds
                ],
                bench_version=_ERA,
                created_at=datetime.now(UTC),
            )
        await _activate_era(session_maker)
        _install_db(app, session_maker)
        app.state.session_maker = session_maker
        app.state.continual_retest_settings.invalidate()

        body = (await client.get("/api/v1/public/leaderboard")).json()
        entries = {entry["agent_id"]: entry for entry in body["entries"]}

        # The live wave counts. Before the anchor filter the stale-only member
        # emptied the intersection and this was 0 board-wide.
        assert entries[champion_id]["completed_wave_count"] == 3
        assert entries[tail_id]["completed_wave_count"] == 3
        assert entries[champion_id]["aggregate_method"] == "continual_mean"
        assert entries[tail_id]["aggregate_method"] == "continual_mean"
        # The board reports only the fold scalars; sample evidence is deferred.
        assert entries[champion_id]["aggregate_sample_count"] == 6
        assert entries[tail_id]["aggregate_sample_count"] == 6
        assert "completed_wave_composites" not in entries[champion_id]
        assert "completed_wave_composites" not in entries[tail_id]
        # The stale-only member permanently retains its own accepted samples.
        # They affect its mean but cannot become paired evidence against either
        # live member because the seed identities do not intersect.
        assert entries[stale_only_id]["completed_wave_count"] == 7
        assert entries[stale_only_id]["retained_sample_count"] == 7
        assert entries[stale_only_id]["aggregate_method"] == "continual_mean"
        assert entries[stale_only_id]["official_composite"] == pytest.approx(
            (0.70 * 3 + 0.10 * 7) / 10
        )
        # ...but the append-only audit trail is still reported in full.
        assert entries[stale_only_id]["confirmation_seed_depth"] == 7

    async def test_hides_crown_when_no_scored_hotkey_is_registered(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        await _seed_k3(
            session_maker,
            miner=_MINER_A,
            composites=[0.7, 0.8, 0.9],
            details={"bench_version": _ERA},
        )
        await _activate_era(session_maker)
        _install_db(app, session_maker)
        app.state.chain = SimpleNamespace(get_recent_neurons=AsyncMock(return_value=[]))

        body = (await client.get("/api/v1/public/leaderboard")).json()

        assert body["entries"][0]["registered"] is False
        assert body["entries"][0]["emission_eligible"] is False
        assert body["emissions"] is None

    async def test_chain_timeout_keeps_leaderboard_available_with_unknown_registration(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        await _seed_k3(
            session_maker,
            miner=_MINER_A,
            composites=[0.7, 0.8, 0.9],
            details={"bench_version": _ERA},
        )
        await _activate_era(session_maker)
        _install_db(app, session_maker)

        async def _never_returns(_netuid: int) -> list[object]:
            await asyncio.Event().wait()
            return []

        app.state.chain = SimpleNamespace(get_recent_neurons=_never_returns)
        monkeypatch.setattr(
            public_endpoint, "_REGISTRATION_LOOKUP_TIMEOUT_SECONDS", 0.001
        )

        response = await client.get("/api/v1/public/leaderboard")

        assert response.status_code == 200
        entry = response.json()["entries"][0]
        assert entry["registered"] is None
        assert entry["emission_eligible"] is None

    async def test_failed_registration_refresh_keeps_the_last_known_good_mapping(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        await _seed_k3(
            session_maker,
            miner=_MINER_A,
            composites=[0.7, 0.8, 0.9],
            details={"bench_version": _ERA},
        )
        await _activate_era(session_maker)
        _install_db(app, session_maker)
        get_recent_neurons = AsyncMock(
            return_value=[SimpleNamespace(hotkey=_MINER_A, uid=42)]
        )
        app.state.chain = SimpleNamespace(get_recent_neurons=get_recent_neurons)
        # The snapshot bakes its expiry in at write time, so the TTL has to be
        # zeroed before the first read for the second one to attempt a refresh.
        monkeypatch.setattr(public_endpoint, "_REGISTRATION_CACHE_TTL_SECONDS", 0.0)

        first = (await client.get("/api/v1/public/leaderboard")).json()
        assert first["entries"][0]["registered"] is True
        assert first["registration_stale"] is False

        get_recent_neurons.side_effect = ChainError("pylon unavailable")

        body = (await client.get("/api/v1/public/leaderboard")).json()

        # The row keeps its real registration rather than flipping every row on
        # the board to "unknown" for one poll and back on the next.
        entry = body["entries"][0]
        assert entry["registered"] is True
        assert entry["miner_uid"] == 42
        assert body["registration_stale"] is True

    async def test_registration_becomes_unknown_once_the_last_read_is_too_old(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        await _seed_k3(
            session_maker,
            miner=_MINER_A,
            composites=[0.7, 0.8, 0.9],
            details={"bench_version": _ERA},
        )
        await _activate_era(session_maker)
        _install_db(app, session_maker)
        get_recent_neurons = AsyncMock(
            return_value=[SimpleNamespace(hotkey=_MINER_A, uid=42)]
        )
        app.state.chain = SimpleNamespace(get_recent_neurons=get_recent_neurons)
        monkeypatch.setattr(public_endpoint, "_REGISTRATION_CACHE_TTL_SECONDS", 0.0)
        assert (await client.get("/api/v1/public/leaderboard")).status_code == 200

        monkeypatch.setattr(public_endpoint, "_REGISTRATION_MAX_STALE_SECONDS", -1.0)
        get_recent_neurons.side_effect = ChainError("pylon unavailable")

        body = (await client.get("/api/v1/public/leaderboard")).json()

        assert body["entries"][0]["registered"] is None
        assert body["registration_stale"] is False

    async def test_board_separates_the_scoring_version_from_the_paying_one(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        """A collecting rollout must not read as an activated one.

        On 2026-09-21 the board reported ``current_bench_version`` 13 while the
        ledger still paid 12, and that was read in Discord as a stalled or
        inconsistent rollout. The two numbers are both correct and they answer
        different questions, so the response has to carry them under names that
        say which is which.
        """
        await _seed_k3(session_maker, miner=_MINER_A, composites=[0.9, 0.9, 0.9])
        async with session_maker() as session, session.begin():
            session.add(
                BenchmarkRollout(
                    rollout_id=uuid4(),
                    from_version=_ERA,
                    desired_version=_NEXT_ERA,
                    status="collecting",
                    cohort_size=5,
                    created_at=datetime.now(UTC),
                )
            )
        _install_db(app, session_maker)

        body = (await client.get("/api/v1/public/leaderboard")).json()
        assert body["scoring_bench_version"] == _NEXT_ERA
        assert body["emission_bench_version"] == _ERA
        assert body["emission_bench_version"] == body["active_bench_version"]
        # The deprecated name keeps its old meaning for existing clients.
        assert body["current_bench_version"] == body["scoring_bench_version"]
        assert body["scoring_bench_version"] != body["emission_bench_version"]

        # The submission page answers the same question about one agent.
        agent_id = body["entries"][0]["agent_id"]
        pipeline = (
            await client.get(f"/api/v1/public/agent/{agent_id}/pipeline")
        ).json()
        assert pipeline["emission_bench_version"] == _ERA
        assert pipeline["emission_bench_version"] == pipeline["active_bench_version"]

    async def test_rollout_status_publishes_promotion_progress(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        """#2079 follow-up: rollout status says what emissions are waiting on.

        #2098 labels the board's ``scoring_bench_version`` apart from its
        ``emission_bench_version``. This is the other half of the question a
        miner asks when those differ -- what still has to happen -- answered
        by ``/bench/rollout`` from the live gate values, then cleared by the
        activation that makes the two versions equal again.
        """
        await _activate_era(session_maker)
        await _seed_k3(session_maker, miner=_MINER_A, composites=[0.8, 0.8, 0.8])
        rollout_id = uuid4()
        async with session_maker() as s, s.begin():
            s.add(
                BenchmarkRollout(
                    rollout_id=rollout_id,
                    from_version=_ERA,
                    desired_version=_NEXT_ERA,
                    status="collecting",
                    cohort_size=5,
                    priority_cohort_target=PRIORITY_COHORT_SIZE,
                    created_at=datetime.now(UTC),
                )
            )
        _install_db(app, session_maker)

        board = (await client.get("/api/v1/public/leaderboard")).json()
        rollout = (await client.get("/api/v1/public/bench/rollout")).json()
        # The rollout status and #2098's board fields describe one state.
        assert board["scoring_bench_version"] == rollout["desired_version"]
        assert board["emission_bench_version"] == rollout["active_version"] == _ERA
        assert rollout["status"] == "collecting"
        assert rollout["promotion_pending"] is True
        assert rollout["priority_cohort_size"] == PRIORITY_COHORT_SIZE
        assert rollout["priority_cohort_ready_count"] == 0
        requirement = rollout["promotion_requirement"]
        assert f"Bench v{_NEXT_ERA} scoring is in progress" in requirement
        assert f"Bench v{_ERA} still controls emissions" in requirement
        assert (
            f"first {PRIORITY_COHORT_SIZE} inherited priority-cohort positions"
            in requirement
        )
        assert f"complete {SCORING_QUORUM}-score v{_NEXT_ERA} quorum" in requirement
        assert f"at least {MIN_DESIRED_AUTHORITY_AGENTS} agents" in requirement

        # The completed activation: emission authority moves and nothing is
        # pending any more, on the rollout status and on the board alike.
        async with session_maker() as s, s.begin():
            row = await s.get(BenchmarkRollout, rollout_id)
            assert row is not None
            row.status = "activated"
            row.activated_at = datetime.now(UTC)

        board = (await client.get("/api/v1/public/leaderboard")).json()
        rollout = (await client.get("/api/v1/public/bench/rollout")).json()
        assert rollout["status"] == "activated"
        assert rollout["active_version"] == rollout["desired_version"] == _NEXT_ERA
        assert board["emission_bench_version"] == board["scoring_bench_version"]
        assert board["emission_bench_version"] == _NEXT_ERA
        assert rollout["promotion_pending"] is False
        assert rollout["promotion_requirement"] is None

    async def test_settled_bench_version_board_caches_longer_than_the_live_one(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        _install_db(app, session_maker)

        live = await client.get("/api/v1/public/leaderboard")
        # "In play" and "settled" are the subject here, not any particular
        # generation. With no rollout on record the ledger's authority is the
        # floor, so ``_ERA`` is the version still in play and ``_PREV_ERA`` --
        # the newest retired one -- is the finished work behind it.
        pinned_live = await client.get(
            f"/api/v1/public/leaderboard?bench_version={_ERA}"
        )
        settled = await client.get(
            f"/api/v1/public/leaderboard?bench_version={_PREV_ERA}"
        )

        live_window = "public, max-age=30, stale-while-revalidate=120"
        assert live.headers["Cache-Control"] == live_window
        # The version still in play is not history, even pinned explicitly.
        assert pinned_live.headers["Cache-Control"] == live_window
        # A version the rollout has moved past is finished work, so a reload of
        # the timeline's per-contract boards costs no requests.
        assert (
            settled.headers["Cache-Control"]
            == "public, max-age=3600, stale-while-revalidate=86400"
        )

    async def test_exposes_advisory_calibration(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        # P5: the advisory Brier calibration telemetry surfaces as an unscored
        # column; a run without it (or with a malformed value) shows null.
        await _seed_scored(
            session_maker,
            miner=_MINER_A,
            composite=0.7,
            tool_mean=0.7,
            memory_mean=0.7,
            details={"calibration_brier": 0.12, "calibration_n": 34},
        )
        await _seed_scored(
            session_maker,
            miner=_MINER_B,
            composite=0.6,
            tool_mean=0.6,
            memory_mean=0.6,
            details={"calibration_brier": 7.5},  # out of range → dropped
        )
        await _activate_era(session_maker)
        _install_db(app, session_maker)

        body = (await client.get("/api/v1/public/leaderboard")).json()
        by_miner = {e["miner_hotkey"]: e for e in body["entries"]}
        assert "calibration_brier" not in by_miner[_MINER_A]
        assert "calibration_brier" not in by_miner[_MINER_B]
        calibrated_id = by_miner[_MINER_A]["agent_id"]
        malformed_id = by_miner[_MINER_B]["agent_id"]
        calibrated = (
            await client.get(f"/api/v1/public/agent/{calibrated_id}/pipeline")
        ).json()["provisional_scores"][0]
        malformed = (
            await client.get(f"/api/v1/public/agent/{malformed_id}/pipeline")
        ).json()["provisional_scores"][0]
        assert calibrated["calibration_brier"] == pytest.approx(0.12)
        assert calibrated["calibration_n"] == 34
        assert malformed["calibration_brier"] is None
        assert malformed["calibration_n"] is None


class TestPublicHealth:
    async def test_held_agent_not_counted_as_scored(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        # A held (ATH review) agent has a score but is not eligible: it counts
        # toward total miners but not scored_miners/scored_agents.
        await _seed_scored(
            session_maker,
            miner=_MINER_A,
            composite=0.99,
            tool_mean=0.99,
            memory_mean=0.99,
            status=AgentStatus.ATH_PENDING_REVIEW,
            generated_at=datetime.now(UTC),
        )
        _install_db(app, session_maker)

        body = (await client.get("/api/v1/public/health")).json()
        assert body["miners"] == 1
        assert body["scored_miners"] == 0
        assert body["scored_agents"] == 0


def _liveness_row(
    now: datetime, *, protocol_version: int, scorer: dict | None
) -> SimpleNamespace:
    """One stored heartbeat row, healthy in every respect except the scorer."""
    capabilities = _scorer_capabilities(now, versions=[2, 3])
    if scorer is None:
        capabilities.pop("scorer_benchmarks")
    else:
        capabilities["scorer_benchmarks"] = scorer
    component = {
        "health": "healthy",
        "required": True,
        "observed_at": int(now.timestamp()),
        "ready": True,
    }
    return SimpleNamespace(
        validator_hotkey=_VALIDATOR_C,
        software_version="0.29.6",
        protocol_version=protocol_version,
        state="idle",
        active_agent_id=None,
        system_metrics={
            "collected_at": int(now.timestamp()),
            "cpu_percent": 10,
            "memory_percent": 20,
            "disk_percent": 30,
            "docker": {
                "status": "healthy",
                "running_containers": 6,
                "unhealthy_containers": 0,
            },
        },
        benchmark_progress=None,
        benchmark_capacity=None,
        confirmation_progress=None,
        capabilities=capabilities,
        stack={
            "mode": "managed",
            "compose_schema": 2,
            "release_descriptor_digest": "sha256:" + "c" * 64,
            "components": {
                name: {
                    "image_digest": "sha256:" + "d" * 64,
                    "provenance": "signed_descriptor",
                }
                for name in (
                    "ditto_subnet",
                    "dittobench_api",
                    "sandbox_docker",
                    "model_relay",
                    "pylon",
                    "ollama",
                )
            },
        },
        stack_health={
            name: dict(component)
            for name in (
                "ditto_subnet",
                "dittobench_api",
                "sandbox_docker",
                "model_relay",
                "pylon",
                "ollama",
            )
        },
        first_seen_at=now - timedelta(days=1),
        reported_at=now,
        seen_at=now,
    )


def test_confirmation_work_is_public_without_consuming_ordinary_slots() -> None:
    now = datetime(2026, 8, 14, 15, 0, tzinfo=UTC)
    bundle_id = uuid4()
    subject_id = uuid4()
    confirmation = cast(
        ActiveConfirmationWork,
        SimpleNamespace(
            ticket=SimpleNamespace(
                ticket_id=uuid4(),
                validator_hotkey=_VALIDATOR_C,
                slot_id="longmem-0",
                attempt=2,
                issued_at=now - timedelta(minutes=7),
                deadline=now + timedelta(minutes=83),
            ),
            bundle=SimpleNamespace(
                bundle_id=bundle_id,
                bench_version=12,
                profile_revision="longmemeval-s-native-memory-tools-v2",
            ),
            mode=ConfirmationBundleMode.SHADOW,
            subjects=(SimpleNamespace(agent_id=subject_id, agent_name="Memory agent"),),
        ),
    )

    row = _liveness_row(now, protocol_version=22, scorer=None)
    row.confirmation_progress = [
        {
            "bundle_id": str(bundle_id),
            "ticket_id": str(confirmation.ticket.ticket_id),
            "agent_id": str(subject_id),
            "slot_id": "longmem-0",
            "stage": "running_confirmation",
            "completed": 117,
            "total": 500,
            "ticket_deadline": confirmation.ticket.deadline.isoformat(),
        }
    ]
    response = public_endpoint._validator_heartbeats_response(
        rows=[row],
        assignments=[],
        active_work=[],
        confirmation_work=[confirmation],
        orphaned_leases=[],
        now=now,
        active_bench_version=LEGACY_BENCH_VERSION,
        slot_settings=SLOT_SETTINGS_DEFAULT,
    )

    [entry] = response.validators
    assert entry.active_benchmarks == []
    assert entry.assigned_benchmarks == []
    assert len(entry.confirmation_benchmarks) == 1
    [published] = entry.confirmation_benchmarks
    assert published.bundle_id == bundle_id
    assert published.slot_id == "longmem-0"
    # The bundle's own epoch, not the model default. This projection silently
    # reported 9 for every carried-forward confirmation run before #932.
    assert published.bench_version == 12
    assert published.mode == "shadow"
    assert published.stage == "running_confirmation"
    assert published.completed == 117
    assert published.total == 500
    assert published.reported_agent_id == subject_id
    assert published.progress_reported_at == now
    assert [
        (subject.agent_id, subject.agent_name) for subject in published.subjects
    ] == [(subject_id, "Memory agent")]

    # A superseded ticket may use the same bundle and slot. Its signed progress
    # must never decorate the replacement ticket merely because those broader
    # identities still match.
    row.confirmation_progress[0]["ticket_id"] = str(uuid4())
    replacement = public_endpoint._validator_heartbeats_response(
        rows=[row],
        assignments=[],
        active_work=[],
        confirmation_work=[confirmation],
        orphaned_leases=[],
        now=now,
        active_bench_version=LEGACY_BENCH_VERSION,
        slot_settings=SLOT_SETTINGS_DEFAULT,
    )
    [replacement_progress] = replacement.validators[0].confirmation_benchmarks
    assert replacement_progress.stage is None
    assert replacement_progress.completed is None
    assert replacement_progress.progress_reported_at is None


class TestScorerLivenessSurfacing:
    """A validator whose scorer is not serving must not read like a warning.

    Both incidents that produced the probe showed the same thing on the fleet
    view: a validator that could not complete a single lease, rendered beside
    every validator that merely had a full disk.
    """

    def _entry(
        self,
        *,
        protocol_version: int,
        scorer: dict | None,
        active_bench_version: int = LEGACY_BENCH_VERSION,
    ):
        """One entry, judged at the legacy era so only liveness can colour it.

        The bench-capability gate exempts the legacy version exactly as ticket
        issuance does, which keeps these cases about the scorer probe: every row
        here advertises v2, so none of them can be failed for the wrong reason.
        """
        now = datetime(2026, 7, 25, 3, 0, tzinfo=UTC)
        response = public_endpoint._validator_heartbeats_response(
            rows=[_liveness_row(now, protocol_version=protocol_version, scorer=scorer)],
            assignments=[],
            active_work=[],
            confirmation_work=[],
            orphaned_leases=[],
            now=now,
            active_bench_version=active_bench_version,
            slot_settings=SLOT_SETTINGS_DEFAULT,
        )
        return response.validators[0]

    def test_a_scorer_that_never_answered_reads_critical(self) -> None:
        """The TAO.com sidecar: 404 on every probe, previously ``warning``."""
        entry = self._entry(
            protocol_version=15,
            scorer={
                "status": "legacy_v2",
                "supported_bench_versions": [2],
                "probe": {
                    "outcome": "http_error",
                    "observed_at": 1_784_000_000,
                    "http_status": 404,
                    "consecutive_failures": 97,
                },
            },
        )

        assert entry.scorer_liveness == "not_serving"
        assert entry.health == "critical"
        assert entry.health_reasons == ["scorer not serving: http 404 (97 in a row)"]

    def test_a_partly_rejected_capability_reply_is_not_healthy(self) -> None:
        """The v7 parse bug: ``fresh_verified`` and green while v7 was gone."""
        now = datetime(2026, 7, 25, 3, 0, tzinfo=UTC)
        entry = self._entry(
            protocol_version=15,
            scorer={
                "status": "fresh_verified",
                "supported_bench_versions": [2, 3, 4, 5, 6],
                "observed_at": int(now.timestamp()),
                "software_version": "0.29.4",
                "source_revision": "a" * 40,
                "probe": {
                    "outcome": "served_degraded",
                    "observed_at": int(now.timestamp()),
                    "http_status": 200,
                    "reason": "calibration_unreadable",
                    "last_served_at": int(now.timestamp()),
                    "consecutive_failures": 1,
                },
            },
        )

        # Every other signal is still green: identity verified, stack healthy.
        assert entry.stack_health is not None
        assert entry.stack_health.dittobench_api.health == "healthy"
        assert entry.scorer_liveness == "degraded"
        assert entry.health == "warning"
        assert entry.health_reasons == ["scorer degraded: calibration_unreadable"]

    @pytest.mark.parametrize(
        ("probe", "expected", "reason"),
        [
            pytest.param(
                {"outcome": "connect_error", "consecutive_failures": 3},
                "not_serving",
                "scorer not serving: connect_error (3 in a row)",
                id="refused",
            ),
            pytest.param(
                {"outcome": "timeout", "consecutive_failures": 1},
                "not_serving",
                "scorer not serving: timeout",
                id="timeout",
            ),
            pytest.param(
                {
                    "outcome": "http_error",
                    "http_status": 401,
                    "consecutive_failures": 1,
                },
                "not_serving",
                "scorer not serving: http 401",
                id="unauthorized",
            ),
            pytest.param(
                {
                    "outcome": "unreadable",
                    "http_status": 200,
                    "reason": "invalid_json",
                    "consecutive_failures": 1,
                },
                "not_serving",
                "scorer not serving: invalid_json",
                id="parse-error",
            ),
            pytest.param(
                {"outcome": "not_probed"},
                "unreported",
                "scorer was not probed",
                id="mock-mode",
            ),
        ],
    )
    def test_every_failure_mode_names_itself(
        self, probe: dict, expected: str, reason: str
    ) -> None:
        entry = self._entry(
            protocol_version=15,
            scorer={
                "status": "legacy_v2",
                "supported_bench_versions": [2],
                "probe": {"observed_at": 1_784_000_000, **probe},
            },
        )

        assert entry.scorer_liveness == expected
        assert entry.health_reasons == [reason]


def _v7_capable_row(
    now: datetime, *, hotkey: str, seen_at: datetime
) -> SimpleNamespace:
    """A heartbeat that clears every clause of the v7 capability gate."""
    revision = "a" * 40
    capabilities = {
        "screened_images": True,
        "require_screened_image": True,
        "source_build_fallback": False,
        "full_stack_managed": True,
        "stack_updater": True,
        "sandbox_egress_restricted": True,
        "ticket_inference": True,
        "signed_score_quorum": True,
        "executor_isolation": "privileged_dind",
        "scorer_benchmarks": {
            "status": "fresh_verified",
            "supported_bench_versions": [2, 3, 4, 5, 6, 7],
            "observed_at": int(now.timestamp()),
            "software_version": "1.3.0",
            "source_revision": revision,
            "v7_calibration": {
                "manifest_sha256": "c" * 64,
                "supported_routes": [
                    {
                        "provider": "Groq",
                        "profile_revision": "openrouter-route-test-v1",
                        "model": "openai/gpt-oss-20b",
                    }
                ],
            },
            "probe": {
                "outcome": "served",
                "observed_at": int(now.timestamp()),
                "http_status": 200,
                "last_served_at": int(now.timestamp()),
                "consecutive_failures": 0,
            },
        },
    }
    stack = {
        "mode": "source",
        "compose_schema": 1,
        "release_descriptor_digest": None,
        "components": {
            name: {
                "source_revision": revision if name == "dittobench_api" else "b" * 40,
                "version": "1.3.0" if name == "dittobench_api" else "1.2.0",
                "provenance": "committed_pin",
            }
            for name in (
                "ditto_subnet",
                "dittobench_api",
                "sandbox_docker",
                "model_relay",
                "pylon",
                "ollama",
            )
        },
    }
    return SimpleNamespace(
        validator_hotkey=hotkey,
        software_version="0.34.1",
        protocol_version=15,
        state="idle",
        active_agent_id=None,
        system_metrics={
            "collected_at": int(now.timestamp()),
            "cpu_percent": 10,
            "memory_percent": 20,
            "disk_percent": 30,
            "docker": {
                "status": "healthy",
                "running_containers": 2,
                "unhealthy_containers": 0,
            },
        },
        benchmark_progress=None,
        benchmark_capacity=None,
        capabilities=capabilities,
        stack=stack,
        stack_health=None,
        first_seen_at=now - timedelta(days=30),
        reported_at=seen_at,
        seen_at=seen_at,
    )


def _v8_only_capable_row(
    now: datetime, *, hotkey: str, seen_at: datetime
) -> SimpleNamespace:
    """The v0.44 heartbeat: v8 is verified without retired v7 metadata."""

    row = _v7_capable_row(now, hotkey=hotkey, seen_at=seen_at)
    row.protocol_version = 18
    scorer = row.capabilities["scorer_benchmarks"]
    scorer["supported_bench_versions"] = [8]
    scorer.pop("v7_calibration")
    return row


def _legacy_row(now: datetime, *, hotkey: str) -> SimpleNamespace:
    """The validator this gate exists for: ancient software, no capabilities.

    Protocol 6 predates the signed capability payload entirely, so it cannot
    advertise a benchmark and the platform leases it nothing. Its host metrics
    are deliberately spotless — that is exactly how it read as healthy.
    """
    return SimpleNamespace(
        validator_hotkey=hotkey,
        software_version="0.9.6",
        protocol_version=6,
        state="idle",
        active_agent_id=None,
        system_metrics={
            "collected_at": int(now.timestamp()),
            "cpu_percent": 0,
            "memory_percent": 10,
            "disk_percent": 5,
            "docker": {
                "status": "healthy",
                "running_containers": 1,
                "unhealthy_containers": 0,
            },
        },
        benchmark_progress=None,
        benchmark_capacity=None,
        capabilities=None,
        stack=None,
        stack_health=None,
        first_seen_at=now - timedelta(days=3),
        reported_at=now,
        seen_at=now,
    )


class TestActiveBenchCapabilityGate:
    """A validator that cannot serve the benchmark being scored earns nothing.

    Ticket issuance already gates every lease on ``heartbeat_supports_version``,
    so a stack that cannot serve the active benchmark is issued no work at all.
    Published as ``healthy`` and idle beside the fleet doing the work, it read as
    a spare validator rather than a spectator.
    """

    def _snapshot(self, rows: list[SimpleNamespace], *, version: int, now: datetime):
        return public_endpoint._validator_heartbeats_response(
            rows=rows,
            assignments=[],
            active_work=[],
            confirmation_work=[],
            orphaned_leases=[],
            now=now,
            active_bench_version=version,
            slot_settings=SLOT_SETTINGS_DEFAULT,
        )

    def test_a_coherent_self_managed_v9_source_release_is_serviceable(self) -> None:
        """The public verdict mirrors leasing for an exact monorepo source tree."""
        now = datetime(2026, 8, 13, 2, 0, tzinfo=UTC)
        row = _v8_only_capable_row(now, hotkey=_VALIDATOR_C, seen_at=now)
        revision = "c" * 40
        row.software_version = "0.53.23"
        scorer = row.capabilities["scorer_benchmarks"]
        scorer["supported_bench_versions"] = [8, 9]
        scorer["software_version"] = "source-build"
        scorer["source_revision"] = revision
        row.stack["components"]["ditto_subnet"].update(
            source_revision=revision, version="0.53.23"
        )
        row.stack["components"]["dittobench_api"].update(
            source_revision=revision, version="source-build"
        )

        entry = self._snapshot([row], version=9, now=now).validators[0]

        assert entry.bench_serviceability == "serving"
        assert entry.health == "healthy"
        assert entry.health_reasons == []


class TestPublicFleet:
    def test_stack_health_rolls_required_degraded_components_into_warning(
        self,
    ) -> None:
        def _component(
            health: ComponentHealthState, required: bool = True
        ) -> ValidatorComponentHealth:
            observed = None if health == "unknown" else 1_784_000_000
            ready = None if health in ("unknown", "unreachable") else True
            return ValidatorComponentHealth(
                health=health, required=required, observed_at=observed, ready=ready
            )

        def _stack(**overrides: ValidatorComponentHealth) -> ValidatorStackHealth:
            base = {
                name: _component("healthy")
                for name in ValidatorStackHealth.model_fields
            }
            base.update(overrides)
            return ValidatorStackHealth(**base)

        assert public_endpoint._stack_component_issues(None) == []
        assert public_endpoint._stack_component_issues(_stack()) == []
        current = ValidatorStackHealth(
            ditto_subnet=_component("healthy"),
            dittobench_api=_component("healthy"),
            sandbox_docker=_component("healthy"),
            pylon=_component("healthy"),
        )
        assert public_endpoint._stack_component_issues(current) == []
        # A reachable-but-degraded required scorer (its relay path is down) is
        # named with its exact state, not collapsed into a bare flag.
        assert public_endpoint._stack_component_issues(
            _stack(dittobench_api=_component("degraded"))
        ) == ["dittobench_api: degraded"]
        assert public_endpoint._stack_component_issues(
            _stack(model_relay=_component("unreachable"))
        ) == ["model_relay: unreachable"]
        # "unknown" is not-observed and must never raise a false warning.
        assert (
            public_endpoint._stack_component_issues(
                _stack(model_relay=_component("unknown"))
            )
            == []
        )
        # A non-required component in a bad state does not warn the fleet.
        assert (
            public_endpoint._stack_component_issues(
                _stack(pylon=_component("degraded", required=False))
            )
            == []
        )

    def test_health_reasons_name_every_cause_for_the_badge(self) -> None:
        def _component(
            health: ComponentHealthState, required: bool = True
        ) -> ValidatorComponentHealth:
            observed = None if health == "unknown" else 1_784_000_000
            ready = None if health in ("unknown", "unreachable") else True
            return ValidatorComponentHealth(
                health=health, required=required, observed_at=observed, ready=ready
            )

        def _stack(**overrides: ValidatorComponentHealth) -> ValidatorStackHealth:
            base = {
                name: _component("healthy")
                for name in ValidatorStackHealth.model_fields
            }
            base.update(overrides)
            return ValidatorStackHealth(**base)

        # A fully healthy validator carries no reasons.
        assert (
            public_endpoint._health_reasons(
                state="idle",
                metrics=PublicSystemMetrics(
                    cpu_percent=0,
                    memory_percent=10,
                    disk_percent=10,
                    docker_status="healthy",
                    running_containers=1,
                    unhealthy_containers=0,
                ),
                active_benchmark=None,
                stack_health=_stack(),
                scorer_reasons=[],
            )
            == []
        )
        # Every distinct cause is named; the stack cause carries the component.
        reasons = public_endpoint._health_reasons(
            state="idle",
            metrics=PublicSystemMetrics(
                cpu_percent=0,
                memory_percent=95,
                disk_percent=10,
                docker_status="healthy",
                running_containers=1,
                unhealthy_containers=0,
            ),
            active_benchmark=None,
            stack_health=_stack(dittobench_api=_component("degraded")),
            scorer_reasons=["scorer not serving: http 404"],
        )
        assert reasons == [
            "memory 95%",
            "dittobench_api: degraded",
            "scorer not serving: http 404",
        ]
        # No metrics reported explains an otherwise-unknown badge.
        assert public_endpoint._health_reasons(
            state="idle",
            metrics=None,
            active_benchmark=None,
            stack_health=None,
            scorer_reasons=[],
        ) == ["host metrics not reported"]
        # Multi-slot stalls and 48h run_health reasons are surfaced even when
        # slot-0 is healthy.
        healthy_metrics = PublicSystemMetrics(
            cpu_percent=10,
            memory_percent=20,
            disk_percent=30,
            docker_status="healthy",
            running_containers=2,
            unhealthy_containers=0,
        )
        now = datetime.now(UTC)
        slot0 = PublicBenchmarkProgress(
            agent_id=uuid4(),
            agent_name="ok-run",
            bench_version=8,
            slot_id="slot-0",
            started_at=now,
            stalled=False,
        )
        slot2 = PublicBenchmarkProgress(
            agent_id=uuid4(),
            agent_name="wedged-run",
            bench_version=8,
            slot_id="slot-2",
            started_at=now,
            stalled=True,
        )
        assert public_endpoint._health_reasons(
            state="running_benchmark",
            metrics=healthy_metrics,
            active_benchmark=slot0,
            active_benchmarks=[slot0, slot2],
            stack_health=_stack(),
            scorer_reasons=[],
            run_health=ValidatorRunHealth(
                scored_runs=15,
                shared_agent_runs=10,
                median_run_seconds=1200.0,
                median_peer_run_ratio=2.04,
                dropped_leases=8,
                drop_rate=round(8 / 23, 4),
                seed_deadline_expiries=2,
                reasons=[
                    "slow_runs",
                    "peer_scored_expiries",
                    "seed_deadline_expiries",
                ],
            ),
            run_health_window_hours=48,
        ) == [
            "benchmark stalled (slot-2)",
            "slow runs (2.04x peer median over 10 shared in 48h)",
            "34.8% lease drops (8/23 in 48h)",
            "2 /seed deadline stalls in 48h",
        ]

    async def test_validator_name_response_is_allowlisted_to_reporters(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        now = datetime.now(UTC)
        async with session_maker() as session, session.begin():
            session.add(
                ValidatorHeartbeat(
                    validator_hotkey=_MINER_A,
                    software_version="1.2.3",
                    protocol_version=4,
                    code_digest="ab" * 32,
                    state="idle",
                    reported_at=now,
                    seen_at=now,
                    signature="cd" * 64,
                )
            )
        _install_db(app, session_maker)

        class Names:
            calls = 0

            def snapshot(self, hotkeys: list[str]) -> ValidatorNamesSnapshot:
                self.calls += 1
                assert hotkeys == [_MINER_A]
                return ValidatorNamesSnapshot(
                    status="fresh",
                    refreshed_at=now,
                    names={_MINER_A: "Rizzo", _MINER_B: "Not a reporter"},
                    stake_weights={_MINER_A: 123.5, _MINER_B: 456.0},
                )

        names = Names()
        app.state.validator_names = names
        response = await client.get("/api/v1/public/validator-names")

        assert response.status_code == 200
        assert (
            response.headers["Cache-Control"]
            == "public, max-age=30, stale-while-revalidate=120"
        )
        body = response.json()
        assert set(body) == {
            "generated_at",
            "source",
            "status",
            "refreshed_at",
            "validators",
        }
        assert body["source"] == "taostats"
        assert body["status"] == "fresh"
        assert body["validators"] == [
            {
                "validator_hotkey": _MINER_A,
                "display_name": "Rizzo",
                "stake_weight": 123.5,
            }
        ]
        assert names.calls == 1


class TestPublicActivity:
    async def test_agent_summary_reports_the_canonical_median_not_the_mean(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        await _activate_era(session_maker)
        agent_id = await _seed_k3(
            session_maker,
            miner=_MINER_A,
            composites=[0.1, 0.2, 0.9],
        )
        _install_db(app, session_maker)

        response = await client.get(f"/api/v1/public/agent/{agent_id}/summary")

        assert response.status_code == 200
        body = response.json()
        assert body["score_count"] == body["quorum"] == 3
        assert body["score_composite"] == pytest.approx(0.2)

    async def test_operations_lists_desired_rollout_members_as_queue_work(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        engine: AsyncEngine,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        """A settled agent remains visible while the next benchmark collects."""
        await _activate_era(session_maker)
        member_id = await _seed_agent(
            session_maker,
            miner=_MINER_A,
            status=AgentStatus.SCORED,
            name="rollout-member",
            created_at=datetime(2026, 7, 31, 20, 0, tzinfo=UTC),
            screening_policy_version=SCREENING_POLICY_VERSION,
        )
        rollout_id = uuid4()
        async with session_maker() as session, session.begin():
            session.add(
                BenchmarkRollout(
                    rollout_id=rollout_id,
                    from_version=_ERA,
                    desired_version=_NEXT_ERA,
                    status="collecting",
                    cohort_size=5,
                    rescore_cohort_target=5,
                    priority_cohort_target=5,
                    created_at=datetime(2026, 7, 31, 21, 0, tzinfo=UTC),
                )
            )
            session.add(
                BenchmarkRolloutMember(
                    rollout_id=rollout_id,
                    agent_id=UUID(member_id),
                    position=1,
                    frozen_miner_hotkey=_MINER_A,
                    frozen_composite=0.9,
                )
            )
            session.add(_dataset_pin(UUID(member_id), bench_version=_NEXT_ERA))
        _install_db(app, session_maker)

        statements: list[str] = []

        def record_statement(
            _connection: object,
            _cursor: object,
            statement: str,
            _parameters: object,
            _context: object,
            _executemany: bool,
        ) -> None:
            statements.append(statement)

        event.listen(engine.sync_engine, "before_cursor_execute", record_statement)
        try:
            response = await client.get("/api/v1/public/operations")
        finally:
            event.remove(engine.sync_engine, "before_cursor_execute", record_statement)

        assert response.status_code == 200
        # Budget the complete handler, not just its five-query page helper.
        # This fixture exercises an open rollout, validator assignments, retry
        # classification, fleet/orphan snapshots, and build telemetry.
        # Includes one bounded query for the independent live LongMem lane
        # and one for live handle-claim reservations plus attested owner roots
        # so operations badges classify family children correctly.
        # Plus one bounded miner-avatar lookup for the page's hotkeys, and
        # one open-rollout read for the dueling-season gate on waiting rows,
        # and one page-bound lookup that labels finalized previous-era rows
        # era_changed (SN-485) instead of testing all history in the projection.
        assert len(statements) <= 39
        body = response.json()
        assert body["active_bench_version"] == _ERA
        assert body["desired_bench_version"] == _NEXT_ERA
        assert body["rollout_queue"] == [
            {
                "agent_id": member_id,
                "miner_hotkey": _MINER_A,
                "name": "rollout-member",
                "version": None,
                "submitted_at": "2026-07-31T20:00:00Z",
                "bench_version": _NEXT_ERA,
                "position": 1,
                "status": "waiting_validator",
                "score_count": 0,
                "quorum": 3,
                "retry_state": "queued",
                "retry_after": None,
                "retry_disposition": None,
                "terminal_failure_code": None,
                "hold_failure_code": None,
                "active_benchmarks": [],
            }
        ]

    async def test_lists_all_stages_newest_first_without_sensitive_fields(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        older_id = await _seed_agent(
            session_maker,
            miner=_MINER_A,
            status=AgentStatus.UPLOADED,
            name="memory-v1",
            created_at=datetime(2026, 7, 13, 10, 0, 0, tzinfo=UTC),
        )
        await _seed_agent(
            session_maker,
            miner=_MINER_B,
            status=AgentStatus.ATH_PENDING_REVIEW,
            name="memory-v2",
            created_at=datetime(2026, 7, 13, 11, 0, 0, tzinfo=UTC),
            duplicate_of=UUID(older_id),
            review_reason=(
                f"content near-duplicate of agent {older_id}: "
                "composite delta 0.0010, jaccard 0.950"
            ),
        )
        await _seed_agent(
            session_maker,
            miner=_MINER_A,
            status=AgentStatus.BANNED,
            name="memory-v3",
            created_at=datetime(2026, 7, 13, 12, 0, 0, tzinfo=UTC),
            screening_reason="Docker image build failed",
        )
        _install_db(app, session_maker)

        resp = await client.get("/api/v1/public/activity")
        assert resp.status_code == 200
        assert (
            resp.headers["Cache-Control"]
            == "public, max-age=10, stale-while-revalidate=30"
        )
        body = resp.json()
        assert body["count"] == 3
        assert body["total"] == 3
        assert body["page"] == 1
        assert body["page_size"] == 50
        assert body["total_pages"] == 1
        assert [entry["name"] for entry in body["entries"]] == [
            "memory-v3",
            "memory-v2",
            "memory-v1",
        ]
        assert [entry["status"] for entry in body["entries"]] == [
            "rejected",
            "under_review",
            "waiting_screening",
        ]
        assert body["entries"][2]["agent_id"] == older_id
        assert body["entries"][0]["screening_reason"] == "Docker image build failed"
        assert body["entries"][1]["duplicate_of"] == older_id
        assert body["entries"][1]["duplicate_name"] == "memory-v1"
        assert body["entries"][1]["duplicate_version"] is None
        matched = body["entries"][1]
        ancestor = body["entries"][2]
        assert matched["duplicate_hotkey"] == ancestor["miner_hotkey"]
        assert matched["duplicate_hotkey"] != matched["miner_hotkey"]
        assert "jaccard 0.950" in body["entries"][1]["review_reason"]
        assert set(body["entries"][0]) == {
            "agent_id",
            "miner_hotkey",
            "miner_uid",
            "name",
            "name_handle",
            "avatar_url",
            "version",
            "status",
            "artifact_release",
            "submitted_at",
            "last_scored_at",
            "screening_reason",
            "duplicate_of",
            "duplicate_name",
            "duplicate_version",
            "duplicate_hotkey",
            "review_reason",
            "review_event",
            "review_event_at",
            "review_original_reason",
            "review_opened_at",
            "deferred_review_triggers",
            "review_conclusion",
            "preserved_composite",
            "score_count",
            "provisional_composite",
            "validator_queue_rank",
            "validator_queue_gate",
            "validator_queue_gate_detail",
            "previous_generation",
            "queue_withdrawn",
            "era_change",
            "quorum",
            "retry_state",
            "retry_after",
            "retry_disposition",
            "terminal_failure_code",
            "hold_failure_code",
            "scoring_wait",
            "screening_policy_version",
            "required_screening_policy_version",
            "screening_attempt_id",
            "screening_build_only",
            "screening_started_at",
            "screening_deadline",
            "active_benchmarks",
        }
        serialized = resp.text
        for private_field in (
            "sha256",
            "download_url",
            "payment",
            "SECRET_FROM_BUILD",
        ):
            assert private_field not in serialized

    async def test_deferred_review_projects_only_trigger_and_conclusion_enums(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        """#562: say why a row is held and whether a finding exists, nothing more."""
        opened_at = datetime(2026, 9, 20, 12, 0, tzinfo=UTC)
        private_note = "PRIVATE-REVIEW-NOTE src/secret_router.rs:42"
        private_digest = "fd" * 32

        def deferred_evidence(
            triggers: list[str], deep_result: dict[str, object] | None
        ) -> dict[str, object]:
            evidence: dict[str, object] = {
                "sha256": "ab" * 32,
                "previous_status": "scored",
                "deferred_review": {
                    "rank": 3,
                    "cohort_size": 41,
                    "thresholds": {"composite": {"median": 0.4312, "mad": 0.0917}},
                    "triggers": triggers,
                    "screening_reason_code": "deferred-mechanical-admission",
                    "review_notes": [{"summary": private_note}],
                },
            }
            if deep_result is not None:
                evidence["deep_review_result"] = deep_result
            return evidence

        # Audit shapes as the screener records them (see
        # test_deferred_source_review.py for the producer mapping).
        l1_budget_audit = ScreenReviewAudit(
            stage="l1",
            reason_code="source-review-read-budget-exhausted",
            prompt_revision="l1-v13",
            max_steps=240,
            steps_used=37,
            max_read_bytes=320_000,
            read_bytes_used=338_278,
        ).model_dump(mode="json")
        l2_inconclusive_audit = ScreenReviewAudit(
            stage="l2",
            reason_code="l2-model-inconclusive",
            prompt_revision="l2-v13",
            max_steps=64,
            steps_used=12,
            model_disposition="inconclusive",
            model_steps_observed=12,
            budget_stop_reason="none",
        ).model_dump(mode="json")
        preflight_audit = ScreenReviewAudit(
            stage="l2",
            reason_code="l2-runtime-evidence-unavailable",
            prompt_revision="l2-v13",
            max_steps=64,
            steps_used=0,
            model_steps_observed=0,
            final_stage="preflight",
            cause_detail="lease_unavailable",
        ).model_dump(mode="json")
        concern_site = "src/PRIVATE_CONCERN_SITE.rs"
        concern_notes: list[dict[str, object]] = [
            {
                "kind": "concern",
                "category": "none",
                "path": concern_site,
                "line": line,
                "summary": private_note,
                "stage": "l1",
            }
            for line in (3, 17, 41)
        ]
        # Thin coverage: an uncited concern is not substantiated, so even the
        # fail-safe floor of 1 that an unbound attempt gets is not reached.
        thin_notes: list[dict[str, object]] = [
            {
                "kind": "concern",
                "category": "none",
                "summary": private_note,
                "stage": "l1",
            },
            {"kind": "cleared", "category": "none", "summary": "ok", "stage": "l1"},
        ]

        def ledger_digest(notes: list[dict[str, object]]) -> str:
            """The digest a genuine writer records with ``notes``."""
            return source_review_notes_digest(
                [SourceReviewNote.model_validate(note) for note in notes]
            )

        budget_result: dict[str, object] = {
            "attempt_id": str(uuid4()),
            "outcome": "inconclusive",
            "reason_code": "source-review-inconclusive",
            "finding_digest": None,
            "review_audit": l1_budget_audit,
            "review_notes": thin_notes,
            "review_notes_digest": ledger_digest(thin_notes),
        }
        # A thin ledger presented with the digest of the concern-bearing ledger
        # it replaced: unverifiable, so it must not lower the conclusion.
        tampered_result: dict[str, object] = {
            **budget_result,
            "attempt_id": str(uuid4()),
            "review_notes_digest": ledger_digest(concern_notes),
        }
        pinned_attempt = uuid4()
        concern_result: dict[str, object] = {
            "attempt_id": str(uuid4()),
            "outcome": "inconclusive",
            "reason_code": "source-review-inconclusive",
            "finding_digest": None,
            "review_audit": l1_budget_audit,
            "review_notes": concern_notes,
            "review_notes_digest": ledger_digest(concern_notes),
        }
        unbound_attempt = uuid4()
        concern_unbound_result: dict[str, object] = {
            **concern_result,
            "attempt_id": str(unbound_attempt),
            # One substantiated concern: below every configured threshold.
            "review_notes": concern_notes[:1],
            "review_notes_digest": ledger_digest(concern_notes[:1]),
        }
        concern_pinned_result: dict[str, object] = {
            **concern_result,
            "attempt_id": str(pinned_attempt),
        }
        preflight_result: dict[str, object] = {
            "attempt_id": str(uuid4()),
            "outcome": "pass_inconclusive",
            "reason_code": "source-review-inconclusive",
            "finding_digest": None,
            "review_audit": preflight_audit,
        }
        auditless_result: dict[str, object] = {
            "attempt_id": str(uuid4()),
            "outcome": "pass_inconclusive",
            "reason_code": "source-review-inconclusive",
            "finding_digest": None,
            "review_audit": None,
        }
        model_inconclusive_result: dict[str, object] = {
            "attempt_id": str(uuid4()),
            "outcome": "inconclusive",
            "reason_code": "l2-model-inconclusive",
            "finding_digest": None,
            "review_audit": l2_inconclusive_audit,
        }
        adverse_result: dict[str, object] = {
            "attempt_id": str(uuid4()),
            "outcome": "quarantine",
            "reason_code": "source-safety-malicious-risk",
            "finding_digest": private_digest,
            "review_audit": None,
        }
        interrupted_result: dict[str, object] = {
            "attempt_id": str(uuid4()),
            "outcome": "retryable_infra",
            "reason_code": "docker-build-infrastructure",
            "finding_digest": None,
            "review_notes": [{"summary": private_note}],
        }
        quarantine_digest = "ee" * 32
        cases: dict[str, tuple[AgentStatus, str | None, dict[str, object] | None]] = {
            "budget-top5": (
                AgentStatus.ATH_PENDING_REVIEW,
                None,
                deferred_evidence(["top_five"], budget_result),
            ),
            "pending-both": (
                AgentStatus.ATH_PENDING_REVIEW,
                None,
                deferred_evidence(["top_five", "tool_anomaly"], None),
            ),
            "adverse-anomaly": (
                AgentStatus.ATH_PENDING_REVIEW,
                None,
                deferred_evidence(["composite_anomaly"], adverse_result),
            ),
            "preflight-deep": (
                AgentStatus.ATH_PENDING_REVIEW,
                None,
                deferred_evidence(["top_five"], preflight_result),
            ),
            "auditless-deep": (
                AgentStatus.ATH_PENDING_REVIEW,
                None,
                deferred_evidence(["top_five"], auditless_result),
            ),
            "inconclusive-deep": (
                AgentStatus.ATH_PENDING_REVIEW,
                None,
                deferred_evidence(["top_five"], model_inconclusive_result),
            ),
            "concern-deep": (
                AgentStatus.ATH_PENDING_REVIEW,
                None,
                deferred_evidence(["top_five"], concern_result),
            ),
            "concern-pinned-deep": (
                AgentStatus.ATH_PENDING_REVIEW,
                None,
                deferred_evidence(["top_five"], concern_pinned_result),
            ),
            "concern-unbound-deep": (
                AgentStatus.ATH_PENDING_REVIEW,
                None,
                deferred_evidence(["top_five"], concern_unbound_result),
            ),
            "tampered-deep": (
                AgentStatus.ATH_PENDING_REVIEW,
                None,
                deferred_evidence(["top_five"], tampered_result),
            ),
            "quarantine-stale-digest": (
                AgentStatus.QUARANTINED,
                "source-review-inconclusive",
                None,
            ),
            "quarantine-budget-no-notes": (
                AgentStatus.QUARANTINED,
                "source-review-inconclusive",
                None,
            ),
            "quarantine-concern": (
                AgentStatus.QUARANTINED,
                "source-review-inconclusive",
                None,
            ),
            "quarantine-thin": (
                AgentStatus.QUARANTINED,
                "source-review-inconclusive",
                None,
            ),
            "quarantine-budget": (
                AgentStatus.QUARANTINED,
                "source-review-inconclusive",
                None,
            ),
            "quarantine-preflight": (
                AgentStatus.QUARANTINED,
                "source-review-inconclusive",
                None,
            ),
            "quarantine-auditless": (
                AgentStatus.QUARANTINED,
                "source-review-inconclusive",
                None,
            ),
            "quarantine-inconclusive": (
                AgentStatus.QUARANTINED,
                "l2-model-inconclusive",
                None,
            ),
            "quarantine-tripwire": (
                AgentStatus.QUARANTINED,
                "agentic-source-review-tripwire",
                None,
            ),
            "interrupted-deep": (
                AgentStatus.ATH_PENDING_REVIEW,
                None,
                deferred_evidence(["top_five"], interrupted_result),
            ),
            "quarantine-finding": (
                AgentStatus.QUARANTINED,
                "source-review-inconclusive",
                None,
            ),
            "copy-hold": (AgentStatus.ATH_PENDING_REVIEW, None, None),
        }
        ids: dict[str, UUID] = {}
        for name, (status, code, _evidence) in cases.items():
            ids[name] = UUID(
                await _seed_agent(
                    session_maker, miner=_MINER_A, status=status, name=name
                )
            )
            async with session_maker() as session, session.begin():
                agent = await session.get(Agent, ids[name])
                assert agent is not None
                agent.screening_reason_code = code
        async with session_maker() as session, session.begin():
            for name, (status, _code, evidence) in cases.items():
                if status != AgentStatus.ATH_PENDING_REVIEW:
                    continue
                session.add(
                    AthReview(
                        review_id=uuid4(),
                        agent_id=ids[name],
                        status="pending",
                        opened_at=opened_at,
                        original_duplicate_of=None,
                        original_reason=(
                            "Score qualified this submission for deferred source review"
                            if evidence is not None
                            else "Submission requires ATH similarity review"
                        ),
                        original_policy_version=13,
                        original_evidence=evidence or {"sha256": "ab" * 32},
                        algorithm_provenance={
                            "review_kind": (
                                "deferred_source_review"
                                if evidence is not None
                                else "copy"
                            )
                        },
                    )
                )
        # Active pre-score quarantines: (reason code, finding digest, finding,
        # review audit). A finding is never softened; otherwise only a proving
        # audit may publish a no-finding state.
        quarantine_rows: dict[
            str,
            tuple[
                str,
                str | None,
                dict[str, object] | None,
                dict | None,
                list[dict[str, object]] | None,
            ],
        ] = {
            "quarantine-concern": (
                "source-review-inconclusive",
                None,
                None,
                l1_budget_audit,
                concern_notes,
            ),
            "quarantine-thin": (
                "source-review-inconclusive",
                None,
                None,
                l1_budget_audit,
                thin_notes,
            ),
            "quarantine-finding": (
                "source-review-inconclusive",
                quarantine_digest,
                {"risk": "high", "summary": private_note},
                None,
                None,
            ),
            "quarantine-budget": (
                "source-review-inconclusive",
                None,
                None,
                {
                    **l1_budget_audit,
                    "reason_code": "source-review-step-budget-exhausted",
                },
                [],
            ),
            # A concern-bearing ledger replaced by an empty list, keeping the
            # original digest: unverifiable.
            "quarantine-stale-digest": (
                "source-review-inconclusive",
                None,
                None,
                l1_budget_audit,
                [],
            ),
            # A legacy quarantine with a budget audit but no retained ledger.
            "quarantine-budget-no-notes": (
                "source-review-inconclusive",
                None,
                None,
                l1_budget_audit,
                None,
            ),
            "quarantine-preflight": (
                "source-review-inconclusive",
                None,
                None,
                preflight_audit,
                None,
            ),
            "quarantine-inconclusive": (
                "l2-model-inconclusive",
                None,
                None,
                l2_inconclusive_audit,
                None,
            ),
        }
        async with session_maker() as session, session.begin():
            # A settings revision pinned on one deferred deep attempt raises its
            # hold threshold to 4, so the same three concerns stay a budget hold.
            session.add(
                ScreenerReviewSettingsRevision(
                    revision=1,
                    parent_revision=0,
                    scope="pinned-test",
                    settings=ScreenerReviewSettings(concern_hold_count=4).model_dump(
                        mode="json"
                    ),
                    reason="pinned concern threshold for #562",
                    actor="tests",
                    checksum="9a" * 32,
                )
            )
            # The latest GLOBAL revision raises the count to 4. An unbound
            # attempt did not run under it, so it must not soften that row.
            session.add(
                ScreenerReviewSettingsRevision(
                    revision=2,
                    parent_revision=0,
                    scope="*",
                    settings=ScreenerReviewSettings(concern_hold_count=4).model_dump(
                        mode="json"
                    ),
                    reason="later global raise of the concern threshold",
                    actor="tests",
                    checksum="8b" * 32,
                )
            )
            await session.flush()
            session.add(
                ScreeningAttempt(
                    attempt_id=unbound_attempt,
                    agent_id=ids["concern-unbound-deep"],
                    screener_hotkey=_MINER_B,
                    policy_version=SCREENING_POLICY_VERSION,
                    status="quarantined",
                    started_at=opened_at,
                    deadline=opened_at + timedelta(minutes=30),
                    finished_at=opened_at + timedelta(minutes=5),
                    public_reason="Deferred source review held",
                )
            )
            session.add(
                ScreeningAttempt(
                    attempt_id=pinned_attempt,
                    agent_id=ids["concern-pinned-deep"],
                    screener_hotkey=_MINER_B,
                    policy_version=SCREENING_POLICY_VERSION,
                    status="quarantined",
                    review_settings_revision=1,
                    review_settings_instance_id="test-screener",
                    review_settings_scope="pinned-test",
                    review_settings_checksum="9a" * 32,
                    started_at=opened_at,
                    deadline=opened_at + timedelta(minutes=30),
                    finished_at=opened_at + timedelta(minutes=5),
                    public_reason="Deferred source review held",
                )
            )
            for name, (
                q_code,
                q_digest,
                q_finding,
                q_audit,
                q_notes,
            ) in quarantine_rows.items():
                attempt_id = uuid4()
                session.add(
                    ScreeningAttempt(
                        attempt_id=attempt_id,
                        agent_id=ids[name],
                        screener_hotkey=_MINER_B,
                        policy_version=SCREENING_POLICY_VERSION,
                        status="quarantined",
                        started_at=opened_at,
                        deadline=opened_at + timedelta(minutes=30),
                        finished_at=opened_at + timedelta(minutes=5),
                        public_reason="Bounded source review was inconclusive",
                    )
                )
                await session.flush()
                session.add(
                    ScreeningQuarantine(
                        quarantine_id=uuid4(),
                        agent_id=ids[name],
                        attempt_id=attempt_id,
                        screener_hotkey=_MINER_B,
                        policy_version=SCREENING_POLICY_VERSION,
                        manifest_digest="ab" * 32,
                        finding_digest=q_digest,
                        review_audit=q_audit,
                        review_audit_digest=(
                            "cd" * 32 if q_audit is not None else None
                        ),
                        reason_code=q_code,
                        evidence=[],
                        finding=q_finding,
                        review_notes=q_notes,
                        review_notes_digest=(
                            ledger_digest(concern_notes)
                            if name == "quarantine-stale-digest"
                            else ledger_digest(q_notes)
                            if q_notes is not None
                            else None
                        ),
                        status="active",
                    )
                )
        await _activate_era(session_maker)
        _install_db(app, session_maker)

        response = await client.get(
            "/api/v1/public/activity?status=under_review&limit=200"
        )

        assert response.status_code == 200
        entries = {row["name"]: row for row in response.json()["entries"]}
        projected = {
            name: (row["deferred_review_triggers"], row["review_conclusion"])
            for name, row in entries.items()
        }
        assert projected == {
            "budget-top5": (["top_five"], "budget_exhausted"),
            "concern-deep": (["top_five"], "adverse_signal"),
            "concern-pinned-deep": (["top_five"], "budget_exhausted"),
            "concern-unbound-deep": (["top_five"], "adverse_signal"),
            "tampered-deep": (["top_five"], "adverse_signal"),
            "quarantine-stale-digest": ([], "adverse_signal"),
            "quarantine-budget-no-notes": ([], "adverse_signal"),
            "quarantine-concern": ([], "adverse_signal"),
            "quarantine-thin": ([], "budget_exhausted"),
            "preflight-deep": (["top_five"], "not_completed"),
            "auditless-deep": (["top_five"], "not_completed"),
            "inconclusive-deep": (["top_five"], "no_finding"),
            "pending-both": (["top_five", "anomaly"], "pending"),
            "adverse-anomaly": (["anomaly"], "adverse_signal"),
            "quarantine-budget": ([], "budget_exhausted"),
            "quarantine-preflight": ([], "not_completed"),
            "quarantine-auditless": ([], "not_completed"),
            "quarantine-inconclusive": ([], "no_finding"),
            "quarantine-tripwire": ([], "adverse_signal"),
            "interrupted-deep": (["top_five"], "pending"),
            "quarantine-finding": ([], "adverse_signal"),
            "copy-hold": ([], None),
        }

        # Every state is projected identically on the per-agent summary.
        bodies = [response.text]
        for name, expected in projected.items():
            summary = await client.get(f"/api/v1/public/agent/{ids[name]}/summary")
            assert summary.status_code == 200, name
            assert (
                summary.json()["deferred_review_triggers"],
                summary.json()["review_conclusion"],
            ) == expected, name
            bodies.append(summary.text)
        assert {conclusion for _, conclusion in projected.values()} == {
            "pending",
            "not_completed",
            "no_finding",
            "budget_exhausted",
            "adverse_signal",
            None,
        }

        for body in bodies:
            for private_value in (
                "source-review-inconclusive",
                "read-budget-exhausted",
                "step-budget-exhausted",
                "source-safety-malicious-risk",
                "agentic-source-review-tripwire",
                "deferred-mechanical-admission",
                "docker-build-infrastructure",
                quarantine_digest,
                "l2-model-inconclusive",
                "l2-runtime-evidence-unavailable",
                "lease_unavailable",
                concern_site,
                "pinned-test",
                "final_stage",
                "cause_detail",
                "steps_used",
                "tool_anomaly",
                "composite_anomaly",
                "338278",
                "0.4312",
                "0.0917",
                private_note,
                private_digest,
                "ab" * 32,
            ):
                assert private_value not in body

    async def test_direct_policy_rejection_supersedes_public_similarity_evidence(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        duplicate_id = UUID(
            await _seed_agent(
                session_maker,
                miner=_MINER_B,
                status=AgentStatus.SCORED,
                name="earlier-agent",
            )
        )
        rejected_id = UUID(
            await _seed_k3(
                session_maker,
                miner=_MINER_A,
                composites=[0.81, 0.79, 0.80],
                status=AgentStatus.BANNED,
            )
        )
        review_id = uuid4()
        opened_at = datetime(2026, 8, 2, 12, 0, tzinfo=UTC)
        resolved_at = datetime(2026, 8, 2, 13, 0, tzinfo=UTC)
        original_reason = "Source similarity requires comparison with earlier-agent."
        rejection_reason = (
            "Reject taokika_v9 v1 under policy v12 for I7 "
            "(tool-planning freedom). The served path withholds the runtime "
            "catalog before the deciding model can inspect it."
        )
        async with session_maker() as session, session.begin():
            rejected = await session.get(Agent, rejected_id)
            assert rejected is not None
            rejected.name = "taokika_v9"
            rejected.version = 1
            rejected.duplicate_of = duplicate_id
            rejected.review_reason = original_reason
            session.add(
                AthReview(
                    review_id=review_id,
                    agent_id=rejected_id,
                    status="resolved",
                    opened_at=opened_at,
                    resolved_at=resolved_at,
                    resolved_by="operator@example.com",
                    resolution="reject",
                    resolution_reason=rejection_reason,
                    original_duplicate_of=duplicate_id,
                    original_reason=original_reason,
                    original_policy_version=12,
                    original_evidence={"sha256": rejected.sha256},
                    algorithm_provenance={"review_kind": "copy"},
                )
            )
            session.add(
                AthReviewAction(
                    action_id=uuid4(),
                    review_id=review_id,
                    action="reject",
                    reason=rejection_reason,
                    actor="operator@example.com",
                    evidence={"previous_status": "scored"},
                    created_at=resolved_at,
                )
            )
        await _activate_era(session_maker)
        _install_db(app, session_maker)

        activity = await client.get(
            f"/api/v1/public/activity?q={rejected_id}&limit=200"
        )
        summary = await client.get(f"/api/v1/public/agent/{rejected_id}/summary")

        assert activity.status_code == 200
        assert summary.status_code == 200
        for entry in (activity.json()["entries"][0], summary.json()):
            assert entry["review_event"] == "rejected"
            assert entry["review_reason"] == rejection_reason
            assert entry["review_original_reason"] is None
            assert entry["duplicate_of"] is None
            assert entry["duplicate_name"] is None
            assert entry["duplicate_version"] is None
            assert entry["duplicate_hotkey"] is None

        # The public projection changes; the immutable review origin remains.
        async with session_maker() as session:
            review = await session.get(AthReview, review_id)
            assert review is not None
            assert review.original_reason == original_reason
            assert review.original_duplicate_of == duplicate_id

    async def test_collecting_rollout_ranks_desired_era_ahead_of_source_backfill(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        """During an open forward rollout, desired-era submissions are queued."""
        rollout_started = datetime(2026, 7, 18, 14, 30, tzinfo=UTC)
        old_version = _ERA
        desired_version = _ERA + 1
        # Pre-rollout submission holds only the active-era dataset.
        pre_rollout_id = await _seed_agent(
            session_maker,
            miner=_MINER_A,
            status=AgentStatus.EVALUATING,
            name="pre-rollout-active",
            created_at=rollout_started - timedelta(hours=2),
            screening_policy_version=SCREENING_POLICY_VERSION,
        )
        # Post-rollout submission holds only the desired-era dataset.
        post_rollout_id = await _seed_agent(
            session_maker,
            miner=_MINER_B,
            status=AgentStatus.EVALUATING,
            name="post-rollout-desired",
            created_at=rollout_started + timedelta(hours=1),
            screening_policy_version=SCREENING_POLICY_VERSION,
        )
        async with session_maker() as session, session.begin():
            from sqlalchemy import delete

            await session.execute(
                delete(BenchmarkDataset).where(
                    BenchmarkDataset.agent_id == UUID(post_rollout_id)
                )
            )
            session.add(
                _dataset_pin(UUID(post_rollout_id), bench_version=desired_version)
            )
            session.add(
                BenchmarkRollout(
                    rollout_id=uuid4(),
                    from_version=old_version,
                    desired_version=desired_version,
                    status="collecting",
                    cohort_size=5,
                    created_at=rollout_started,
                )
            )
        _install_db(app, session_maker)

        for path in ("/api/v1/public/activity", "/api/v1/public/operations"):
            payload = (await client.get(path)).json()
            entries = (
                payload["activity"]["entries"]
                if path.endswith("/operations")
                else payload["entries"]
            )
            by_id = {entry["agent_id"]: entry for entry in entries}
            assert by_id[post_rollout_id]["validator_queue_gate"] is None
            assert by_id[post_rollout_id]["validator_queue_rank"] == 1
            assert (
                by_id[pre_rollout_id]["validator_queue_gate"] == "previous_generation"
            )
            assert by_id[pre_rollout_id]["validator_queue_rank"] == 2

    async def test_activity_reports_no_uid_when_the_miner_is_unregistered(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        await _seed_agent(
            session_maker,
            miner=_MINER_B,
            status=AgentStatus.UPLOADED,
            name="unregistered miner agent",
        )
        _install_db(app, session_maker)
        app.state.chain = SimpleNamespace(
            get_recent_neurons=AsyncMock(
                return_value=[SimpleNamespace(hotkey=_MINER_A, uid=42)]
            )
        )

        response = await client.get("/api/v1/public/activity")

        assert response.status_code == 200
        entries = response.json()["entries"]
        assert [entry["miner_uid"] for entry in entries] == [None]

        # An unheld UID narrows to nothing rather than falling back to every row.
        missing = await client.get("/api/v1/public/activity", params={"q": "uid 42"})

        assert missing.status_code == 200
        assert missing.json()["entries"] == []

    async def test_rejected_quarantine_publishes_only_digest_verified_review(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        agent_id = UUID(
            await _seed_agent(
                session_maker,
                miner=_MINER_A,
                status=AgentStatus.REJECTED,
                screening_reason="Submission violated the anti-cheat policy",
                screening_policy_version=SCREENING_POLICY_VERSION,
            )
        )
        now = datetime.now(UTC)
        attempt_id = uuid4()
        finding = SourceReviewFinding(
            artifact_sha256="cd" * 32,
            prompt_revision="public-safe-review-v1",
            risk_level="high",
            confidence=0.99,
            categories=["answer_mutation"],
            evidence=[
                SourceReviewEvidenceItem(
                    path="src/response.rs",
                    line=73,
                    category="answer_mutation",
                )
            ],
            summary=(
                "A reachable policy-controlled branch replaces the authoritative "
                "model answer before the response is returned."
            ),
        )
        async with session_maker() as session, session.begin():
            session.add_all(
                [
                    ScreeningAttempt(
                        attempt_id=attempt_id,
                        agent_id=agent_id,
                        screener_hotkey=_MINER_B,
                        policy_version=SCREENING_POLICY_VERSION,
                        status="quarantined",
                        started_at=now - timedelta(minutes=12),
                        deadline=now + timedelta(minutes=18),
                        finished_at=now - timedelta(minutes=10),
                        public_reason="Submission held for anti-cheat review",
                    ),
                    ScreeningQuarantine(
                        quarantine_id=uuid4(),
                        agent_id=agent_id,
                        attempt_id=attempt_id,
                        screener_hotkey=_MINER_B,
                        policy_version=SCREENING_POLICY_VERSION,
                        manifest_digest="ab" * 32,
                        finding_digest=finding.canonical_digest(),
                        reason_code="suspicious-source",
                        evidence=[
                            {
                                "module_id": "agentic-source-review",
                                "code": "answer-authority-violation",
                                "summary": (
                                    "The served response path replaces a model-"
                                    "authored answer with policy-controlled output."
                                ),
                                "digest": "ef" * 32,
                            }
                        ],
                        finding=finding.model_dump(mode="json"),
                        status="resolved",
                        resolved_at=now,
                        resolved_by="automation:screening-policy-v9",
                        resolution="reject",
                        resolution_reason="Verified prohibited answer replacement",
                    ),
                ]
            )
        _install_db(app, session_maker)

        response = await client.get(f"/api/v1/public/agent/{agent_id}/pipeline")

        assert response.status_code == 200
        attempt = response.json()["screening_attempts"][0]
        assert attempt["review_evidence"] == [
            {
                "module": "agentic-source-review",
                "code": "answer-authority-violation",
                "summary": (
                    "The served response path replaces a model-authored answer with "
                    "policy-controlled output."
                ),
            }
        ]
        assert attempt["review_finding"] == {
            "reviewer_revision": "public-safe-review-v1",
            "risk_level": "high",
            "confidence": 0.99,
            "categories": ["answer_mutation"],
            "locations": [
                {
                    "path": "src/response.rs",
                    "line": 73,
                    "category": "answer_mutation",
                }
            ],
            "summary": finding.summary,
            "invariant_assessment": None,
        }
        assert "artifact_sha256" not in attempt["review_finding"]
        assert "digest" not in attempt["review_evidence"][0]

    async def test_two_scores_below_top_five_bound_are_queued_for_completion(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        await _seed_top_five_floor(session_maker, fifth_place=0.80)
        agent_id = UUID(
            await _seed_agent(
                session_maker,
                miner=_MINER_A,
                status=AgentStatus.EVALUATING,
                screening_policy_version=SCREENING_POLICY_VERSION,
            )
        )
        async with session_maker() as session, session.begin():
            for index, (validator, composite) in enumerate(
                ((_VALIDATOR_C, 0.10), (_MINER_B, 0.20))
            ):
                await upsert_score(
                    session,
                    agent_id=agent_id,
                    validator_hotkey=validator,
                    bench_version=_ERA,
                    run_id=f"below-floor-{index}",
                    seed=42,
                    composite=composite,
                    tool_mean=composite,
                    memory_mean=composite,
                    median_ms=500,
                    n=114,
                    generated_at=datetime.now(UTC),
                    signature="ab" * 64,
                    details={
                        "per_case": [
                            {
                                "kind": "memory",
                                "category": "temporal_reasoning",
                                "score": composite,
                                "correct": False,
                                "latency_ms": 500,
                                "notes": ["no deterministic value match"],
                                "expected": "private answer key",
                                "called": ["private tool trace"],
                                "case_id": f"private-{index}",
                                "raw_response": "private response",
                            }
                        ]
                    },
                )
        await _activate_era(session_maker)
        _install_db(app, session_maker)

        entries = (await client.get("/api/v1/public/activity")).json()["entries"]
        activity = next(
            entry for entry in entries if entry["agent_id"] == str(agent_id)
        )
        assert activity["status"] == "below_score_floor"
        assert activity["score_count"] == 2
        assert activity["validator_queue_rank"] == 1

        pipeline = (
            await client.get(f"/api/v1/public/agent/{agent_id}/pipeline")
        ).json()
        assert pipeline["status"] == "below_score_floor"
        assert pipeline["score_count"] == 2
        assert pipeline["score_floor"] == pytest.approx(0.80)
        assert len(pipeline["provisional_scores"]) == 2
        case_results = [
            score["case_results"][0] for score in pipeline["provisional_scores"]
        ]
        assert {case["score"] for case in case_results} == {0.10, 0.20}
        for case in case_results:
            assert set(case) == {
                "category",
                "kind",
                "score",
                "correct",
                "latency_ms",
                "notes",
            }
            assert case["category"] == "temporal_reasoning"
            assert case["kind"] == "memory"
            assert case["correct"] is False
            assert case["latency_ms"] == 500
            assert case["notes"] == ["no deterministic value match"]
        for leaked in (
            '"expected"',
            '"called"',
            '"case_id"',
            '"raw_response"',
            "private answer key",
            "private tool trace",
            "private response",
        ):
            assert leaked not in json.dumps(pipeline)

        now = datetime.now(UTC)
        async with session_maker() as session, session.begin():
            session.add(
                ValidatorTicket(
                    agent_id=agent_id,
                    validator_hotkey=_MINER_A,
                    bench_version=_ERA,
                    status=TicketStatus.ISSUED,
                    issued_at=now,
                    deadline=now + timedelta(minutes=30),
                )
            )

        entries = (await client.get("/api/v1/public/activity")).json()["entries"]
        activity = next(
            entry for entry in entries if entry["agent_id"] == str(agent_id)
        )
        assert activity["status"] == "waiting_validator"
        pipeline = (
            await client.get(f"/api/v1/public/agent/{agent_id}/pipeline")
        ).json()
        assert pipeline["status"] == "waiting_validator"

    async def test_score_floor_names_the_agent_whose_composite_it_is(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """A miner told "below the floor" must be able to check the floor.

        The number alone is unfalsifiable: the floor is cut by ``composite``
        while the public board's ``rank`` is cut by ``official_composite``, so
        "fifth place" names two different agents on two surfaces. The pipeline
        therefore attributes the number to the row it came from.
        """
        floor_agent_ids = []
        for rank, marker in enumerate("ABCDE"):
            composite = 0.80 + (4 - rank) * 0.01
            floor_agent_ids.append(
                UUID(
                    await _seed_k3(
                        session_maker,
                        miner="5" + marker * 47,
                        composites=[composite, composite, composite],
                    )
                )
            )
        fifth_place_agent_id = floor_agent_ids[-1]

        agent_id = UUID(
            await _seed_agent(
                session_maker,
                miner=_MINER_A,
                status=AgentStatus.EVALUATING,
                screening_policy_version=SCREENING_POLICY_VERSION,
            )
        )
        async with session_maker() as session, session.begin():
            for index, (validator, composite) in enumerate(
                ((_VALIDATOR_C, 0.10), (_MINER_B, 0.20))
            ):
                await upsert_score(
                    session,
                    agent_id=agent_id,
                    validator_hotkey=validator,
                    bench_version=_ERA,
                    run_id=f"attributed-floor-{index}",
                    seed=42,
                    composite=composite,
                    tool_mean=composite,
                    memory_mean=composite,
                    median_ms=500,
                    n=114,
                    generated_at=datetime.now(UTC),
                    signature="ab" * 64,
                )
        _install_db(app, session_maker)

        # Model an open-rollout authority boundary: the current ledger is the
        # desired generation while this public surface still reports the
        # active generation's floor. Snapshot sharing must not cross eras.
        original_ledger_read = public_endpoint.list_eligible_ledger

        async def desired_ledger(*args: object, **kwargs: object) -> list[LedgerRow]:
            rows = await original_ledger_read(*args, **kwargs)  # type: ignore[arg-type]
            return [replace(row, bench_version=_ERA + 1) for row in rows]

        original_floor_read = public_endpoint.get_score_continuation_floor_row
        fallback_floor_read = AsyncMock(side_effect=original_floor_read)
        monkeypatch.setattr(public_endpoint, "list_eligible_ledger", desired_ledger)
        monkeypatch.setattr(
            public_endpoint,
            "get_score_continuation_floor_row",
            fallback_floor_read,
        )

        pipeline = (
            await client.get(f"/api/v1/public/agent/{agent_id}/pipeline")
        ).json()
        assert pipeline["status"] == "below_score_floor"
        assert pipeline["score_floor"] == pytest.approx(0.80)
        assert pipeline["score_floor_agent_id"] == str(fifth_place_agent_id)
        assert pipeline["score_floor_agent_name"] == "agent"
        assert pipeline["score_floor_agent_version"] is None

        # The attribution is checkable: that agent's own record reports the
        # same number the floor quotes.
        floor_holder = (
            await client.get(f"/api/v1/public/agent/{fifth_place_agent_id}/pipeline")
        ).json()
        assert floor_holder["final_composite"] == pytest.approx(pipeline["score_floor"])
        assert fallback_floor_read.await_count == 2

    async def test_public_progress_never_combines_benchmark_eras(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        """love-v8's two eras are one score in each era, not two.

        The older era here is a *retired* one, which is the only shape this
        state has left in production: the floor stops anything below
        ``MIN_SCOREABLE_BENCH_VERSION`` being written or re-leased, but the
        grandfathered rows -- and the lease that was live when the floor
        landed -- still have to be projected in their own era rather than
        folded into the live one.
        """
        await _seed_top_five_floor(session_maker, fifth_place=0.80)
        now = datetime.now(UTC)
        agent_id = UUID(
            await _seed_agent(
                session_maker,
                miner=_MINER_A,
                status=AgentStatus.EVALUATING,
                name="love-v8",
                screening_policy_version=SCREENING_POLICY_VERSION,
                created_at=now - timedelta(hours=2),
            )
        )
        deadline = now + timedelta(minutes=30)
        async with (
            session_maker() as floor_session,
            retired_era_writes_allowed(floor_session),
            session_maker() as session,
            session.begin(),
        ):
            session.add(
                BenchmarkRollout(
                    rollout_id=uuid4(),
                    from_version=_PREV_ERA,
                    desired_version=_ERA,
                    status="activated",
                    cohort_size=5,
                    created_at=now - timedelta(hours=1),
                    activated_at=now,
                )
            )
            session.add(
                ValidatorHeartbeat(
                    validator_hotkey=_MINER_A,
                    software_version="1.2.3",
                    protocol_version=4,
                    code_digest="ab" * 32,
                    state="running_benchmark",
                    active_agent_id=agent_id,
                    benchmark_progress={
                        "stage": "running_benchmark",
                        "completed": 10,
                        "total": 119,
                        "ticket_deadline": deadline.isoformat(),
                    },
                    benchmark_progress_reported=True,
                    reported_at=now,
                    seen_at=now,
                    signature="cd" * 64,
                )
            )
            session.add(
                ValidatorTicket(
                    agent_id=agent_id,
                    validator_hotkey=_MINER_A,
                    bench_version=_PREV_ERA,
                    status=TicketStatus.ISSUED,
                    issued_at=now - timedelta(seconds=1),
                    deadline=deadline,
                )
            )
            session.add(
                ValidatorTicket(
                    agent_id=agent_id,
                    validator_hotkey="5AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA",
                    bench_version=_ERA,
                    status=TicketStatus.EXPIRED,
                    issued_at=now - timedelta(minutes=30),
                    deadline=now - timedelta(minutes=15),
                    retry_after=now - timedelta(minutes=5),
                    attempt_count=2,
                    manual_retry_grants=1,
                )
            )
            for bench_version, validator, composite in (
                (_PREV_ERA, _VALIDATOR_C, 0.391235),
                (_ERA, _MINER_B, 0.391897),
            ):
                await upsert_score(
                    session,
                    agent_id=agent_id,
                    validator_hotkey=validator,
                    bench_version=bench_version,
                    run_id=f"love-v8-v{bench_version}",
                    seed=42,
                    composite=composite,
                    tool_mean=composite,
                    memory_mean=composite,
                    median_ms=500,
                    n=119,
                    generated_at=now,
                    signature="ab" * 64,
                    details={"bench_version": bench_version},
                )
        _install_db(app, session_maker)

        activity_body = (await client.get("/api/v1/public/activity")).json()
        activity = next(
            entry
            for entry in activity_body["entries"]
            if entry["agent_id"] == str(agent_id)
        )
        assert activity["status"] == "era_changed"
        assert activity["score_count"] == 1
        assert activity["provisional_composite"] == pytest.approx(0.391897)
        assert activity["validator_queue_rank"] is None
        assert activity["retry_state"] is None
        assert activity_body["status_counts"]["era_changed"] == 1
        assert [work["bench_version"] for work in activity["active_benchmarks"]] == [
            _PREV_ERA
        ]

        operations = (await client.get("/api/v1/public/operations")).json()
        assert operations["active_bench_version"] == _ERA
        assert not any(
            entry["agent_id"] == str(agent_id)
            for entry in operations["activity"]["entries"]
        )
        assert operations["activity"]["status_counts"]["era_changed"] == 1

        pipeline = (
            await client.get(f"/api/v1/public/agent/{agent_id}/pipeline")
        ).json()
        assert pipeline["active_bench_version"] == _ERA
        assert pipeline["status"] == "era_changed"
        assert pipeline["era_change"]["next_step"] == "resubmit"
        assert pipeline["score_count"] == 1
        assert pipeline["score_floor"] == pytest.approx(0.80)
        scores_by_version = {
            score["bench_version"]: score["composite"]
            for score in pipeline["provisional_scores"]
        }
        assert scores_by_version[_PREV_ERA] == pytest.approx(0.391235)
        assert scores_by_version[_ERA] == pytest.approx(0.391897)
        running_by_version = {
            attempt["bench_version"]: attempt["actively_running"]
            for attempt in pipeline["validation_attempts"]
        }
        assert running_by_version[_PREV_ERA] is True

    async def test_a_terminal_close_out_reads_scoring_failed_everywhere(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        """A withdrawal that names the agent's own failure is not "waiting".

        kgmin1105 (2026-11-08) spent its whole inference allowance on four
        validators and the submission page kept saying "No validator is
        assigned yet. Waiting for 3 validators." Once the platform records the
        close-out, the activity feed, its status counts and the pipeline page
        all report ``scoring_failed`` with the code the miner has to fix.
        """
        now = datetime.now(UTC)
        agent_id = UUID(
            await _seed_agent(
                session_maker,
                miner=_MINER_A,
                status=AgentStatus.EVALUATING,
                name="spent",
                screening_policy_version=SCREENING_POLICY_VERSION,
            )
        )
        plain_id = UUID(
            await _seed_agent(
                session_maker,
                miner=_MINER_B,
                status=AgentStatus.EVALUATING,
                name="withdrawn",
                screening_policy_version=SCREENING_POLICY_VERSION,
            )
        )
        async with session_maker() as session, session.begin():
            for index in range(3):
                session.add(
                    ValidatorTicket(
                        agent_id=agent_id,
                        validator_hotkey=_fake_validator_hotkey(index),
                        status=TicketStatus.EXPIRED,
                        issued_at=now - timedelta(hours=3),
                        deadline=now - timedelta(hours=2, minutes=index),
                        bench_version=_ERA,
                        attempt_count=2,
                        manual_retry_grants=0,
                        failure_reason="scoring_error",
                        failure_detail="inference_allowance_exhausted",
                        failed_at=now - timedelta(hours=2, minutes=index),
                        retry_after=now - timedelta(hours=1),
                    )
                )
            for withdrawn_id, code in (
                (agent_id, "inference_allowance_exhausted"),
                (plain_id, None),
            ):
                session.add(
                    ValidatorQueueWithdrawal(
                        withdrawal_id=uuid4(),
                        agent_id=withdrawn_id,
                        bench_version=_ERA,
                        actor="platform:terminal-artifact-failure",
                        reason="test close-out of this submission",
                        expected_snapshot="test",
                        score_count=0,
                        ticket_snapshot=[],
                        terminal_failure_code=code,
                        created_at=now,
                    )
                )
        _install_db(app, session_maker)

        activity = (await client.get("/api/v1/public/activity")).json()
        by_id = {entry["agent_id"]: entry for entry in activity["entries"]}
        spent = by_id[str(agent_id)]
        assert spent["status"] == "scoring_failed"
        profile = await client.get(f"/api/v1/public/miners/{_MINER_A}")
        assert profile.status_code == 200, profile.text
        submission = next(
            row
            for row in profile.json()["submissions"]
            if row["agent_id"] == str(agent_id)
        )
        assert submission["status"] == "scoring_failed"

        assert spent["retry_disposition"] == "terminal_artifact_failure"
        assert spent["terminal_failure_code"] == "inference_allowance_exhausted"
        assert spent["queue_withdrawn"] is False
        # A withdrawal without a code stays not_queued, flagged as an operator
        # withdrawal rather than a historical submission (SN-470).
        assert by_id[str(plain_id)]["status"] == "not_queued"
        assert by_id[str(plain_id)]["queue_withdrawn"] is True
        summary = (await client.get(f"/api/v1/public/agent/{plain_id}/summary")).json()
        assert summary["status"] == "not_queued"
        assert summary["queue_withdrawn"] is True
        assert by_id[str(plain_id)]["terminal_failure_code"] is None
        assert activity["status_counts"].get("scoring_failed") == 1
        assert activity["status_counts"].get("waiting_validator", 0) == 0

        filtered = (
            await client.get(
                "/api/v1/public/activity", params={"status": "scoring_failed"}
            )
        ).json()
        assert [entry["agent_id"] for entry in filtered["entries"]] == [str(agent_id)]

        pipeline = (
            await client.get(f"/api/v1/public/agent/{agent_id}/pipeline")
        ).json()
        assert pipeline["status"] == "scoring_failed"
        assert pipeline["validator_retry"] == {
            "state": "exhausted",
            "disposition": "terminal_artifact_failure",
            "terminal_failure_code": "inference_allowance_exhausted",
            "hold_failure_code": None,
            "retry_after": None,
        }

        # Historical profile entries keep their own scoring era when the
        # active board moves on; an unrelated withdrawal stays unaffected.
        await _activate_era(session_maker, _NEXT_ERA)
        old_profile = await client.get(f"/api/v1/public/miners/{_MINER_A}")
        assert old_profile.status_code == 200, old_profile.text
        assert old_profile.json()["submissions"][0]["status"] == "scoring_failed"
        unrelated = await client.get(f"/api/v1/public/miners/{_MINER_B}")
        assert unrelated.status_code == 200, unrelated.text
        assert unrelated.json()["submissions"][0]["status"] != "scoring_failed"

    async def test_retry_label_ignores_attempts_on_an_issuance_paused_validator(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        now = datetime.now(UTC)
        agent_id = UUID(
            await _seed_agent(
                session_maker,
                miner=_MINER_A,
                status=AgentStatus.EVALUATING,
                name="paused-validator-retry",
                screening_policy_version=SCREENING_POLICY_VERSION,
            )
        )
        async with session_maker() as session, session.begin():
            session.add(
                ValidatorHeartbeat(
                    validator_hotkey=_VALIDATOR_C,
                    software_version="0.68.5",
                    protocol_version=23,
                    code_digest="ab" * 32,
                    state="idle",
                    reported_at=now,
                    seen_at=now,
                    signature="cd" * 64,
                )
            )
            session.add(
                ValidatorTicket(
                    agent_id=agent_id,
                    validator_hotkey=_VALIDATOR_C,
                    status=TicketStatus.EXPIRED,
                    issued_at=now - timedelta(hours=2),
                    deadline=now - timedelta(hours=1),
                    bench_version=_ERA,
                    attempt_count=1,
                    infra_retry_grants=1,
                    retry_after=now - timedelta(minutes=30),
                )
            )
            session.add(
                ValidatorSlotSettingsRevision(
                    parent_revision=0,
                    scope="*",
                    settings={
                        "max_concurrent_slots": 8,
                        "disk_percent_ceiling": 90,
                        "memory_percent_ceiling": 90,
                        "cpu_percent_ceiling": 0,
                        "resource_block_percent_ceiling": 95,
                        "paused_validator_hotkeys": [_VALIDATOR_C],
                    },
                    checksum="a" * 64,
                    reason="do not wait for the legacy validator",
                    actor="backroom:test",
                )
            )
        app.state.session_maker = session_maker
        app.state.validator_slot_settings.invalidate()

        entry = (
            await client.get("/api/v1/public/activity", params={"q": str(agent_id)})
        ).json()["entries"][0]

        assert entry["retry_state"] == "queued"
        assert entry["retry_state"] != "retry_available"

    async def test_secondary_multislot_work_is_reported_as_scoring(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        """Every active capacity slot drives the submission lifecycle label."""
        primary_id = UUID(
            await _seed_agent(
                session_maker,
                miner=_MINER_A,
                status=AgentStatus.EVALUATING,
                name="primary-slot-agent",
                screening_policy_version=SCREENING_POLICY_VERSION,
            )
        )
        secondary_id = UUID(
            await _seed_agent(
                session_maker,
                miner=_MINER_B,
                status=AgentStatus.EVALUATING,
                name="sm118",
                screening_policy_version=SCREENING_POLICY_VERSION,
            )
        )
        now = datetime.now(UTC)
        deadline = now + timedelta(minutes=30)

        def progress(completed: int) -> dict:
            return {
                "stage": "running_benchmark",
                "completed": completed,
                "total": 351,
                "ticket_deadline": deadline.isoformat(),
            }

        async with session_maker() as session, session.begin():
            session.add(
                ValidatorHeartbeat(
                    validator_hotkey=_VALIDATOR_C,
                    software_version="0.43.13",
                    protocol_version=18,
                    code_digest="ab" * 32,
                    state="running_benchmark",
                    active_agent_id=primary_id,
                    benchmark_progress=progress(210),
                    benchmark_progress_reported=True,
                    benchmark_capacity={
                        "configured_slots": 2,
                        "healthy_slots": ["slot-0", "slot-1"],
                        "admission": "accepting",
                        "active": [
                            {
                                "slot_id": "slot-0",
                                "agent_id": str(primary_id),
                                "bench_version": _ERA,
                                "progress": progress(210),
                            },
                            {
                                "slot_id": "slot-1",
                                "agent_id": str(secondary_id),
                                "bench_version": _ERA,
                                "progress": progress(197),
                            },
                        ],
                    },
                    reported_at=now,
                    seen_at=now,
                    signature="cd" * 64,
                )
            )
            for slot_id, agent_id in (
                ("slot-0", primary_id),
                ("slot-1", secondary_id),
            ):
                session.add(
                    ValidatorTicket(
                        agent_id=agent_id,
                        validator_hotkey=_VALIDATOR_C,
                        slot_id=slot_id,
                        bench_version=_ERA,
                        status=TicketStatus.ISSUED,
                        issued_at=now - timedelta(seconds=1),
                        deadline=deadline,
                    )
                )
        _install_db(app, session_maker)

        activity = (await client.get("/api/v1/public/activity")).json()
        activity_by_id = {entry["agent_id"]: entry for entry in activity["entries"]}
        secondary = activity_by_id[str(secondary_id)]
        assert secondary["status"] == "evaluating"
        assert secondary["validator_queue_rank"] is None
        assert [work["slot_id"] for work in secondary["active_benchmarks"]] == [
            "slot-1"
        ]
        assert secondary["active_benchmarks"][0]["completed_checks"] == 197

        operations = (await client.get("/api/v1/public/operations")).json()
        operations_by_id = {
            entry["agent_id"]: entry for entry in operations["activity"]["entries"]
        }
        assert operations_by_id[str(secondary_id)]["status"] == "evaluating"
        assert operations["activity"]["status_counts"]["evaluating"] == 2

    async def test_per_case_notes_are_a_closed_vocabulary_not_scorer_free_text(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        # The Go scorers interpolate DATASET content into several per-case notes:
        # the memory grader embeds the distractor value it matched, and the
        # trajectory scorer embeds required/forbidden argument names. Those notes
        # must not reach an unauthenticated, CDN-cached response — least of all
        # `provisional_scores`, which is served BEFORE the /agent/{id}/dataset
        # reveal gate that holds answer keys until a run is finalized.
        distractor = "DISTRACTOR_CANARY_DO_NOT_PUBLISH"
        arg_key = "ARGKEY_CANARY_DO_NOT_PUBLISH"
        forbidden_arg = "FORBIDDENARG_CANARY_DO_NOT_PUBLISH"
        misrouted_tool = "TOOLNAME_CANARY_DO_NOT_PUBLISH"
        future_note = "EXPECTED_ANSWER_CANARY_DO_NOT_PUBLISH"
        rogue_kind = "canary_leak"
        sentinels = (
            distractor,
            arg_key,
            forbidden_arg,
            misrouted_tool,
            future_note,
            rogue_kind,
        )
        planted_notes = [
            # Mechanical notes that must SURVIVE, verbatim.
            "deterministic value match",
            "1 extra/unexpected tool call(s)",
            "capped: observable case not executed via tool_endpoint "
            "(self-report untrusted)",
            "judged correct=false grounded=true",
            # Value-bearing notes: the verdict survives, the value must not.
            f'surfaced a wrong same-attribute value "{distractor}" (scored 0)',
            f"wrong value for arg {arg_key}",
            f"forbidden arg present: {forbidden_arg}",
            f"misrouted a memory request to a non-memory tool: {misrouted_tool}",
            # A note a future scorer might add, and a rogue AnswerKind smuggled
            # through an otherwise-known template: both dropped by default.
            f"expected answer was {future_note}",
            f"deterministic {rogue_kind} match",
        ]
        details = {
            "bench_version": _ERA,
            "per_case": [
                {
                    "kind": "memory",
                    "category": "temporal_reasoning",
                    "score": 0.5,
                    "correct": False,
                    "latency_ms": 500,
                    "notes": planted_notes,
                }
            ],
        }

        # Finalized (k=3) — reaches /leaderboard and /agent/{id}/scores.
        finalized_id = await _seed_k3(
            session_maker,
            miner=_MINER_A,
            composites=[0.4, 0.5, 0.6],
            details=details,
        )
        # Provisional (accepted, pre-quorum) — reaches /pipeline provisional_scores.
        provisional_id = UUID(
            await _seed_agent(
                session_maker,
                miner=_MINER_B,
                status=AgentStatus.EVALUATING,
                screening_policy_version=SCREENING_POLICY_VERSION,
            )
        )
        async with session_maker() as session, session.begin():
            await upsert_score(
                session,
                agent_id=provisional_id,
                validator_hotkey=_VALIDATOR_C,
                bench_version=_ERA,
                run_id="provisional-notes",
                seed=42,
                composite=0.5,
                tool_mean=0.5,
                memory_mean=0.5,
                median_ms=500,
                n=114,
                generated_at=datetime.now(UTC),
                signature="ab" * 64,
                details=details,
            )
        _install_db(app, session_maker)

        responses = [
            await client.get("/api/v1/public/leaderboard"),
            await client.get("/api/v1/public/activity"),
            await client.get(f"/api/v1/public/agent/{provisional_id}/pipeline"),
            await client.get(f"/api/v1/public/agent/{finalized_id}/scores"),
        ]
        assert all(response.status_code == 200 for response in responses)
        # No planted dataset value appears anywhere, on any endpoint.
        for response in responses:
            for sentinel in sentinels:
                assert sentinel not in response.text

        published = (
            await client.get(f"/api/v1/public/agent/{provisional_id}/pipeline")
        ).json()["provisional_scores"][0]["case_results"][0]["notes"]
        assert published == [
            "deterministic value match",
            "1 extra/unexpected tool call(s)",
            "capped: observable case not executed via tool_endpoint "
            "(self-report untrusted)",
            "judged correct=false grounded=true",
            # The verdicts are kept; the values they were rendered around are gone.
            "surfaced a wrong same-attribute value (scored 0)",
            "wrong value for a required arg",
            "forbidden arg present",
            "misrouted a memory request to a non-memory tool",
        ]
        # The finalized projection publishes exactly the same closed vocabulary.
        assert responses[3].json()["scores"][0]["case_results"][0]["notes"] == published

    async def test_respects_limit(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        engine: AsyncEngine,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        await _seed_agent(session_maker, miner=_MINER_A)
        await _seed_agent(session_maker, miner=_MINER_B)
        _install_db(app, session_maker)
        statements: list[str] = []

        def record_statement(
            _connection: object,
            _cursor: object,
            statement: str,
            _parameters: object,
            _context: object,
            _executemany: bool,
        ) -> None:
            statements.append(statement)

        event.listen(engine.sync_engine, "before_cursor_execute", record_statement)
        try:
            body = (await client.get("/api/v1/public/activity?limit=1")).json()
        finally:
            event.remove(engine.sync_engine, "before_cursor_execute", record_statement)
        # Includes authority, assignments, queue floors, release state, queue
        # preview, retry state and ATH metadata around the page query itself.
        # Includes one bounded heartbeat query so retry labels only count work
        # that a currently available validator can actually consume, plus
        # one live handle-claim reservation read and one attested-owner fold
        # so family children keep a reserved handle.
        # Plus one bounded miner-avatar lookup for the page's hotkeys, and
        # one open-rollout read for the dueling-season gate on waiting rows.
        assert len(statements) <= 22
        assert body["count"] == 1
        assert body["total"] == 2
        assert body["total_pages"] == 2

    async def test_pipeline_labels_random_seed_fallback_without_block_provenance(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        agent_id = await _seed_k3(
            session_maker,
            miner=_MINER_A,
            composites=[0.52],
            status=AgentStatus.EVALUATING,
            dataset_seed_block=None,
            dataset_seed_block_hash=None,
            details={"bench_version": _ERA},
        )
        _install_db(app, session_maker)

        body = (await client.get(f"/api/v1/public/agent/{agent_id}/pipeline")).json()

        assert body["provisional_scores"][0]["seed_source"] == "random_fallback"

    async def test_pipeline_separates_canonical_quorum_from_continual_retests(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        from ditto.db.queries.confirmation_scores import (
            ConfirmationSeedScore,
            append_confirmation_scores,
        )

        agent_id = UUID(
            await _seed_k3(
                session_maker,
                miner=_MINER_A,
                composites=[0.91, 0.92, 0.93],
                status=AgentStatus.SCORED,
                details={"bench_version": _ERA},
                # This test writes its own continual-retest tickets on the same
                # composite key, so the helper must not also seed the canonical
                # quorum tickets.
                accepted_tickets=False,
            )
        )
        now = datetime.now(UTC)
        async with session_maker() as session, session.begin():
            canonical = list(
                await session.scalars(
                    select(Score)
                    .where(Score.agent_id == agent_id)
                    .order_by(Score.validator_hotkey)
                )
            )
            for score in canonical:
                score.created_at = now - timedelta(hours=1)
            completed_validator = canonical[0].validator_hotkey
            pending_validator = canonical[1].validator_hotkey
            replacement_validator = canonical[2].validator_hotkey
            await append_confirmation_scores(
                session,
                rows=[
                    ConfirmationSeedScore(
                        agent_id=agent_id,
                        validator_hotkey=completed_validator,
                        seed=111,
                        composite=0.94,
                        run_id="confirmation-run",
                        signature="ab" * 64,
                    ),
                    ConfirmationSeedScore(
                        agent_id=agent_id,
                        validator_hotkey=completed_validator,
                        seed=222,
                        composite=0.95,
                        run_id="confirmation-run",
                        signature="ab" * 64,
                    ),
                ],
                bench_version=_ERA,
                created_at=now,
            )
            session.add_all(
                [
                    ValidatorTicket(
                        agent_id=agent_id,
                        validator_hotkey=completed_validator,
                        status=TicketStatus.SCORED,
                        purpose=TicketPurpose.CONTINUAL_RETEST,
                        issued_at=now - timedelta(minutes=10),
                        deadline=now - timedelta(minutes=5),
                        bench_version=_ERA,
                    ),
                    ValidatorTicket(
                        agent_id=agent_id,
                        validator_hotkey=pending_validator,
                        status=TicketStatus.ISSUED,
                        purpose=TicketPurpose.CONTINUAL_RETEST,
                        issued_at=now,
                        deadline=now + timedelta(minutes=30),
                        bench_version=_ERA,
                    ),
                    ValidatorTicket(
                        agent_id=agent_id,
                        validator_hotkey=replacement_validator,
                        status=TicketStatus.ISSUED,
                        purpose=TicketPurpose.CANONICAL_QUORUM,
                        issued_at=now,
                        deadline=now + timedelta(minutes=30),
                        bench_version=_ERA,
                    ),
                ]
            )
        _install_db(app, session_maker)

        response = await client.get(f"/api/v1/public/agent/{agent_id}/pipeline")
        assert response.status_code == 200
        body = response.json()

        assert body["score_count"] == body["quorum"] == 3
        assert len(body["provisional_scores"]) == 3
        assert all("seed" in score for score in body["provisional_scores"])
        assert [score["composite"] for score in body["confirmation_scores"]] == [
            pytest.approx(0.94),
            pytest.approx(0.95),
        ]
        assert body["confirmation_sample_composites"] == [
            pytest.approx(0.94),
            pytest.approx(0.95),
        ]
        assert all("seed" not in score for score in body["confirmation_scores"])
        assert all("run_id" not in score for score in body["confirmation_scores"])
        # The public projection redacts the reusable CRN seed; the append-only
        # internal ledger still retains it for validator assignment and audit.
        async with session_maker() as session:
            from ditto.db.models import ConfirmationScore

            saved = list(
                await session.scalars(
                    select(ConfirmationScore)
                    .where(ConfirmationScore.agent_id == agent_id)
                    .order_by(ConfirmationScore.seed)
                )
            )
            assert [score.seed for score in saved] == [111, 222]
        assert {
            attempt["validator_hotkey"]: attempt["purpose"]
            for attempt in body["validation_attempts"]
        } == {
            completed_validator: "continual_retest",
            pending_validator: "continual_retest",
            replacement_validator: "canonical_quorum",
        }


class TestPublicSubmissionScores:
    async def _add_era_scores(
        self,
        maker: async_sessionmaker[AsyncSession],
        agent_id: str,
        *,
        composites: list[float],
        bench_version: int,
    ) -> None:
        """Record more accepted rows for one agent on a second benchmark era."""
        async with maker() as s, s.begin():
            for index, composite in enumerate(composites):
                await upsert_score(
                    s,
                    agent_id=UUID(agent_id),
                    validator_hotkey=_fake_validator_hotkey(index),
                    run_id=f"run_era_{bench_version}_{index}",
                    seed=987654321,
                    composite=composite,
                    tool_mean=composite,
                    memory_mean=composite,
                    median_ms=500,
                    n=110,
                    generated_at=datetime(2026, 6, 9, 12, index, 0, tzinfo=UTC),
                    signature="ab" * 64,
                    details={"bench_version": bench_version},
                    bench_version=bench_version,
                )

    async def test_detail_keeps_the_finalized_era_until_the_active_one_has_quorum(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        async with (
            session_maker() as floor_session,
            retired_era_writes_allowed(floor_session),
        ):
            agent_id = await _seed_k3(
                session_maker,
                miner=_MINER_A,
                composites=[0.794293, 0.783237, 0.783373],
                details={"bench_version": _PREV_ERA},
            )
        await self._add_era_scores(
            session_maker, agent_id, composites=[0.2, 0.4], bench_version=_ERA
        )
        await _activate_era(session_maker, _ERA)
        _install_db(app, session_maker)

        body = (await client.get(f"/api/v1/public/agent/{agent_id}/scores")).json()
        assert body["bench_version"] == _PREV_ERA
        assert body["score_count"] == 3
        assert body["total_score_count"] == 5
        assert body["median_composite"] == pytest.approx(0.783373)

    async def test_index_lists_recent_finalized_only(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        await _seed_k3(
            session_maker,
            miner=_MINER_A,
            composites=[0.4, 0.5, 0.6],
            base_time=datetime(2026, 6, 8, 10, 0, 0, tzinfo=UTC),
        )
        await _seed_k3(
            session_maker,
            miner=_MINER_B,
            composites=[0.7, 0.8, 0.9],
            base_time=datetime(2026, 6, 8, 14, 0, 0, tzinfo=UTC),
        )
        # Held + still-evaluating must be excluded from the index.
        await _seed_k3(
            session_maker,
            miner="5HeldMinerXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXXX",
            composites=[0.99, 0.99, 0.99],
            status=AgentStatus.ATH_PENDING_REVIEW,
        )
        _install_db(app, session_maker)

        body = (await client.get("/api/v1/public/submissions")).json()
        assert body["count"] == 2
        assert body["quorum"] == 3
        # Most recently scored first: MINER_B (14:00) before MINER_A (10:00).
        assert [s["miner_hotkey"] for s in body["submissions"]] == [_MINER_B, _MINER_A]
        top = body["submissions"][0]
        assert top["median_composite"] == pytest.approx(0.8)
        assert top["score_count"] == 3
        assert top["dataset_seed"] == 987654321
        assert top["last_scored_at"] is not None


async def _set_score_created_times(
    maker: async_sessionmaker[AsyncSession],
    *,
    agent_id: str,
    created_at: list[datetime],
) -> None:
    async with maker() as session, session.begin():
        scores = list(
            (
                await session.execute(
                    select(Score)
                    .where(Score.agent_id == UUID(agent_id))
                    .order_by(Score.bench_version, Score.validator_hotkey)
                )
            )
            .scalars()
            .all()
        )
        assert len(scores) == len(created_at)
        for score, recorded_at in zip(scores, created_at, strict=True):
            score.created_at = recorded_at


_UNSET = object()


async def _crown(
    maker: async_sessionmaker[AsyncSession],
    *,
    agent_id: str,
    first_crowned_at: datetime,
    weight_confirmed_at: datetime | None | object = _UNSET,
    emission_confirmed_at: datetime | None | object = _UNSET,
) -> None:
    """Mark an agent as having held the KOTH crown.

    By default both weight and emission confirmations are stamped at the same instant
    (a fully armed king). Pass ``weight_confirmed_at=None`` for an ever-king that
    has not yet been confirmed on-chain, so its window has not started.
    """
    confirmed = (
        first_crowned_at if weight_confirmed_at is _UNSET else weight_confirmed_at
    )
    async with maker() as session, session.begin():
        session.add(
            AgentKingship(
                agent_id=UUID(agent_id),
                first_crowned_at=first_crowned_at,
                weight_confirmed_at=confirmed,
                emission_confirmed_at=(
                    confirmed
                    if emission_confirmed_at is _UNSET
                    else emission_confirmed_at
                ),
            )
        )


class TestPublicArtifactRelease:
    async def test_fourth_score_does_not_restart_the_quorum_embargo(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        now = datetime.now(UTC)
        agent_id = await _seed_k3(
            session_maker,
            miner=_MINER_A,
            composites=[0.4, 0.5, 0.6, 0.7],
        )
        await _set_score_created_times(
            session_maker,
            agent_id=agent_id,
            created_at=[
                now - timedelta(hours=27),
                now - timedelta(hours=26),
                now - timedelta(hours=25),
                now - timedelta(minutes=5),
            ],
        )
        await _crown(
            session_maker,
            agent_id=agent_id,
            first_crowned_at=now - timedelta(hours=49),
        )
        _install_db(app, session_maker)
        storage = AsyncMock()
        storage.presigned_get_url.return_value = "https://objects.example/source"

        async def _storage():
            return storage

        app.dependency_overrides[get_storage_client] = _storage

        response = await client.get(f"/api/v1/public/agent/{agent_id}/artifact")
        assert response.status_code == 200

    async def test_embargo_and_review_hold_fail_closed(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        now = datetime.now(UTC)
        embargoed_id = await _seed_k3(
            session_maker, miner=_MINER_A, composites=[0.4, 0.5, 0.6]
        )
        held_id = await _seed_k3(
            session_maker,
            miner=_MINER_B,
            composites=[0.9, 0.9, 0.9],
            status=AgentStatus.ATH_PENDING_REVIEW,
        )
        await _set_score_created_times(
            session_maker,
            agent_id=embargoed_id,
            created_at=[
                now - timedelta(hours=3),
                now - timedelta(hours=2),
                now - timedelta(hours=1),
            ],
        )
        # King only an hour ago, so still inside the 48h window: embargoed.
        await _crown(
            session_maker,
            agent_id=embargoed_id,
            first_crowned_at=now - timedelta(hours=1),
        )
        await _set_score_created_times(
            session_maker,
            agent_id=held_id,
            created_at=[
                now - timedelta(hours=10),
                now - timedelta(hours=9),
                now - timedelta(hours=8),
            ],
        )
        _install_db(app, session_maker)
        storage = AsyncMock()

        async def _storage():
            return storage

        app.dependency_overrides[get_storage_client] = _storage

        embargoed = await client.get(f"/api/v1/public/agent/{embargoed_id}/artifact")
        assert embargoed.status_code == 425
        assert "embargoed until" in embargoed.json()["message"]
        held = await client.get(f"/api/v1/public/agent/{held_id}/artifact")
        assert held.status_code == 404
        storage.presigned_get_url.assert_not_awaited()

        entries = (await client.get("/api/v1/public/activity")).json()["entries"]
        held_entry = next(entry for entry in entries if entry["agent_id"] == held_id)
        assert held_entry["artifact_release"]["status"] == "under_review"
        assert held_entry["artifact_release"]["download_available"] is False


async def _set_never(maker: async_sessionmaker[AsyncSession]) -> None:
    """Append a `never` policy the way the admin board would.

    Chains onto the current head: `parent_revision` is UNIQUE and the
    migration chain seeds the operative default, so the table is never empty
    in production.
    """
    async with maker() as session, session.begin():
        head = await session.scalar(
            select(func.max(ArtifactReleaseSettingsRevision.revision))
        )
        session.add(
            ArtifactReleaseSettingsRevision(
                parent_revision=head or 0,
                disclosure="never",
                embargo_hours=48,
                reason="Subnet policy: submitted source is not published",
                actor="operator@example.com",
            )
        )


class TestNeverDiscloseReleasePolicy:
    """`disclosure = never`: the subnet publishes no source at all.

    The gate it overrides is narrow already -- king-only, chain-confirmed,
    embargoed -- so the cases worth pinning are the ones where every other term
    of that conjunction is satisfied and release still must not happen.
    """

    async def test_the_rest_of_the_public_record_is_unchanged(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        """Withholding source withholds source. It is not a hidden retirement.

        v7 is live and driving validator weights; a release-visibility setting
        that also removed submissions from the ledger would be a scoring change
        wearing a privacy label. Scores, the dataset pin and rank stay exactly
        as public as they were.
        """
        now = datetime.now(UTC)
        agent_id = await _seed_k3(
            session_maker, miner=_MINER_A, composites=[0.7, 0.8, 0.9]
        )
        await _crown(
            session_maker,
            agent_id=agent_id,
            first_crowned_at=now - timedelta(hours=72),
        )
        _install_db(app, session_maker)
        storage = AsyncMock()

        async def _storage():
            return storage

        app.dependency_overrides[get_storage_client] = _storage

        before = (await client.get(f"/api/v1/public/agent/{agent_id}/scores")).json()
        await _set_never(session_maker)
        after = (await client.get(f"/api/v1/public/agent/{agent_id}/scores")).json()

        assert after["artifact_release"] != before["artifact_release"]
        # `generated_at` is the response timestamp and moves on every call.
        volatile = {"artifact_release", "generated_at"}
        assert {k: v for k, v in after.items() if k not in volatile} == {
            k: v for k, v in before.items() if k not in volatile
        }


async def _seed_audit(maker: async_sessionmaker[AsyncSession], *, n: int) -> None:
    """Append ``n`` chained score entries to the audit log."""
    async with maker() as s, s.begin():
        for i in range(n):
            await append_audit_entry(
                s,
                agent_id=uuid4(),
                validator_hotkey="5GrwvaEF5zXb26Fz9rcQpDWS57CtERHpNehXCPcNoHGKutQY",
                event=EVENT_SCORE,
                payload={"run_id": f"run_{i}", "composite": 0.5, "seed": 42},
                recorded_at=datetime(2026, 6, 8, 12, i, 0, tzinfo=UTC),
            )


class _FakeRevealGenerator:
    """Stands in for the data-pipeline generate service on the reveal path."""

    def __init__(
        self,
        *,
        artifact: dict | None = None,
        sha: str = "cd" * 32,
        fail: bool = False,
    ) -> None:
        self._artifact = artifact if artifact is not None else {"bench_version": _ERA}
        self._sha = sha
        self._fail = fail
        self.calls = 0
        self.bench_versions: list[int] = []

    async def fetch_dataset(
        self, seed: int, run_size: str, bench_version: int
    ) -> tuple[dict, str]:
        # ``bench_version`` is required, not defaulted. The reveal endpoint used
        # to omit it and take the old default of 2, which served the v2 dataset
        # for every finalized agent regardless of the era it ran. Recording it
        # here is what lets a test assert the endpoint asked for the right one.
        self.calls += 1
        self.bench_versions.append(bench_version)
        if self._fail:
            raise DataPipelineError("generate service down")
        return {**self._artifact, "seed": seed, "run_size": run_size}, self._sha


def _install_generator(app: FastAPI, generator: object) -> None:
    async def _gen() -> object:
        return generator

    app.dependency_overrides[get_dataset_generator] = _gen


class TestPublicDatasetReveal:
    async def test_503_when_generator_unavailable(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        agent_id = await _seed_k3(
            session_maker, miner=_MINER_A, composites=[0.4, 0.5, 0.6]
        )
        _install_db(app, session_maker)
        _install_generator(app, _FakeRevealGenerator(fail=True))
        resp = await client.get(f"/api/v1/public/agent/{agent_id}/dataset")
        assert resp.status_code == 503


class TestPublicBenchCorpus:
    async def test_retired_version_serves_full_answer_keys(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        # A run scored under a retired era, with a newer one active. Its full
        # per-case answer keys are released verbatim. The era is retired in the
        # ledger's sense too now -- the floor refuses new rows on it -- so the
        # grandfathered rows have to be written the way production holds them.
        details = {
            "bench_version": _PREV_ERA,
            "per_case": [
                {
                    "category": "web_search",
                    "score": 0.6,
                    "expected": ["search_web"],
                    "called": ["search_web"],
                    "case_id": "web_search-1-0001",
                }
            ],
        }
        async with (
            session_maker() as floor_session,
            retired_era_writes_allowed(floor_session),
        ):
            await _seed_k3(
                session_maker,
                miner=_MINER_A,
                composites=[0.4, 0.5, 0.6],
                details=details,
            )
        await _activate_era(session_maker)
        _install_db(app, session_maker)

        resp = await client.get(f"/api/v1/public/bench/{_PREV_ERA}/corpus")
        assert resp.status_code == 200
        body = resp.json()
        assert body["bench_version"] == _PREV_ERA
        assert body["total"] == 3  # three validator rows
        entry = body["entries"][0]
        # The FULL answer key is present (retired = safe).
        assert entry["per_case"][0]["expected"] == ["search_web"]
        assert entry["per_case"][0]["case_id"] == "web_search-1-0001"


class TestPublicAudit:
    async def test_feed_returns_chained_entries(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        await _seed_audit(session_maker, n=3)
        _install_db(app, session_maker)

        resp = await client.get("/api/v1/public/audit")
        assert resp.status_code == 200
        assert (
            resp.headers["Cache-Control"]
            == "public, max-age=30, stale-while-revalidate=120"
        )
        body = resp.json()
        assert body["count"] == 3
        assert body["genesis_hash"] == GENESIS_HASH
        entries = body["entries"]
        # Oldest first, contiguous seqs, and each links to the prior entry_hash.
        assert [e["seq"] for e in entries] == sorted(e["seq"] for e in entries)
        assert entries[0]["prev_hash"] == GENESIS_HASH
        for prev, cur in zip(entries, entries[1:], strict=False):
            assert cur["prev_hash"] == prev["entry_hash"]
        assert body["head_hash"] == entries[-1]["entry_hash"]
        # The signed-tuple payload is present; no per-case answer key ever is.
        assert entries[0]["payload"]["run_id"] == "run_0"
        assert '"per_case"' not in resp.text


class TestBenchConfig:
    """GET /public/bench/config exposes the frozen-model + grading setup."""

    async def test_open_v7_rollout_keeps_active_v6_harness_authoritative(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch,
    ) -> None:
        _install_db(app, session_maker)
        monkeypatch.delenv("BENCH_HARNESS_MODEL_ID", raising=False)
        monkeypatch.delenv("BENCH_HARNESS_SERVING", raising=False)
        # The active era has to be the RETIRED one this test is named after, or
        # there is nothing to assert: with no activation on record the ledger
        # answers the floor, which is the rollout's own target, and
        # "active != desired" -- the whole point -- collapses to 7 == 7.
        #
        # v6 held authority exactly this way in production, through an activated
        # rollout that now sits beneath the floor. Grandfathering it is
        # reproducing that row, not inventing one.
        async with (
            session_maker() as floor_session,
            retired_era_writes_allowed(floor_session),
            floor_session.begin(),
        ):
            await grandfather_active_era(
                floor_session,
                version=_PREV_ERA,
                now=datetime(2026, 6, 1, tzinfo=UTC),
                from_version=DEFAULT_BENCH_VERSION,
            )
        async with session_maker() as session, session.begin():
            session.add(
                BenchmarkRollout(
                    rollout_id=uuid4(),
                    from_version=_PREV_ERA,
                    desired_version=_ERA,
                    status="collecting",
                    cohort_size=5,
                    created_at=datetime.now(UTC),
                )
            )

        body = (await client.get("/api/v1/public/bench/config")).json()

        assert body["bench_version"] == _PREV_ERA
        assert body["desired_bench_version"] == _ERA
        assert body["harness"]["canonical_id"] == "qwen/qwen3-32b"
        assert body["harness"]["serving"] == "Qwen/Qwen3-32B-TEE"
        assert body["harness"]["thinking"] is False
        assert body["harness"]["reasoning_effort"] is None

    async def test_mirror_template_from_env(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch,
    ) -> None:
        _install_db(app, session_maker)
        monkeypatch.setenv("STORAGE_PUBLIC_BUCKET", "ditto-platform-public-dev")
        body = (await client.get("/api/v1/public/bench/config")).json()
        assert body["public_mirror_url_template"] == (
            "https://storage.googleapis.com/ditto-platform-public-dev/scored/{agent_id}.json"
        )
        assert body["public_transcript_url_template"] is None
        assert body["public_transcript_telemetry_url_template"] == (
            "/api/v1/public/bench/transcript/{sha256}/telemetry"
        )

    async def test_transcript_telemetry_is_verified_allowlisted_and_immutable(
        self, app: FastAPI, client: httpx.AsyncClient
    ) -> None:
        body = json.dumps(
            {
                "execution": {"cases": 1, "succeeded": 1, "max_duration_ms": 25},
                "model_relay": {
                    "requests": 2,
                    "successes": 1,
                    "route_probe_attempts": 2,
                    "route_probe_routed": 1,
                },
                "cases": [
                    {
                        "prompt": "private question",
                        "response": "private answer",
                        "execution": {
                            "total_duration_ms": 25,
                            "terminal_outcome": "success",
                            "attempts": [
                                {
                                    "attempt": 1,
                                    "duration_ms": 25,
                                    "outcome": "success",
                                    "http_status": 200,
                                    "error": "private raw error",
                                }
                            ],
                        },
                    }
                ],
            },
            separators=(",", ":"),
        ).encode()
        digest = hashlib.sha256(body).hexdigest()
        storage = AsyncMock()
        storage.get_object.return_value = body

        async def _storage():
            return storage

        app.dependency_overrides[get_storage_client] = _storage
        response = await client.get(
            f"/api/v1/public/bench/transcript/{digest}/telemetry"
        )

        assert response.status_code == 200
        assert response.json() == {
            "source_sha256": digest,
            "execution": {
                "cases": 1,
                "succeeded": 1,
                "timed_out": 0,
                "cancelled": 0,
                "retried": 0,
                "total_attempts": 0,
                "median_duration_ms": None,
                "p95_duration_ms": None,
                "max_duration_ms": 25,
            },
            "model_relay": {
                "requests": 2,
                "successes": 1,
                "infrastructure_failures": 0,
                "caller_cancellations": 0,
                "upstream_attempts": 0,
                "retries": 0,
                "route_probe_attempts": 2,
                "route_probe_routed": 1,
            },
            "cases": [
                {
                    "position": 1,
                    "total_duration_ms": 25,
                    "terminal_outcome": "success",
                    "timed_out": False,
                    "cancelled": False,
                    "attempts": [
                        {
                            "attempt": 1,
                            "duration_ms": 25,
                            "outcome": "success",
                            "http_status": 200,
                        }
                    ],
                }
            ],
        }
        assert "private" not in response.text
        assert "immutable" in response.headers["cache-control"]
        storage.get_object.assert_awaited_once_with(
            key=f"transcripts/{digest}.json", max_bytes=32 << 20
        )

    async def test_transcript_rejects_bad_address_and_stored_digest(
        self, app: FastAPI, client: httpx.AsyncClient
    ) -> None:
        storage = AsyncMock()

        async def _storage():
            return storage

        app.dependency_overrides[get_storage_client] = _storage
        assert (
            await client.get("/api/v1/public/bench/transcript/not-a-digest/telemetry")
        ).status_code == 404
        storage.get_object.assert_not_awaited()

        expected = "0" * 64
        storage.get_object.return_value = b"{}"
        response = await client.get(
            f"/api/v1/public/bench/transcript/{expected}/telemetry"
        )
        assert response.status_code == 502

    async def test_transcript_missing_is_not_publicly_distinguishable(
        self, app: FastAPI, client: httpx.AsyncClient
    ) -> None:
        storage = AsyncMock()
        storage.get_object.side_effect = ObjectDownloadFailedError("missing")

        async def _storage():
            return storage

        app.dependency_overrides[get_storage_client] = _storage
        response = await client.get(
            "/api/v1/public/bench/transcript/" + "a" * 64 + "/telemetry"
        )
        assert response.status_code == 404


class TestBenchmarkStallDetection:
    """``_benchmark_stalled`` must separate a stuck run from a stuck stream.

    The operator complaint this answers is "I cannot tell whether the bench is
    wedged or the reporting is". Those are two different faults with two
    different owners, and they are computed from two different signals:
    ``stalled`` reads the run's own reported progress against elapsed time, while
    liveness (``online`` / ``heartbeat_stale``) reads ``seen_at``. A run that is
    frozen but reporting must read stalled-and-online; a validator that has gone
    quiet must not be reported as a stalled run.
    """

    _START = datetime(2026, 7, 25, 12, 0, tzinfo=UTC)


class TestPublicProgressResolution:
    """``percent`` is exact, and the allowlist it lives in stays closed.

    The 5% quantizer was removed because it withheld nothing: ``completed_checks``
    and ``total_checks`` are published exactly on the same model, so the ratio was
    always derivable. These tests pin both halves of that argument — the
    resolution is now exact, *and* nothing per-case rode in alongside it.
    """

    def test_operations_keeps_an_active_retest_beyond_terminal_history(self) -> None:
        """A finalized top-five row remains visible while its retest runs."""
        active_id = uuid4()
        projected = [
            (SimpleNamespace(agent=SimpleNamespace(agent_id=uuid4())), "scored")
            for _ in range(51)
        ]
        active_row = (
            SimpleNamespace(agent=SimpleNamespace(agent_id=active_id)),
            "live",
        )
        rows = public_endpoint._operations_activity_rows(
            [*projected, active_row],
            board_statuses={"evaluating"},
            board_active_agent_ids={active_id},
            terminal_history_limit=50,
        )

        assert active_row in rows
        assert len(rows) == 51
        assert rows.count(active_row) == 1

    def test_operations_keeps_conditional_integrity_review_visible(self) -> None:
        review_row = (
            SimpleNamespace(agent=SimpleNamespace(agent_id=uuid4())),
            "under_review",
        )

        rows = public_endpoint._operations_activity_rows(
            [review_row],
            board_statuses={"evaluating", "under_review"},
            board_active_agent_ids=set(),
            terminal_history_limit=50,
        )

        assert rows == [review_row]

    @staticmethod
    def _progress(
        stage: str, completed: int | None, total: int | None
    ) -> PublicBenchmarkProgress:
        now = datetime(2026, 7, 25, 12, 0, tzinfo=UTC)
        work = SimpleNamespace(
            agent=SimpleNamespace(agent_id=uuid4(), name="lihai"),
            ticket=SimpleNamespace(slot_id="slot-0", bench_version=7, issued_at=now),
            progress=SimpleNamespace(stage=stage, completed=completed, total=total),
            inference_activity_at=None,
        )
        return public_endpoint._public_benchmark_progress(work, now)  # type: ignore[arg-type]

    def test_a_full_bar_means_finished(self) -> None:
        """281/281 is held at 99% until the run leaves the scoring stages."""
        assert self._progress("running_benchmark", 281, 281).percent == 99
        assert self._progress("finalizing", 281, 281).percent == 100
        assert self._progress("submitting_result", 281, 281).percent == 100
