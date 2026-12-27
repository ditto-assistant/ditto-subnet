"""Unit tests for the pure half of :mod:`ditto.api_server.efficiency`.

The relative token-efficiency bonus math must be deterministic and robust:
lineage dedupe, nearest-rank quartile + median reference, linear
interpolation boundaries, the N_min activation gate, and the strictly-upside
guarantee are all covered here without a database.
"""

from __future__ import annotations

import copy
import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock
from uuid import UUID

import pytest

from ditto.api_server.config import EfficiencyBonusConfig
from ditto.api_server.efficiency import (
    BONUS_RUN_SIZE,
    CURVE_VERSION_BOUNDED_FACTOR,
    MIN_BONUS_BENCH_VERSION,
    CohortReference,
    EfficiencyCandidate,
    audited_token_total,
    audited_v9_token_total,
    bonus_for_submission,
    bounded_efficiency_factor,
    build_cohort_snapshot,
    factor_for_submission,
    lineage_key,
    read_efficiency_board,
)
from ditto_screening_protocol.bench_v9 import V9BaseEvidence, V9ScoreGateEvidence

_T0 = datetime(2026, 7, 24, 12, 0, 0, tzinfo=UTC)
_V9_VECTOR = (
    Path(__file__).resolve().parents[5]
    / "services/dittobench-api/testdata/v9_base_contract_vectors.json"
)


def _uuid(n: int) -> UUID:
    return UUID(int=n)


def _candidate(
    n: int,
    *,
    composite: float = 0.8,
    memory_mean: float = 0.7,
    token_total: float | None = 100_000.0,
    lineage: str | None = None,
    owner: str | None = None,
    first_seen: datetime | None = None,
) -> EfficiencyCandidate:
    return EfficiencyCandidate(
        agent_id=_uuid(n),
        miner_hotkey=f"5Miner{n}",
        lineage_key=lineage or f"sha:{n:064x}",
        composite=composite,
        memory_mean=memory_mean,
        token_total=token_total,
        first_seen=first_seen or _T0,
        owner_key=owner,
    )


def _usage(total: int, *, status: str = "complete", unavailable: int = 0) -> dict:
    return {
        "token_usage": {
            "status": status,
            "total_tokens": total,
            "usage_unavailable": unavailable,
        }
    }


def _v9_usage(
    total: int = 1_440,
    *,
    model_updates: dict[str, object] | None = None,
) -> dict:
    raw = copy.deepcopy(json.loads(_V9_VECTOR.read_text())["vectors"][0]["details"])
    model_use = raw["score_gates"]["model_use"]
    model_use["prompt_tokens"] = total - 240
    model_use["completion_tokens"] = 240
    if model_updates is not None:
        model_use.update(model_updates)
    gates = V9ScoreGateEvidence.model_validate(raw["score_gates"])
    raw["score_gates_sha256"] = gates.digest_hex()
    evidence = V9BaseEvidence.model_validate(raw)
    return {
        "v9_base": raw,
        "base_evidence_sha256": evidence.digest_hex(),
    }


class TestAuditedTokenTotal:
    def test_ignores_incomplete_and_malformed_rows(self) -> None:
        blobs = [
            _usage(100),
            _usage(999_999, status="unavailable"),
            _usage(999_999, unavailable=3),
            {"token_usage": {"status": "complete", "total_tokens": "1"}},
            {"token_usage": {"status": "complete", "total_tokens": -5}},
            {"token_usage": {"status": "complete", "total_tokens": True}},
            {"token_usage": "nope"},
            {},
            None,
        ]
        assert audited_token_total(blobs) == 100.0


class TestAuditedV9TokenTotal:
    def test_mean_includes_protocol_19_continual_retest_seeds(self) -> None:
        # Observations are [1800 (quorum seed), 800, 1600] -> mean 1400.
        assert audited_v9_token_total(
            [_v9_usage(1_440), _v9_usage(1_800), _v9_usage(2_400)],
            continual_seed_token_totals=[800, 1_600],
        ) == pytest.approx(1_400.0)

    def test_explicit_invalid_continual_evidence_fails_closed(self) -> None:
        assert (
            audited_v9_token_total(
                [_v9_usage(1_440), _v9_usage(1_800), _v9_usage(2_400)],
                continual_seed_token_totals=[800],
                continual_cost_evidence_valid=False,
            )
            is None
        )

    @pytest.mark.parametrize("bad", [0, float("nan"), True])
    def test_malformed_retest_observation_fails_closed(self, bad: object) -> None:
        assert (
            audited_v9_token_total(
                [_v9_usage(1_440), _v9_usage(1_800), _v9_usage(2_400)],
                continual_seed_token_totals=[bad],  # type: ignore[list-item]
            )
            is None
        )

    @pytest.mark.parametrize(
        "model_updates",
        [
            # One cheap probe still passes the frozen one-basis-point v9 base
            # contract, but it is not authority for an efficiency reward.
            {
                "administered_cases": 3,
                "eligible_cases": 3,
                "successful_inference_cases": 1,
                "missing_inference_cases": 2,
                "observed_requests": 1,
                "successful_requests": 1,
                "prompt_tokens": 900,
                "completion_tokens": 0,
                "request_coverage_bps": 3_333,
                "coverage_bps": 3_333,
                "excluded": {
                    "preflight": 0,
                    "ablation": 0,
                    "undelivered": 0,
                    "validator_fault": 0,
                },
            },
            # One large padded request clears token-volume floors but does not
            # prove model involvement across a normal scored run.
            {
                "administered_cases": 8,
                "eligible_cases": 8,
                "successful_inference_cases": 1,
                "missing_inference_cases": 7,
                "observed_requests": 1,
                "successful_requests": 1,
                "prompt_tokens": 1_600,
                "completion_tokens": 0,
                "excluded": {
                    "preflight": 0,
                    "ablation": 0,
                    "undelivered": 0,
                    "validator_fault": 0,
                },
                "request_coverage_bps": 1_250,
                "coverage_bps": 1_250,
            },
            # Attributed breadth and per-request prompt size pass, but total
            # prompt volume is one token below the per-case floor.
            {
                "administered_cases": 8,
                "eligible_cases": 8,
                "successful_inference_cases": 4,
                "missing_inference_cases": 4,
                "observed_requests": 4,
                "successful_requests": 4,
                "prompt_tokens": 1_599,
                "completion_tokens": 0,
                "excluded": {
                    "preflight": 0,
                    "ablation": 0,
                    "undelivered": 0,
                    "validator_fault": 0,
                },
                "request_coverage_bps": 5_000,
                "coverage_bps": 5_000,
            },
            # Breadth and per-case volume pass, but request padding makes the
            # average prompt one token smaller than the calibrated floor.
            {
                "administered_cases": 4,
                "eligible_cases": 4,
                "successful_inference_cases": 2,
                "missing_inference_cases": 2,
                "observed_requests": 4,
                "successful_requests": 4,
                "prompt_tokens": 1_199,
                "completion_tokens": 0,
                "excluded": {
                    "preflight": 0,
                    "ablation": 0,
                    "undelivered": 0,
                    "validator_fault": 0,
                },
                "request_coverage_bps": 10_000,
                "coverage_bps": 5_000,
            },
            # Per-case probe padding clears breadth but not meaningful prompt
            # size per case or per request.
            {
                "successful_inference_cases": 3,
                "missing_inference_cases": 0,
                "observed_requests": 3,
                "successful_requests": 3,
                "prompt_tokens": 222,
                "completion_tokens": 0,
                "request_coverage_bps": 10_000,
                "coverage_bps": 10_000,
            },
        ],
    )
    def test_rejects_model_bypass_shapes_that_pass_base_contract(
        self, model_updates: dict[str, object]
    ) -> None:
        usage = _v9_usage(model_updates=model_updates)
        assert usage["v9_base"]["score_gates"]["model_use"]["result"] == "passed"
        assert audited_v9_token_total([usage, usage, usage]) is None

    def test_one_integrity_failure_invalidates_the_whole_quorum(self) -> None:
        probe = _v9_usage(
            model_updates={
                "successful_inference_cases": 3,
                "missing_inference_cases": 0,
                "observed_requests": 3,
                "successful_requests": 3,
                "prompt_tokens": 222,
                "completion_tokens": 0,
                "request_coverage_bps": 10_000,
                "coverage_bps": 10_000,
            }
        )
        assert audited_v9_token_total([_v9_usage(), _v9_usage(), probe]) is None

    def test_requires_the_signature_bound_base_digest(self) -> None:
        missing_digest = _v9_usage()
        missing_digest.pop("base_evidence_sha256")
        wrong_digest = _v9_usage()
        wrong_digest["base_evidence_sha256"] = "00" * 32

        assert audited_v9_token_total([missing_digest] * 3) is None
        assert audited_v9_token_total([wrong_digest] * 3) is None

    def test_ignores_legacy_or_reconciliation_annotations(self) -> None:
        legacy = _usage(1)
        legacy["platform_model_use_reconciliation"] = {"verdict": "pass"}
        assert audited_v9_token_total([legacy, legacy, legacy]) is None


class TestLineageKey:
    def test_prefers_normalized_source_hash(self) -> None:
        assert lineage_key("aa" * 32, "bb" * 32) == "nsh:" + "aa" * 32


class TestBuildCohortSnapshot:
    def _snapshot(self, candidates, **overrides) -> CohortReference:
        from typing import Any

        kwargs: dict[str, Any] = {
            "bench_version": MIN_BONUS_BENCH_VERSION,
            "run_size": BONUS_RUN_SIZE,
            "epoch_index": 1000,
            "cohort_limit": 25,
            "n_min": 4,
            "bonus_cap": 0.05,
            "quality_floor": 0.0,
            "memory_floor": 0.0,
        }
        kwargs.update(overrides)
        return build_cohort_snapshot(candidates, **kwargs)

    def test_equal_quality_owner_reference_uses_lower_cost_before_arrival(self) -> None:
        earlier_expensive = _candidate(
            1,
            composite=0.8,
            token_total=160.0,
            owner="coldkey:a",
            first_seen=_T0,
        )
        later_lean = _candidate(
            2,
            composite=0.8,
            token_total=90.0,
            owner="coldkey:a",
            first_seen=_T0 + timedelta(hours=1),
        )
        snapshot = self._snapshot(
            [
                earlier_expensive,
                later_lean,
                _candidate(3, token_total=100.0, owner="coldkey:b"),
                _candidate(4, token_total=110.0, owner="coldkey:c"),
                _candidate(5, token_total=120.0, owner="coldkey:d"),
            ],
            n_min=4,
        )

        assert snapshot.active
        assert {member.agent_id for member in snapshot.members} == {
            _uuid(2),
            _uuid(3),
            _uuid(4),
            _uuid(5),
        }
        lean = next(
            member for member in snapshot.members if member.agent_id == _uuid(2)
        )
        assert lean.collapsed_agent_ids == (_uuid(1),)

    def test_dedupe_applies_before_n_min(self) -> None:
        # Four submissions but only three lineages: the gate must see 3.
        candidates = [
            _candidate(1, lineage="sha:dup", token_total=100.0),
            _candidate(2, lineage="sha:dup", token_total=100.0),
            _candidate(3, token_total=100.0),
            _candidate(4, token_total=100.0),
        ]
        snapshot = self._snapshot(candidates, n_min=4)
        assert not snapshot.active
        assert len(snapshot.members) == 3


class TestBonusForSubmission:
    def _reference(
        self,
        *,
        active: bool = True,
        curve_version: int = 1,
        deep_bonus_cap: float | None = None,
        deep_frontier_ratio: float | None = None,
    ) -> CohortReference:
        return CohortReference(
            bench_version=7,
            run_size=BONUS_RUN_SIZE,
            epoch_index=1000,
            active=active,
            cohort_limit=25,
            n_min=4,
            bonus_cap=0.05,
            quality_floor=0.5,
            memory_floor=0.4,
            reference_p25_tokens=100.0 if active else None,
            reference_median_tokens=200.0 if active else None,
            members=(),
            curve_version=curve_version,
            deep_bonus_cap=deep_bonus_cap,
            deep_frontier_ratio=deep_frontier_ratio,
        )

    def test_unqualified_submission_awards_nothing(self) -> None:
        reference = self._reference()
        assert bonus_for_submission(0.4, 0.9, 50.0, reference) == 0.0  # sandbag
        assert bonus_for_submission(0.9, 0.3, 50.0, reference) == 0.0  # memory gut
        assert bonus_for_submission(0.9, 0.9, None, reference) == 0.0  # unaudited

    def test_two_tier_reference_uses_the_deep_curve(self) -> None:
        reference = self._reference(
            curve_version=2, deep_bonus_cap=0.10, deep_frontier_ratio=0.5
        )
        assert bonus_for_submission(0.9, 0.9, 40.0, reference) == 0.10  # saturated
        assert bonus_for_submission(0.9, 0.9, 75.0, reference) == pytest.approx(0.075)
        assert bonus_for_submission(0.9, 0.9, 100.0, reference) == 0.05
        assert bonus_for_submission(0.9, 0.9, 150.0, reference) == 0.025

    def test_pre_tier_snapshot_policy_reproduces_single_tier_bonuses(self) -> None:
        # A curve_version-1 snapshot must reproduce its original bonuses even
        # if it (hypothetically) carried tier-2 knobs: the frozen policy
        # version, not the current config, decides the curve.
        legacy = self._reference(
            curve_version=1, deep_bonus_cap=0.10, deep_frontier_ratio=0.5
        )
        assert bonus_for_submission(0.9, 0.9, 40.0, legacy) == 0.05
        assert bonus_for_submission(0.9, 0.9, 75.0, legacy) == 0.05
        assert bonus_for_submission(0.9, 0.9, 100.0, legacy) == 0.05


class TestBoundedEfficiencyFactor:
    _KW = {
        "reference_cost": 100.0,
        "alpha": 0.25,
        "minimum_factor": 0.85,
        "maximum_factor": 1.10,
    }

    def test_cheaper_is_bonus_and_expensive_is_penalty(self) -> None:
        assert bounded_efficiency_factor(50.0, **self._KW) > 1.0
        assert bounded_efficiency_factor(200.0, **self._KW) < 1.0

    @pytest.mark.parametrize(
        "bad",
        [
            0.0,
            float("nan"),
        ],
    )
    def test_bad_agent_cost_is_neutral(self, bad: float) -> None:
        assert bounded_efficiency_factor(bad, **self._KW) == 1.0

    @pytest.mark.parametrize(
        "override",
        [
            {"reference_cost": 0.0},
            {"minimum_factor": 0.84},
            {"maximum_factor": 1.11},
        ],
    )
    def test_invalid_frozen_policy_is_neutral(self, override: dict[str, float]) -> None:
        assert bounded_efficiency_factor(100.0, **{**self._KW, **override}) == 1.0

    def test_factor_for_submission_uses_frozen_snapshot_not_examples(self) -> None:
        reference = CohortReference(
            bench_version=9,
            run_size=BONUS_RUN_SIZE,
            epoch_index=1000,
            active=True,
            cohort_limit=25,
            n_min=8,
            bonus_cap=0.05,
            quality_floor=0.5,
            memory_floor=0.4,
            reference_p25_tokens=120_000.0,
            reference_median_tokens=200_000.0,
            members=(),
            curve_version=CURVE_VERSION_BOUNDED_FACTOR,
            factor_alpha=0.25,
            minimum_factor=0.85,
            maximum_factor=1.10,
        )
        assert factor_for_submission(0.8, 0.8, 120_000.0, reference) == 1.0
        cheaper = factor_for_submission(0.8, 0.8, 80_000.0, reference)
        dearer = factor_for_submission(0.8, 0.8, 180_000.0, reference)
        assert cheaper is not None and cheaper > 1.0
        assert dearer is not None and dearer < 1.0
        # Floors define reference membership, not adjustment eligibility: a
        # lower-quality expensive agent cannot sandbag below the floor to
        # escape the downside.
        below_floor = factor_for_submission(0.4, 0.3, 1_000_000.0, reference)
        above_floor = factor_for_submission(0.5, 0.4, 1_000_000.0, reference)
        assert below_floor == above_floor == 0.85
        assert 0.4 * below_floor < 0.5 * above_floor
        assert factor_for_submission(0.4, 0.3, 80_000.0, reference) == 1.0
        assert factor_for_submission(0.8, 0.8, None, reference) is None

        legacy_version = replace(reference, bench_version=8)
        assert factor_for_submission(0.8, 0.8, 80_000.0, legacy_version) is None


class TestUnboundedEfficiencyFactor:
    _KW = {"reference_cost": 100.0, "alpha": 0.25}


class TestEfficiencyBoardReads:
    async def test_historical_read_without_snapshot_cannot_borrow_current_rows(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        config = EfficiencyBonusConfig(enabled=True)
        latest = AsyncMock(return_value=None)
        assignments = AsyncMock(return_value={})
        monkeypatch.setattr("ditto.db.queries.efficiency.latest_snapshot", latest)
        monkeypatch.setattr("ditto.db.queries.efficiency.get_bonus_rows", assignments)
        agent_id = _uuid(1)

        view = await read_efficiency_board(
            object(),  # type: ignore[arg-type]
            config,
            bench_version=7,
            agent_ids=[agent_id],
            bench_versions={agent_id: 7},
            now=_T0,
            historical=True,
        )

        assert view is not None
        assert view.snapshot is None
        assert view.bonuses == {}
        assignments.assert_not_awaited()
