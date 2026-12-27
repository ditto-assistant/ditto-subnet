"""Unit tests for the validator worker sweep + KOTH+ATH weight computation."""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import hashlib
import json
import logging
import re
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import UUID, uuid4

import pytest

from ditto.api_models.agent_status import AgentStatus
from ditto.api_models.benchmark_progress import (
    MAX_BENCHMARK_CHECKS,
)
from ditto.api_models.inference import InferenceExchangeResponse, InferenceGrantOffer
from ditto.api_models.stack_health import (
    ValidatorComponentHealth,
    ValidatorStackHealth,
)
from ditto.api_models.system_health import DockerHealth, HostSpecs, SystemMetrics
from ditto.api_models.validator import (
    ArtifactResponse,
    ConfirmationDatasetPin,
    FailJobResponse,
    HarnessMemoryTelemetry,
    JobResponse,
    LedgerEntry,
    LedgerResponse,
    ScoreReport,
    SubmitScoreRequest,
    SubmitScoreResponse,
    V9BaseEvidence,
    ValidatorHeartbeatResponse,
)
from ditto.api_models.validator_capabilities import (
    InferenceCalibrationRoute,
    ScorerBenchmarkCapability,
    ScorerLivenessProbe,
    V7InferenceCalibration,
)
from ditto.chain import ChainError
from ditto.validator import worker as worker_mod
from ditto.validator.build_info import HEARTBEAT_PROTOCOL_VERSION
from ditto.validator.dittobench import (
    DittobenchProgressSnapshot,
    InferenceBrokerSession,
)
from ditto.validator.errors import (
    DittobenchError,
    PlatformError,
    PlatformHeartbeatRequiredError,
    PlatformInfrastructureError,
    PlatformRetryLaterError,
    PlatformTransientError,
    SandboxOomError,
    ValidatorInfrastructureError,
)
from ditto.validator.liveness import WATCHDOG_EXIT_CODE, LivenessWatchdog
from ditto.validator.onchain_seed import derive_seed
from ditto.validator.resource_gate import (
    DEFAULT_RESOURCE_CEILINGS,
    ResourceCeilings,
)
from ditto.validator.stack_health import fallback_stack_health
from ditto.validator.weights import (
    apply_miner_emission_cap,
    compute_weights,
    resolve_miner_emission_share,
)
from ditto.validator.worker import ValidatorWorker

_VALIDATOR_HOTKEY = "5CZq6MdanxF3j8ACp8oVtiaphTeyrA7QFPU92ke2jEFzK1mp"
_BURN_HOTKEY = "5Burn" + "x" * 43
_T0 = datetime(2026, 6, 8, 12, 0, 0, tzinfo=UTC)
_V9_CONTRACT_VECTOR = (
    Path(__file__).resolve().parents[3]
    / "services/dittobench-api/testdata/v9_base_contract_vectors.json"
)


def _compose_default_benchmark_capacity() -> int:
    """Read the shipped slot default out of docker-compose.yml.

    Deriving it here rather than restating it keeps the slot tests honest: the
    fleet runs the compose default, so a default that drifts away from the
    behaviour these tests assert is exactly the regression worth catching.
    """
    compose = Path(__file__).parents[3] / "docker-compose.yml"
    pattern = re.compile(
        r"VALIDATOR_BENCHMARK_CAPACITY:\s*\$\{VALIDATOR_BENCHMARK_CAPACITY:-(\d+)\}"
    )
    match = pattern.search(compose.read_text())
    assert match is not None, "compose must ship a VALIDATOR_BENCHMARK_CAPACITY default"
    return int(match.group(1))


_COMPOSE_DEFAULT_BENCHMARK_CAPACITY = _compose_default_benchmark_capacity()


class _ImmediateHeartbeatClock:
    """Advance requested sleeps immediately so worker tests stay deterministic."""

    def __init__(self) -> None:
        self.now = 1_000_000.25

    def time(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.now += seconds
        await asyncio.sleep(0)


class _ControlledHeartbeatClock(worker_mod._HeartbeatClock):
    """Hold the coalesced flush until a test advances the wall clock."""

    def __init__(self) -> None:
        self.now = 1_000_000.25
        self.sleep_started = asyncio.Event()
        self._release_sleep = asyncio.Event()

    def time(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        target = self.now + seconds
        self.sleep_started.set()
        await self._release_sleep.wait()
        self.now = max(self.now, target)

    def advance_to_next_second(self) -> None:
        self.now = int(self.now) + 1.25
        self._release_sleep.set()


@pytest.fixture(autouse=True)
def _fast_heartbeat_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(worker_mod, "_new_heartbeat_clock", _ImmediateHeartbeatClock)


def _entry(
    miner: str,
    composite: float,
    *,
    first_seen: datetime = _T0,
    agent_id: UUID | None = None,
    n: int = 128,
    bench_version: int | None = None,
    composite_stderr: float | None = None,
    confirmation_composites: list[float] | None = None,
    confirmation_seeds: list[int] | None = None,
) -> LedgerEntry:
    return LedgerEntry(
        miner_hotkey=miner,
        agent_id=agent_id or uuid4(),
        composite=composite,
        n=n,
        first_seen=first_seen,
        sha256="ab" * 32,
        size_bytes=524288,
        run_id="run_1",
        seed=1,
        validator_hotkey=_VALIDATOR_HOTKEY,
        bench_version=bench_version,
        composite_stderr=composite_stderr,
        confirmation_composites=confirmation_composites,
        confirmation_seeds=confirmation_seeds,
        signature="ab" * 64,
        score_proofs=[],
        status=AgentStatus.SCORED,
    )


# Mixed value types (float margin, int tail_size, tuple shares), so type as Any
# to unpack cleanly into compute_weights' parameters under `mypy ditto/`.
_KOTH: dict[str, Any] = {
    "margin": 0.01,
    "tail_size": 4,
    "rank_shares": (0.65, 0.14, 0.10, 0.07, 0.04),
}


class TestComputeWeights:
    def test_exact_tie_with_champion_pools_every_occupied_slot(self) -> None:
        entries = [
            _entry(f"m{index}", 0.997012, first_seen=_T0 + timedelta(minutes=index))
            for index in range(5)
        ]

        assert compute_weights(entries, **_KOTH, tie_pooling=True) == pytest.approx(
            {f"m{index}": 0.20 for index in range(5)}
        )

    def test_shared_seed_statistical_tie_pools_non_exact_scores(self) -> None:
        entries = [
            _entry(
                "champ",
                0.900,
                first_seen=_T0,
                confirmation_seeds=[1, 2, 3],
                confirmation_composites=[0.88, 0.90, 0.92],
            ),
            _entry(
                "challenger",
                0.905,
                first_seen=_T0 + timedelta(minutes=1),
                confirmation_seeds=[1, 2, 3],
                confirmation_composites=[0.89, 0.895, 0.93],
            ),
        ]

        weights = compute_weights(entries, **_KOTH, dethrone_z=1.64, tie_pooling=True)

        assert weights == pytest.approx({"champ": 0.395, "challenger": 0.395})

    def test_duplicate_hotkey_cannot_claim_multiple_tail_slots(self) -> None:
        entries = [
            _entry("champ", 0.90, first_seen=_T0),
            _entry("same", 0.80, first_seen=_T0 + timedelta(minutes=1)),
            _entry("same", 0.79, first_seen=_T0 + timedelta(minutes=2)),
            _entry("next", 0.70, first_seen=_T0 + timedelta(minutes=3)),
        ]

        assert compute_weights(entries, **_KOTH, tie_pooling=True) == pytest.approx(
            {"champ": 0.65, "same": 0.14, "next": 0.10}
        )

    @pytest.mark.parametrize(
        "rank_shares",
        [
            (),
            (0.65,),
            (0.65, 0.14, 0.10, 0.07, 0.0),
            (0.65, 0.14, float("nan"), 0.07, 0.04),
            (0.65, 0.14, 0.10, 0.07, 0.03),
        ],
    )
    def test_rejects_invalid_rank_distribution(
        self, rank_shares: tuple[float, ...]
    ) -> None:
        with pytest.raises(ValueError):
            compute_weights(
                [_entry("champ", 0.9)],
                margin=0.01,
                tail_size=4,
                rank_shares=rank_shares,
            )


class TestMinerEmissionCap:
    def test_a_residual_still_requires_the_burn_hotkey(self) -> None:
        with pytest.raises(ValueError, match="burn_hotkey must be non-empty"):
            apply_miner_emission_cap({"champ": 1.0}, miner_share=0.6, burn_hotkey="")


class TestPlatformBurnShare:
    """The burn is operator policy on the ledger, with the constant as fallback."""

    @pytest.mark.parametrize(
        "burn_share",
        [None, "0.5", float("nan"), float("inf"), -0.1, 1.5, True],
        ids=["none", "string", "nan", "inf", "negative", "over-one", "bool"],
    )
    def test_anything_that_is_not_a_share_falls_back(self, burn_share: object) -> None:
        """A truncated or malformed ledger must degrade to the shipped behaviour,
        never to an arbitrary split. Constructed by hand rather than through the
        model because the model would already have rejected these."""
        malformed = cast("LedgerResponse", SimpleNamespace(burn_share=burn_share))
        assert resolve_miner_emission_share(malformed, default_share=1.0) == 1.0


class TestWeightFoldUsesPlatformBurn:
    async def _submitted_weights(self, ledger: LedgerResponse) -> dict[str, float]:
        platform = MagicMock()
        platform.get_ledger = AsyncMock(return_value=ledger)
        worker = ValidatorWorker(
            config=_config(),
            platform=platform,
            dittobench=MagicMock(),
            chain=MagicMock(),
            keypair=MagicMock(sign=MagicMock(return_value=b"\x01" * 64)),
        )
        worker._registered_ledger_entries = AsyncMock(  # type: ignore[method-assign]
            return_value=list(ledger.entries)
        )
        worker._validator_permitted = AsyncMock(  # type: ignore[method-assign]
            return_value=True
        )
        worker._stake_sufficient = AsyncMock(return_value=True)  # type: ignore[method-assign]
        worker._log_commit_reveal_mode = AsyncMock()  # type: ignore[method-assign]
        worker._put_weights_with_retry = AsyncMock(  # type: ignore[method-assign]
            return_value=True
        )
        outcome = await worker._update_weights()
        assert outcome.submitted
        return outcome.weights

    async def test_v9_only_enforce_ledger_preserves_existing_weights(self) -> None:
        v9 = _entry("5V9" + "x" * 44, 0.99, bench_version=9)
        platform = MagicMock()
        platform.get_ledger = AsyncMock(
            return_value=LedgerResponse(
                entries=[v9], count=1, v9_confirmation_mode="enforce"
            )
        )
        worker = ValidatorWorker(
            config=_config(),
            platform=platform,
            dittobench=MagicMock(),
            chain=MagicMock(),
            keypair=MagicMock(sign=MagicMock(return_value=b"\x01" * 64)),
        )
        worker._registered_ledger_entries = AsyncMock()  # type: ignore[method-assign]
        worker._put_weights_with_retry = AsyncMock()  # type: ignore[method-assign]

        outcome = await worker._update_weights()

        assert not outcome.submitted
        assert outcome.weights == {}
        assert outcome.leaderboard == [(v9.miner_hotkey, v9.composite)]
        worker._registered_ledger_entries.assert_not_awaited()  # type: ignore[attr-defined]
        worker._put_weights_with_retry.assert_not_awaited()  # type: ignore[attr-defined]


def _job(
    miner_hotkey: str,
    *,
    slot_id: str = "slot-0",
    sha256: str = "ab" * 32,
    dataset_sha256: str | None = "cd" * 32,
    deadline: datetime | None = None,
) -> JobResponse:
    return JobResponse(
        agent_id=uuid4(),
        miner_hotkey=miner_hotkey,
        sha256=sha256,
        deadline=deadline or datetime.now(UTC) + timedelta(hours=1),
        slot_id=slot_id,
        seed=12345,
        dataset_sha256=dataset_sha256,
        run_size="full",
        bench_version=8,
        minimum_screening_policy_version=9,
        requires_screened_image=True,
    )


def _report(run_id: str, composite: float) -> ScoreReport:
    return ScoreReport(
        run_id=run_id,
        seed=1,
        composite=composite,
        tool_mean=composite,
        memory_mean=composite,
        median_ms=500,
        n=30,
        generated_at=datetime.now(UTC),
        per_case=[],
        structural_fingerprint=None,
        details=None,
        bench_version=8,
    )


def _v9_report() -> ScoreReport:
    vector = json.loads(_V9_CONTRACT_VECTOR.read_text())["vectors"][0]
    evidence = V9BaseEvidence.model_validate(vector["details"])
    return ScoreReport(
        run_id=evidence.run_id,
        bench_version=9,
        base_evidence_sha256=evidence.digest_hex(),
        seed=42,
        composite=evidence.effective_composite_micros / 1_000_000,
        tool_mean=0.9,
        memory_mean=0.75,
        median_ms=800,
        n=12,
        composite_stderr=evidence.effective_stderr_micros / 1_000_000,
        generated_at=datetime.now(UTC),
        per_case=[],
        structural_fingerprint=None,
        details={
            "bench_version": 9,
            "dataset_sha256": evidence.dataset_sha256,
            "transcript_sha256": evidence.transcript_sha256,
            "v9_base": evidence.model_dump(mode="json"),
        },
    )


def _confirmation_pins(
    agent_id: UUID, *, bench_version: int = 8, count: int = 3
) -> list[ConfirmationDatasetPin]:
    return [
        ConfirmationDatasetPin(
            seed=seed,
            dataset_sha256=hashlib.sha256(str(seed).encode()).hexdigest(),
            run_size="full",
        )
        for seed in worker_mod.confirmation_seeds(
            [str(agent_id)], version=bench_version, count=count
        )
    ]


def _slot_routed_job(job: JobResponse) -> AsyncMock:
    async def request(*, slot_id: str) -> JobResponse | None:
        return job if slot_id == job.slot_id else None

    return AsyncMock(side_effect=request)


def _config() -> MagicMock:
    cfg = MagicMock()
    cfg.validator_hotkey = _VALIDATOR_HOTKEY
    cfg.netuid = 3
    cfg.koth_margin = 0.01
    cfg.koth_tail_size = 4
    cfg.koth_rank_shares = (0.65, 0.14, 0.10, 0.07, 0.04)
    cfg.koth_dethrone_z = 1.64
    cfg.koth_confirmation_seeds = 3
    cfg.crn_block_binding_posture = "observe"
    cfg.top5_max_confirmation_seeds = 15
    cfg.top5_catch_up_rate = 2
    cfg.top5_max_cohort_size = 25
    cfg.miner_emission_share = 1.0
    cfg.burn_hotkey = _BURN_HOTKEY
    cfg.track_shares_bps = {"memory": 10000, "coding": 0, "router": 0}
    cfg.router_track_state = "shadow"
    cfg.router_weight_eligible = False
    cfg.router_rank_shares = (0.65, 0.14, 0.10, 0.07, 0.04)
    cfg.generator_track_state = "shadow"
    cfg.generator_weight_eligible = False
    cfg.generator_rank_shares = (0.40, 0.25, 0.15, 0.12, 0.08)
    cfg.model_context_track_state = "shadow"
    cfg.model_context_weight_eligible = False
    cfg.model_context_rank_shares = (0.50, 0.20, 0.13, 0.10, 0.07)
    cfg.model_training_track_state = "shadow"
    cfg.model_training_weight_eligible = False
    cfg.model_training_rank_shares = (0.50, 0.20, 0.13, 0.10, 0.07)
    cfg.min_stake_tao = 0.0
    cfg.sweep_seconds = 120
    cfg.epoch_seconds = 3600
    cfg.queue_limit = 16
    cfg.dittobench_mock = True
    return cfg


def _platform_with_ledger(
    *,
    jobs: list[JobResponse],
    ledger: list[LedgerEntry],
    active_bench_version: int | None = 8,
) -> MagicMock:
    platform = MagicMock()
    platform.submit_heartbeat = AsyncMock(
        return_value=ValidatorHeartbeatResponse(
            accepted=True, seen_at=datetime.now(UTC)
        )
    )
    # Ticket poll: hand out one ticket per job, then 204 (None) to end the sweep.
    platform.request_job = AsyncMock(side_effect=[*jobs, None])
    platform.request_top5_confirmation_job = AsyncMock(
        side_effect=PlatformError("top-five lane unavailable")
    )
    platform.submit_top5_confirmation_score = AsyncMock()
    platform.get_ledger = AsyncMock(
        return_value=LedgerResponse(
            entries=ledger,
            active_bench_version=active_bench_version,
            count=len(ledger),
        )
    )
    platform.get_artifact = AsyncMock(
        return_value=ArtifactResponse(
            agent_id=uuid4(),
            sha256="ab" * 32,
            download_url="https://signed.example/x.tar.gz?sig=1",
            expires_at=datetime.now(UTC),
            screened_image_url="https://signed.example/x-image.tar?sig=1",
            screened_image_sha256="12" * 32,
            screened_image_size_bytes=123,
            screened_image_id="sha256:" + "34" * 32,
            screened_image_ref=(
                "ditto-screen/550e8400-e29b-41d4-a716-446655440000:latest"
            ),
            bench_version=8,
            screening_policy_version=9,
        )
    )
    platform.submit_score = AsyncMock(
        return_value=SubmitScoreResponse(
            agent_id=uuid4(), status=AgentStatus.SCORED, accepted=True
        )
    )
    platform.report_ticket_failed = AsyncMock(
        return_value=FailJobResponse(agent_id=uuid4(), reopened=True)
    )
    return platform


class TestTop5ConfirmationLane:
    async def test_single_seed_v9_preserves_stderr_for_submission(self) -> None:
        report = _v9_report()
        assert report.details is not None
        evidence = V9BaseEvidence.model_validate(report.details["v9_base"])
        worker = ValidatorWorker(
            config=_config(),
            platform=MagicMock(),
            dittobench=MagicMock(),
            chain=MagicMock(),
            keypair=MagicMock(sign=MagicMock(return_value=b"\x01" * 64)),
        )
        worker._evaluate = AsyncMock(return_value=report)  # type: ignore[method-assign]

        folded = await worker._evaluate_confirmation_report(
            uuid4(),
            "ab" * 32,
            datasets=[
                ConfirmationDatasetPin(
                    seed=report.seed,
                    dataset_sha256=evidence.dataset_sha256,
                    run_size="full",
                )
            ],
            bench_version=9,
        )

        assert folded is not None
        assert folded.confirmation_seeds == [report.seed]
        assert folded.confirmation_composites == [report.composite]
        assert folded.composite_stderr == report.composite_stderr
        payload = SubmitScoreRequest(
            validator_hotkey=_VALIDATOR_HOTKEY,
            signature="ab" * 64,
            report=folded,
        )
        assert payload.report.composite_stderr == report.composite_stderr

    async def test_v8_confirmation_reuses_one_ticket_bound_inference_session(
        self,
    ) -> None:
        entry = _entry("5MinerA" + "x" * 41, 0.9).model_copy(
            update={"bench_version": 8}
        )
        deadline = datetime.now(UTC) + timedelta(hours=3)
        grant_id = uuid4()
        offer = InferenceGrantOffer(
            grant_id=grant_id,
            exchange_url="https://platform.example/exchange",
            proxy_url="https://platform.example/inference",
            allowed_models=["openai/gpt-oss-20b"],
            request_budget=1203,
            token_budget=3_000_000,
            expires_at=deadline,
            provider="amazon-bedrock",
            profile_revision="openrouter-amazon-bedrock-gpt-oss-20b-v1",
        )
        job = _job(entry.miner_hotkey, deadline=deadline).model_copy(
            update={
                "agent_id": entry.agent_id,
                "bench_version": 8,
                "inference": offer,
                "confirmation_datasets": [
                    ConfirmationDatasetPin(
                        seed=seed,
                        dataset_sha256=hashlib.sha256(str(seed).encode()).hexdigest(),
                        run_size="full",
                    )
                    for seed in worker_mod.confirmation_seeds(
                        [str(entry.agent_id)], version=8, count=1
                    )
                ],
            }
        )
        platform = _platform_with_ledger(jobs=[], ledger=[entry])
        platform.request_top5_confirmation_job = _slot_routed_job(job)
        dittobench = MagicMock()
        dittobench.cancel_inference_session = AsyncMock()
        worker = ValidatorWorker(
            config=_config(),
            platform=platform,
            dittobench=dittobench,
            chain=MagicMock(),
            keypair=MagicMock(sign=MagicMock(return_value=b"\x01" * 64)),
        )
        broker = InferenceBrokerSession(
            session_id="top5-session",
            activation_secret="activation",
            broker_public_key="a" * 43,
        )
        worker._activate_ticket_inference = AsyncMock(  # type: ignore[method-assign]
            return_value=broker
        )

        async def evaluate(
            _agent_id: UUID, _sha256: str, *, seed: int, **kwargs: object
        ) -> ScoreReport:
            assert kwargs["inference_session_id"] == "top5-session"
            assert kwargs["inference_grant_id"] == grant_id
            assert kwargs["inference_slot_id"] == job.slot_id
            assert kwargs["inference_ticket_deadline"] == deadline
            assert (
                kwargs["dataset_sha256"]
                == hashlib.sha256(str(seed).encode()).hexdigest()
            )
            assert kwargs["run_size"] == "full"
            assert kwargs["progress_callback"] == worker._on_dittobench_progress
            return _report(str(seed), 0.8).model_copy(
                update={"seed": seed, "bench_version": 8}
            )

        worker._evaluate = AsyncMock(side_effect=evaluate)  # type: ignore[method-assign]
        await worker._run_top5_confirmation_lane()

        worker._activate_ticket_inference.assert_awaited_once_with(job)
        assert worker._evaluate.await_count == 1
        dittobench.cancel_inference_session.assert_awaited_once_with("top5-session")
        platform.submit_top5_confirmation_score.assert_awaited_once()

    async def test_v8_rejects_unpinned_confirmation_lease_before_scoring(
        self,
    ) -> None:
        entry = _entry("5MinerA" + "x" * 41, 0.9).model_copy(
            update={"bench_version": 8}
        )
        job = _job(entry.miner_hotkey).model_copy(
            update={"agent_id": entry.agent_id, "bench_version": 8}
        )
        platform = _platform_with_ledger(jobs=[], ledger=[entry])
        platform.request_top5_confirmation_job = _slot_routed_job(job)
        worker = ValidatorWorker(
            config=_config(),
            platform=platform,
            dittobench=MagicMock(),
            chain=MagicMock(),
            keypair=MagicMock(sign=MagicMock(return_value=b"\x01" * 64)),
        )
        worker._evaluate = AsyncMock()  # type: ignore[method-assign]

        await worker._run_top5_confirmation_lane()

        worker._evaluate.assert_not_awaited()
        platform.report_ticket_failed.assert_awaited_once()
        handed_job, reason, _ = platform.report_ticket_failed.await_args.args
        assert (handed_job, reason) == (job, "infrastructure")
        platform.submit_top5_confirmation_score.assert_not_awaited()

    async def test_infrastructure_seed_failure_preserves_code_and_retires_slot(
        self,
    ) -> None:
        entry = _entry("5MinerA" + "x" * 41, 0.9).model_copy(
            update={"bench_version": 9}
        )
        job = _job(entry.miner_hotkey, slot_id="slot-1").model_copy(
            update={
                "agent_id": entry.agent_id,
                "bench_version": 9,
                "confirmation_datasets": _confirmation_pins(
                    entry.agent_id, bench_version=9, count=1
                ),
                "deadline": datetime.now(UTC) + timedelta(hours=3),
            }
        )
        platform = _platform_with_ledger(
            jobs=[], ledger=[entry], active_bench_version=9
        )
        platform.request_top5_confirmation_job = _slot_routed_job(job)
        config = _config()
        config.benchmark_capacity = 2
        worker = ValidatorWorker(
            config=config,
            platform=platform,
            dittobench=MagicMock(),
            chain=MagicMock(),
            keypair=MagicMock(sign=MagicMock(return_value=b"\x01" * 64)),
        )
        worker._evaluate = AsyncMock(  # type: ignore[method-assign]
            side_effect=ValidatorInfrastructureError(
                "relay failed after a healthy provider probe",
                code="model_relay_unavailable",
            )
        )

        await worker._run_top5_confirmation_lane()

        platform.report_ticket_failed.assert_awaited_once_with(
            job, "infrastructure", "model_relay_unavailable", container_log_tail=None
        )
        assert "slot-1" not in worker._healthy_slots
        platform.submit_top5_confirmation_score.assert_not_awaited()

    async def test_agent_seed_failure_remains_a_scoring_error(self) -> None:
        entry = _entry("5MinerA" + "x" * 41, 0.9).model_copy(
            update={"bench_version": 9}
        )
        job = _job(entry.miner_hotkey).model_copy(
            update={
                "agent_id": entry.agent_id,
                "bench_version": 9,
                "confirmation_datasets": _confirmation_pins(
                    entry.agent_id, bench_version=9, count=1
                ),
                "deadline": datetime.now(UTC) + timedelta(hours=3),
            }
        )
        platform = _platform_with_ledger(
            jobs=[], ledger=[entry], active_bench_version=9
        )
        platform.request_top5_confirmation_job = _slot_routed_job(job)
        worker = ValidatorWorker(
            config=_config(),
            platform=platform,
            dittobench=MagicMock(),
            chain=MagicMock(),
            keypair=MagicMock(sign=MagicMock(return_value=b"\x01" * 64)),
        )
        worker._evaluate = AsyncMock(  # type: ignore[method-assign]
            side_effect=DittobenchError("harness returned invalid evidence")
        )

        await worker._run_top5_confirmation_lane()

        platform.report_ticket_failed.assert_awaited_once_with(
            job,
            "scoring_error",
            "DittobenchError: harness returned invalid evidence",
            container_log_tail=None,
        )
        platform.submit_top5_confirmation_score.assert_not_awaited()


class TestTop5ConfirmationLaneSlotBinding:
    """The retest must report against the slot the platform actually leased.

    The lane runs in the sweep body, outside the per-slot context ``run_slot``
    installs, so every state write used to resolve to the default ``slot-0``
    while the platform issued the lease against ``job.slot_id``. The platform
    drops slot progress that does not match a live ticket on that exact slot,
    so a healthy retest on any slot but ``slot-0`` reported nothing at all and
    read as frozen for its whole lease.
    """

    @staticmethod
    def _lane_worker(platform: MagicMock, *, capacity: int) -> ValidatorWorker:
        config = _config()
        config.benchmark_capacity = capacity
        return ValidatorWorker(
            config=config,
            platform=platform,
            dittobench=MagicMock(),
            chain=MagicMock(),
            keypair=MagicMock(sign=MagicMock(return_value=b"\x01" * 64)),
        )

    async def test_progress_lands_on_the_leased_slot_not_slot_zero(self) -> None:
        entry = _entry("5MinerA" + "x" * 41, 0.9).model_copy(
            update={"bench_version": 8}
        )
        job = _job(entry.miner_hotkey, slot_id="slot-1").model_copy(
            update={
                "agent_id": entry.agent_id,
                "bench_version": 8,
                "confirmation_datasets": _confirmation_pins(entry.agent_id),
                "deadline": datetime.now(UTC) + timedelta(hours=3),
            }
        )
        platform = _platform_with_ledger(jobs=[], ledger=[entry])
        platform.request_top5_confirmation_job = _slot_routed_job(job)
        worker = self._lane_worker(platform, capacity=2)
        observed: list[tuple[str, UUID | None]] = []

        async def evaluate(
            _agent_id: UUID, _sha256: str, *, seed: int, **kwargs: object
        ) -> ScoreReport:
            # Drive the scorer's own progress callback so this covers the
            # published-progress path, not just the initial claim.
            callback = kwargs["progress_callback"]
            assert callable(callback)
            await callback(
                DittobenchProgressSnapshot(
                    stage="running_benchmark",
                    completed=7,
                    total=30,
                    run_token="abcdef01",
                )
            )
            observed.extend(
                (slot_id, slot.active_agent_id)
                for slot_id, slot in worker._slots.items()
            )
            return _report(str(seed), 0.8).model_copy(
                update={"seed": seed, "bench_version": 8}
            )

        worker._evaluate = AsyncMock(side_effect=evaluate)  # type: ignore[method-assign]
        await worker._run_top5_confirmation_lane()

        # The leased slot owns the run; the default slot is never touched.
        assert ("slot-1", entry.agent_id) in observed
        assert ("slot-0", None) in observed

        # ...and that is what the platform actually receives. A slot_id the
        # platform cannot match to a live ticket is dropped at ingest, which is
        # precisely how a running retest went out as "nothing active".
        reported = [
            slot
            for call in platform.submit_heartbeat.await_args_list
            if call.args[0].benchmark_capacity is not None
            for slot in call.args[0].benchmark_capacity.active
        ]
        assert reported, "the retest published no capacity at all"
        assert {slot.slot_id for slot in reported} == {"slot-1"}
        assert {slot.agent_id for slot in reported} == {entry.agent_id}
        running = [
            slot for slot in reported if slot.progress.stage == "running_benchmark"
        ]
        assert running and running[-1].progress.completed == 7

        # The slot is released once the lease is done, so it is reusable.
        assert worker._slots["slot-1"].active_agent_id is None
        platform.submit_top5_confirmation_score.assert_awaited_once()

    async def test_lease_for_an_unserved_slot_is_handed_back(self) -> None:
        # A slot this validator does not serve must not raise KeyError out of
        # the lane and abort the sweep; hand the lease back like the canonical
        # path does on a slot mismatch.
        entry = _entry("5MinerA" + "x" * 41, 0.9).model_copy(
            update={"bench_version": 8}
        )
        job = _job(entry.miner_hotkey, slot_id="slot-3").model_copy(
            update={"agent_id": entry.agent_id, "bench_version": 8}
        )
        platform = _platform_with_ledger(jobs=[], ledger=[entry])
        platform.request_top5_confirmation_job = AsyncMock(side_effect=[job, None])
        worker = self._lane_worker(platform, capacity=2)
        worker._evaluate = AsyncMock()  # type: ignore[method-assign]

        await worker._run_top5_confirmation_lane()

        worker._evaluate.assert_not_awaited()
        platform.report_ticket_failed.assert_awaited_once()
        handed_job, reason, _ = platform.report_ticket_failed.await_args.args
        assert (handed_job, reason) == (job, "infrastructure")
        platform.submit_top5_confirmation_score.assert_not_awaited()

    async def test_slot_is_released_when_the_lease_names_another_agent(self) -> None:
        # The claim is made from job.agent_id but release used to be gated on
        # entry.agent_id. A divergence left the slot occupied for the rest of
        # the lease with no operator signal and no way to revoke it.
        entry = _entry("5MinerA" + "x" * 41, 0.9).model_copy(
            update={"bench_version": 1}
        )
        job = _job(entry.miner_hotkey, slot_id="slot-1").model_copy(
            update={
                "agent_id": uuid4(),
                "bench_version": 1,
                "deadline": datetime.now(UTC) + timedelta(hours=3),
            }
        )
        platform = _platform_with_ledger(jobs=[], ledger=[entry])
        platform.request_top5_confirmation_job = _slot_routed_job(job)
        worker = self._lane_worker(platform, capacity=2)

        async def evaluate(
            _agent_id: UUID, _sha256: str, *, seed: int, **_: object
        ) -> ScoreReport:
            return _report(str(seed), 0.8).model_copy(
                update={"seed": seed, "bench_version": 1}
            )

        worker._evaluate = AsyncMock(side_effect=evaluate)  # type: ignore[method-assign]
        await worker._run_top5_confirmation_lane()

        # No slot may be left holding the lease -- not the leased one, and not
        # the default one the claim used to land on.
        assert all(slot.active_agent_id is None for slot in worker._slots.values())
        assert all(slot.progress is None for slot in worker._slots.values())


class TestRunOnce:
    async def test_allocator_busy_retries_the_slot_without_electing_other_lanes(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A busy dispatch fence never read the queue, so it is not an empty one.

        The slot retries on its own backoff; the retest lane is dispatched only
        once a poll actually comes back empty.
        """
        from ditto.validator import platform as platform_mod

        events: list[str] = []
        reasons = ["allocator_busy", "allocator_busy", None]

        async def request_job(*, slot_id: str) -> JobResponse | None:  # noqa: ARG001
            reason = reasons.pop(0) if reasons else None
            platform_mod._JOB_DECLINE_REASON.set(reason)
            events.append(f"poll:{reason}")
            return None

        platform = _platform_with_ledger(jobs=[], ledger=[])
        platform.request_job = AsyncMock(side_effect=request_job)
        worker = ValidatorWorker(
            config=_config(),
            platform=platform,
            dittobench=MagicMock(),
            chain=MagicMock(),
            keypair=MagicMock(sign=MagicMock(return_value=b"\x01" * 64)),
        )
        monkeypatch.setattr(worker_mod, "_ALLOCATOR_BUSY_BACKOFF_BASE_SECONDS", 0.001)
        backoffs: list[float] = []
        real_backoff = worker_mod._allocator_busy_backoff_seconds

        def record_backoff(streak: int) -> float:
            delay = real_backoff(streak)
            backoffs.append(delay)
            return delay

        monkeypatch.setattr(
            worker_mod, "_allocator_busy_backoff_seconds", record_backoff
        )

        async def run_retests(**_kwargs: object) -> bool:
            events.append("retest")
            return False

        monkeypatch.setattr(worker, "_run_top5_confirmation_lane", run_retests)

        await asyncio.wait_for(worker.run_once(set_weights=False), timeout=5)

        assert events[:4] == [
            "poll:allocator_busy",
            "poll:allocator_busy",
            "poll:None",
            "retest",
        ]
        # Exponential: the second busy in a row may wait up to twice the first.
        assert len(backoffs) == 2
        assert 0.0005 <= backoffs[0] <= 0.001
        assert 0.001 <= backoffs[1] <= 0.002

    async def test_empty_round_lane_does_not_wake_idle_siblings_into_a_storm(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The live 288k-allocator_busy shape: one lease, idle siblings, rounds on.

        Each empty round poll used to set the shared wake event, so every
        waiting sibling re-polled at once, one of them became the next round
        dispatcher, and the loop ran as fast as the round endpoint answered.
        """
        repoll = 0.2
        polls: list[str] = []
        round_polls = 0
        started = asyncio.Event()
        release = asyncio.Event()

        async def request_job(*, slot_id: str) -> JobResponse | None:
            polls.append(slot_id)
            if slot_id == "slot-0" and not started.is_set():
                return _job("5MinerA" + "x" * 41, slot_id=slot_id)
            return None

        platform = _platform_with_ledger(jobs=[], ledger=[])
        platform.request_job = AsyncMock(side_effect=request_job)
        config = _config()
        config.benchmark_capacity = 4
        dittobench = MagicMock()
        dittobench.full_run_capacity = 4
        worker = ValidatorWorker(
            config=config,
            platform=platform,
            dittobench=dittobench,
            chain=MagicMock(),
            keypair=MagicMock(sign=MagicMock(return_value=b"\x01" * 64)),
        )
        worker._scorer_runs_generator_rounds = True
        monkeypatch.setattr(worker, "_report_heartbeat", AsyncMock())
        monkeypatch.setattr(worker_mod, "_IDLE_SLOT_REPOLL_SECONDS", repoll)

        async def score(_job: JobResponse) -> ScoreReport:
            started.set()
            await release.wait()
            return _report("run-slot-0", 0.7)

        async def run_retests(**_kwargs: object) -> bool:
            return False

        async def run_round(**_kwargs: object) -> bool:
            nonlocal round_polls
            round_polls += 1
            await asyncio.sleep(0)
            return False

        monkeypatch.setattr(worker, "_score_job", score)
        monkeypatch.setattr(worker, "_run_top5_confirmation_lane", run_retests)
        monkeypatch.setattr(worker, "_run_generator_round_lane", run_round)

        sweep = asyncio.create_task(worker.run_once(set_weights=False))
        await asyncio.wait_for(started.wait(), timeout=2)
        polls.clear()
        round_polls = 0
        window = 1.0
        await asyncio.sleep(window)
        idle_polls = len(polls)
        observed_round_polls = round_polls
        release.set()
        await asyncio.wait_for(sweep, timeout=5)

        # Three idle slots at a 0.2s (+/-25%) repoll: about 15 polls a second.
        # The storm was hundreds.
        assert idle_polls <= 3 * (window / (repoll * 0.75)) + 3, idle_polls
        # The round lane is asked at most once per repoll interval host-wide.
        assert observed_round_polls <= window / repoll + 1, observed_round_polls

    async def test_round_work_is_requested_while_a_retest_holds_a_slot(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Retests must not starve generator rounds.

        Continual retests used to gate the round lane: rounds were asked for
        only when the retest dispatch claimed nothing, so a steady stream of
        retests left every spare slot idle. Round work now has its own
        dispatcher on another idle slot.
        """
        platform = _platform_with_ledger(jobs=[], ledger=[])
        platform.request_job = AsyncMock(return_value=None)
        config = _config()
        config.benchmark_capacity = 2
        dittobench = MagicMock()
        dittobench.full_run_capacity = 2
        worker = ValidatorWorker(
            config=config,
            platform=platform,
            dittobench=dittobench,
            chain=MagicMock(),
            keypair=MagicMock(sign=MagicMock(return_value=b"\x01" * 64)),
        )
        # The sweep's heartbeat re-probes the scorer; keep it advertising the
        # generator-round mode this host is testing.
        worker._scorer_runs_generator_rounds = True
        monkeypatch.setattr(worker, "_report_heartbeat", AsyncMock())
        monkeypatch.setattr(
            worker_mod, "_IDLE_SLOT_REPOLL_SECONDS", 0.01, raising=False
        )
        retest_started = asyncio.Event()
        release_retest = asyncio.Event()
        round_requested = asyncio.Event()

        async def run_retests(**_kwargs: object) -> bool:
            retest_started.set()
            await release_retest.wait()
            return True

        async def run_round(**_kwargs: object) -> bool:
            # Only a request made while the retest still holds its slot counts.
            if not release_retest.is_set():
                round_requested.set()
            return False

        monkeypatch.setattr(worker, "_run_top5_confirmation_lane", run_retests)
        monkeypatch.setattr(worker, "_run_generator_round_lane", run_round)

        sweep = asyncio.create_task(worker.run_once(set_weights=False))
        await asyncio.wait_for(retest_started.wait(), timeout=2)
        await asyncio.wait_for(round_requested.wait(), timeout=2)
        release_retest.set()
        await asyncio.wait_for(sweep, timeout=5)

    async def test_drain_ack_waits_for_same_lease_monotonic_submission(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        job = _job("5MinerA" + "x" * 41)
        platform = _platform_with_ledger(jobs=[job], ledger=[])
        drain = asyncio.Event()
        submit_started = asyncio.Event()
        allow_submit = asyncio.Event()
        events: list[tuple[str, str]] = []

        async def score_and_request_drain(**_: object) -> ScoreReport:
            drain.set()
            return _report("run", 0.9)

        async def blocked_submit(
            *_args: object, **_kwargs: object
        ) -> SubmitScoreResponse:
            events.append(("submit", "started"))
            submit_started.set()
            await allow_submit.wait()
            events.append(("submit", "finished"))
            return SubmitScoreResponse(
                agent_id=job.agent_id,
                status=AgentStatus.SCORED,
                accepted=True,
            )

        platform.submit_score = AsyncMock(side_effect=blocked_submit)
        config = _config()
        config.sweep_seconds = 120
        chain = MagicMock()
        chain.get_weights_rate_limit = AsyncMock(return_value=None)
        chain.get_last_update_block = AsyncMock(return_value=None)
        chain.get_latest_block = AsyncMock()
        chain.put_weights = AsyncMock()
        worker = ValidatorWorker(
            config=config,
            platform=platform,
            dittobench=MagicMock(
                score_tarball=AsyncMock(side_effect=score_and_request_drain)
            ),
            chain=chain,
            keypair=MagicMock(sign=MagicMock(return_value=b"\x01" * 64)),
        )

        def capture_state(state: str, **_: object) -> None:
            events.append(("state", state))

        monkeypatch.setattr(worker_mod, "write_update_state", capture_state)
        stop = asyncio.Event()
        task = asyncio.create_task(worker.run_forever(stop, drain_requested=drain))

        await asyncio.wait_for(submit_started.wait(), timeout=1)
        assert ("state", "drained") not in events
        assert platform.request_job.await_count == 1

        running = [
            call.args[0]
            for call in platform.submit_heartbeat.await_args_list
            if call.args[0].state == "running_benchmark"
        ]
        progresses = [heartbeat.benchmark_progress for heartbeat in running]
        stages = [progress.stage for progress in progresses if progress is not None]
        assert stages[0] == "preparing"
        assert stages[-2:] == ["finalizing", "submitting_result"]
        assert stages == sorted(
            stages, key=worker_mod._PROGRESS_STAGE_ORDER.__getitem__
        )
        assert all(
            progress.ticket_deadline == job.deadline
            for progress in progresses
            if progress is not None
        )

        allow_submit.set()
        for _ in range(100):
            if ("state", "drained") in events:
                break
            await asyncio.sleep(0.001)
        assert ("state", "drained") in events
        assert events.index(("submit", "finished")) < events.index(("state", "drained"))
        platform.submit_score.assert_awaited_once()
        assert platform.request_job.await_count == 1

        drain.clear()
        for _ in range(100):
            resumed = ("state", "ready") in events[
                events.index(("state", "drained")) + 1 :
            ]
            if resumed and chain.put_weights.await_count:
                break
            await asyncio.sleep(0.001)
        assert chain.put_weights.await_count == 1
        stop.set()
        await asyncio.wait_for(task, timeout=1)
        assert ("state", "ready") in events[events.index(("state", "drained")) + 1 :]

    async def test_drain_blocked_by_unresolved_handback_keeps_heartbeating(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Regression for the 2026-10-29 5HEouuDa outage.

        A Platform 502 dropped one ticket hand-back, so the drain the updater
        requested a few minutes later could not be acknowledged until that
        ticket's deadline (three hours out). The quiescence wait sent no
        heartbeat, Platform saw the managed treasury validator go stale after
        15 minutes, and every validator's ledger read got a 428. The wait may
        stay long; it must never go silent.
        """
        job = _job(
            "5MinerA" + "x" * 41, deadline=datetime.now(UTC) + timedelta(hours=3)
        )
        platform = _platform_with_ledger(jobs=[], ledger=[])
        platform.report_ticket_failed = AsyncMock(
            side_effect=PlatformError("job fail report rejected (502)")
        )
        chain = MagicMock()
        chain.get_weights_rate_limit = AsyncMock(return_value=None)
        config = _config()
        config.sweep_seconds = 0.001
        worker = ValidatorWorker(
            config=config,
            platform=platform,
            dittobench=MagicMock(),
            chain=chain,
            keypair=MagicMock(sign=MagicMock(return_value=b"\x01" * 64)),
        )
        await worker._report_ticket_failed(
            job, "scoring_error", "PlatformError: artifact rejected (502)"
        )
        assert worker._unresolved_live_tickets()
        # ``raising=False`` keeps this a timeout, not an AttributeError, on a
        # worker that predates the quiescence heartbeat.
        monkeypatch.setattr(
            worker_mod, "_DRAIN_QUIESCENCE_HEARTBEAT_SECONDS", 0.01, raising=False
        )
        states: list[str] = []
        monkeypatch.setattr(
            worker_mod,
            "write_update_state",
            lambda state, **_kwargs: states.append(state),
        )
        stop = asyncio.Event()
        drain = asyncio.Event()
        drain.set()
        task = asyncio.create_task(worker.run_forever(stop, drain_requested=drain))
        sent_before = platform.submit_heartbeat.await_count

        async def heartbeats_continue() -> None:
            while platform.submit_heartbeat.await_count < sent_before + 3:
                await asyncio.sleep(0.005)

        try:
            await asyncio.wait_for(heartbeats_continue(), timeout=2)
        finally:
            stop.set()
            await asyncio.wait_for(task, timeout=2)
        # Still undrained: the lease stays updater-visible until it resolves.
        assert "drained" not in states
        assert worker._unresolved_live_tickets()

    async def test_heartbeat_that_never_returns_trips_the_liveness_watchdog(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        """A Platform heartbeat that never answers must end in a restart."""
        never_answers = asyncio.Event()

        async def hung_heartbeat(_request: object) -> ValidatorHeartbeatResponse:
            await never_answers.wait()
            return ValidatorHeartbeatResponse(accepted=True, seen_at=datetime.now(UTC))

        platform = _platform_with_ledger(jobs=[], ledger=[])
        platform.submit_heartbeat = AsyncMock(side_effect=hung_heartbeat)
        config = _config()
        config.sweep_seconds = 0.001
        chain = MagicMock()
        chain.get_weights_rate_limit = AsyncMock(return_value=None)
        worker = ValidatorWorker(
            config=config,
            platform=platform,
            dittobench=MagicMock(),
            chain=chain,
            keypair=MagicMock(sign=MagicMock(return_value=b"\x01" * 64)),
        )
        exits: list[int] = []
        watchdog = LivenessWatchdog(
            loop=asyncio.get_running_loop(),
            age_seconds=worker.heartbeat_attempt_age_seconds,
            timeout_seconds=0.2,
            check_seconds=0.01,
            exit_process=exits.append,
        )
        caplog.set_level(logging.WARNING, logger="ditto.validator.liveness")
        stop = asyncio.Event()
        task = asyncio.create_task(worker.run_forever(stop))
        watchdog.start()
        try:
            for _ in range(400):
                if exits:
                    break
                await asyncio.sleep(0.005)
        finally:
            watchdog.stop()
            stop.set()
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        assert exits == [WATCHDOG_EXIT_CODE]
        platform.submit_heartbeat.assert_awaited()
        # The dump names the exact await that never completes.
        assert "hung_heartbeat" in caplog.text
        assert "_send_heartbeat_unlocked" in caplog.text

    async def test_drained_worker_keeps_accepted_heartbeat_fresh(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        worker = ValidatorWorker(
            config=_config(),
            platform=MagicMock(),
            dittobench=MagicMock(),
            chain=MagicMock(),
            keypair=MagicMock(),
        )
        worker._platform_accepted = True
        worker._report_heartbeat = AsyncMock(return_value=True)  # type: ignore[method-assign]
        monkeypatch.setattr(worker_mod, "_DRAIN_HEARTBEAT_SECONDS", 0.0)
        stop = asyncio.Event()
        drain = asyncio.Event()
        drain.set()

        task = asyncio.create_task(worker._wait_for_resume_or_stop(stop, drain))
        for _ in range(100):
            if worker._report_heartbeat.await_count >= 2:
                break
            await asyncio.sleep(0.001)
        stop.set()
        await asyncio.wait_for(task, timeout=1)

        assert worker._report_heartbeat.await_count >= 2
        assert drain.is_set()

    async def test_healthy_bootstrap_drain_self_resumes_once(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        worker = ValidatorWorker(
            config=_config(),
            platform=MagicMock(),
            dittobench=MagicMock(),
            chain=MagicMock(),
            keypair=MagicMock(),
        )
        worker._platform_accepted = True
        worker._bootstrap_resume_ready = True
        worker._report_heartbeat = AsyncMock(return_value=True)  # type: ignore[method-assign]
        monkeypatch.setattr(worker_mod, "_BOOTSTRAP_SELF_RESUME_SECONDS", 0.0)
        persist_resume = MagicMock(return_value=True)
        stop = asyncio.Event()
        drain = asyncio.Event()
        drain.set()

        await worker._wait_for_resume_or_stop(
            stop,
            drain,
            bootstrap_resume=persist_resume,
        )

        persist_resume.assert_called_once_with()
        assert not drain.is_set()

    def test_bootstrap_self_resume_requires_fully_serving_stack(self) -> None:
        healthy = ValidatorComponentHealth(
            health="healthy", required=True, observed_at=1, ready=True
        )
        stack = ValidatorStackHealth(
            ditto_subnet=healthy,
            dittobench_api=healthy,
            sandbox_docker=healthy,
            pylon=healthy,
        )
        scorer = ScorerBenchmarkCapability(
            status="fresh_verified",
            supported_bench_versions=(8,),
            observed_at=1,
            software_version="0.43.14",
            source_revision="ab" * 20,
            probe=ScorerLivenessProbe(
                outcome="served",
                observed_at=1,
                http_status=200,
                last_served_at=1,
            ),
        )

        assert worker_mod._stack_can_self_resume(scorer, stack)
        assert not worker_mod._stack_can_self_resume(
            scorer,
            stack.model_copy(
                update={
                    "pylon": ValidatorComponentHealth(
                        health="unreachable", required=True, observed_at=1
                    )
                }
            ),
        )
        assert not worker_mod._stack_can_self_resume(
            scorer.model_copy(
                update={
                    "probe": ScorerLivenessProbe(
                        outcome="served_degraded",
                        observed_at=1,
                        http_status=200,
                        reason="identity_mismatch",
                        last_served_at=1,
                    )
                }
            ),
            stack,
        )

    async def test_preflight_recovery_claims_on_next_normal_sweep(self) -> None:
        job = _job("5MinerA" + "x" * 41)
        platform = _platform_with_ledger(jobs=[job], ledger=[])
        dittobench = MagicMock()
        dittobench.preflight = AsyncMock(
            side_effect=[ValidatorInfrastructureError("ollama unavailable"), None]
        )
        dittobench.score_tarball = AsyncMock(return_value=_report("run", 0.9))
        worker = ValidatorWorker(
            config=_config(),
            platform=platform,
            dittobench=dittobench,
            chain=MagicMock(),
            keypair=MagicMock(sign=MagicMock(return_value=b"\x01" * 64)),
        )

        first = await worker.run_once(set_weights=False)
        assert first.queue_depth == 0
        assert first.weights_ran is False
        platform.request_job.assert_not_awaited()
        second = await worker.run_once(set_weights=False)
        assert second.queue_depth == 1
        assert second.weights_ran is False
        platform.submit_score.assert_awaited_once()
        final = platform.submit_heartbeat.await_args_list[-1].args[0]
        assert final.benchmark_capacity is not None
        assert final.benchmark_capacity.healthy_slots == ["slot-0"]

    async def test_host_memory_pressure_is_infrastructure_and_blocks_the_slot(
        self,
    ) -> None:
        """SN-488: genuine infra stays infra while a harness OOM is the agent's.

        The counterpart of the test above. A kill the scorer cannot pin on the
        harness's own cap is handed back as ``infrastructure`` (Platform parks
        it for an operator retry and never charges the miner), and the slot
        rests so the host can recover.
        """
        jobs = [_job("5MinerA" + "x" * 41)]
        platform = _platform_with_ledger(jobs=jobs, ledger=[])
        dittobench = MagicMock()
        dittobench.preflight = AsyncMock()
        dittobench.score_tarball = AsyncMock(
            side_effect=ValidatorInfrastructureError("host_memory_pressure")
        )
        dittobench.last_details = {}
        worker = ValidatorWorker(
            config=_config(),
            platform=platform,
            dittobench=dittobench,
            chain=MagicMock(),
            keypair=MagicMock(sign=MagicMock(return_value=b"\x01" * 64)),
        )

        await worker.run_once(set_weights=False)

        reason = platform.report_ticket_failed.await_args.args[1]
        assert reason == "infrastructure"
        assert "slot-0" not in worker._healthy_slots
        assert "slot-0" in worker._resource_blocked_until

    async def test_harness_memory_reaches_platform_with_score_and_failure(
        self,
    ) -> None:
        """SN-500: measured memory rides with both outcomes, unsigned."""
        telemetry = HarnessMemoryTelemetry(
            peak_bytes=1900 << 20,
            p50_bytes=600 << 20,
            p95_bytes=1700 << 20,
            samples=812,
            sampled_seconds=1624.0,
            limit_bytes=2048 << 20,
        )
        jobs = [_job("5MinerA" + "x" * 41), _job("5MinerB" + "x" * 41)]
        platform = _platform_with_ledger(jobs=jobs, ledger=[])
        oom = SandboxOomError("memory allowance")
        oom.harness_memory = telemetry
        dittobench = MagicMock()
        dittobench.preflight = AsyncMock()
        dittobench.score_tarball = AsyncMock(side_effect=[oom, _report("run-b", 0.7)])
        dittobench.take_harness_memory = MagicMock(return_value=telemetry)
        dittobench.last_details = {}
        worker = ValidatorWorker(
            config=_config(),
            platform=platform,
            dittobench=dittobench,
            chain=MagicMock(),
            keypair=MagicMock(sign=MagicMock(return_value=b"\x01" * 64)),
        )

        await worker.run_once(set_weights=False)

        failed_kwargs = platform.report_ticket_failed.await_args.kwargs
        assert failed_kwargs["harness_memory"] == telemetry
        dittobench.take_harness_memory.assert_called_once_with("run-b")
        assert platform.submit_score.await_args.kwargs["harness_memory"] == telemetry

    async def test_score_carries_a_payout_receipt_for_the_leased_miner(self) -> None:
        """#2661: the receipt binds the job's miner hotkey, the report's n and
        the configured netuid, next to the unchanged score signature."""
        import bittensor

        from ditto.validator.signing import verify_score_payout

        keypair = bittensor.Keypair.create_from_uri("//PayoutWorker")
        job = _job("5MinerA" + "x" * 41)
        platform = _platform_with_ledger(jobs=[job], ledger=[])
        report = _report("run-a", 0.7)
        dittobench = MagicMock()
        dittobench.preflight = AsyncMock()
        dittobench.score_tarball = AsyncMock(return_value=report)
        dittobench.last_details = {}
        config = _config()
        config.validator_hotkey = keypair.ss58_address
        worker = ValidatorWorker(
            config=config,
            platform=platform,
            dittobench=dittobench,
            chain=MagicMock(),
            keypair=keypair,
        )

        await worker.run_once(set_weights=False)

        kwargs = platform.submit_score.await_args.kwargs
        receipt = {
            "netuid": config.netuid,
            "validator_hotkey": keypair.ss58_address,
            "agent_id": job.agent_id,
            "ticket_deadline": job.deadline,
            "run_id": "run-a",
            "miner_hotkey": job.miner_hotkey,
            "n": report.n,
            "signature": kwargs["payout_signature"],
        }
        assert verify_score_payout(**receipt)
        assert not verify_score_payout(**(receipt | {"miner_hotkey": "5Other"}))
        assert not verify_score_payout(**(receipt | {"n": report.n + 1}))

    async def test_unbindable_payout_receipt_never_costs_the_score(self) -> None:
        """The receipt is optional: a field it cannot bind drops only the
        receipt, and the finished run is still submitted."""
        platform = _platform_with_ledger(jobs=[_job("5Miner:" + "x" * 41)], ledger=[])
        dittobench = MagicMock()
        dittobench.preflight = AsyncMock()
        dittobench.score_tarball = AsyncMock(return_value=_report("run-a", 0.7))
        dittobench.last_details = {}
        worker = ValidatorWorker(
            config=_config(),
            platform=platform,
            dittobench=dittobench,
            chain=MagicMock(),
            keypair=MagicMock(sign=MagicMock(return_value=b"\x01" * 64)),
        )

        await worker.run_once(set_weights=False)

        platform.submit_score.assert_awaited_once()
        assert platform.submit_score.await_args.kwargs["payout_signature"] is None

    async def test_expired_ticket_report_is_not_submitted(self) -> None:
        platform = _platform_with_ledger(jobs=[], ledger=[])
        worker = ValidatorWorker(
            config=_config(),
            platform=platform,
            dittobench=MagicMock(),
            chain=MagicMock(),
            keypair=MagicMock(sign=MagicMock(return_value=b"\x01" * 64)),
        )

        with pytest.raises(PlatformError, match="expired before score submission"):
            await worker._submit_report(
                uuid4(),
                "5MinerA" + "x" * 41,
                _report("late-run", 0.9),
                ticket_deadline=datetime.now(UTC) - timedelta(seconds=1),
            )

        platform.submit_score.assert_not_awaited()

    async def test_heartbeat_carries_collected_stack_health(self) -> None:
        platform = _platform_with_ledger(jobs=[], ledger=[])
        collected = fallback_stack_health().model_copy(
            update={
                "ollama": ValidatorComponentHealth(
                    health="unreachable", required=True, observed_at=5
                )
            }
        )
        collector = MagicMock()
        collector.collect = AsyncMock(return_value=collected)
        worker = ValidatorWorker(
            config=_config(),
            platform=platform,
            dittobench=MagicMock(),
            chain=MagicMock(),
            keypair=MagicMock(sign=MagicMock(return_value=b"\x01" * 64)),
            stack_health=collector,
        )

        assert await worker._report_heartbeat("idle") is True
        heartbeat = platform.submit_heartbeat.await_args.args[0]
        assert heartbeat.stack_health == collected
        collector.collect.assert_awaited_once()
        # The collector observes the same stack identity and scorer capability
        # the signed heartbeat itself claims.
        kwargs = collector.collect.await_args.kwargs
        assert kwargs["stack"] == heartbeat.stack
        assert heartbeat.capabilities is not None
        assert kwargs["scorer"] == heartbeat.capabilities.scorer_benchmarks

    async def test_source_heartbeat_binds_observed_dittobench_version(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        revision = "ab" * 20
        monkeypatch.setenv("VALIDATOR_STACK_MODE", "source")
        monkeypatch.setenv(
            "VALIDATOR_STACK_COMPONENT_DITTOBENCH_API", f"source:{revision}"
        )
        scorer = ScorerBenchmarkCapability(
            status="fresh_verified",
            supported_bench_versions=(2, 3, 4, 5, 6, 7),
            observed_at=1,
            software_version="source-build",
            source_revision=revision,
            v7_calibration=V7InferenceCalibration(
                manifest_sha256="12" * 32,
                supported_routes=(
                    InferenceCalibrationRoute(
                        provider="amazon-bedrock",
                        profile_revision="openrouter-amazon-bedrock-gpt-oss-20b-v1",
                        model="openai/gpt-oss-20b",
                    ),
                ),
            ),
        )
        dittobench = MagicMock()
        dittobench.scorer_benchmark_capability = AsyncMock(return_value=scorer)
        platform = _platform_with_ledger(jobs=[], ledger=[])
        worker = ValidatorWorker(
            config=_config(),
            platform=platform,
            dittobench=dittobench,
            chain=MagicMock(),
            keypair=MagicMock(sign=MagicMock(return_value=b"\x01" * 64)),
        )

        assert await worker._report_heartbeat("idle") is True
        heartbeat = platform.submit_heartbeat.await_args.args[0]
        assert heartbeat.stack is not None
        assert heartbeat.stack.components.dittobench_api.version == "source-build"
        assert heartbeat.stack.components.dittobench_api.source_revision == revision
        assert heartbeat.capabilities is not None
        assert heartbeat.protocol_version == HEARTBEAT_PROTOCOL_VERSION
        assert heartbeat.capabilities.signed_score_quorum is True
        assert heartbeat.capabilities.scorer_benchmarks == scorer

    async def test_heartbeat_carries_probe_evidence_or_says_it_has_none(self) -> None:
        """A v15 heartbeat never leaves the scorer's liveness simply unstated.

        A worker with no scorer client observes nothing, which is a real and
        reportable finding. Silently omitting the field would make it
        indistinguishable from an older validator that cannot report one.
        """
        platform = _platform_with_ledger(jobs=[], ledger=[])
        worker = ValidatorWorker(
            config=_config(),
            platform=platform,
            dittobench=cast(Any, SimpleNamespace()),
            chain=MagicMock(),
            keypair=MagicMock(sign=MagicMock(return_value=b"\x01" * 64)),
        )

        assert await worker._report_heartbeat("idle") is True
        heartbeat = platform.submit_heartbeat.await_args.args[0]
        assert heartbeat.protocol_version == HEARTBEAT_PROTOCOL_VERSION
        assert heartbeat.capabilities is not None
        scorer = heartbeat.capabilities.scorer_benchmarks
        assert scorer is not None and scorer.probe is not None
        assert scorer.probe.outcome == "not_probed"
        assert scorer.probe.last_served_at is None

    async def test_collector_failure_degrades_to_unknown_stack_health(self) -> None:
        platform = _platform_with_ledger(jobs=[], ledger=[])
        collector = MagicMock()
        collector.collect = AsyncMock(side_effect=RuntimeError("probe sweep died"))
        worker = ValidatorWorker(
            config=_config(),
            platform=platform,
            dittobench=MagicMock(),
            chain=MagicMock(),
            keypair=MagicMock(sign=MagicMock(return_value=b"\x01" * 64)),
            stack_health=collector,
        )

        assert await worker._report_heartbeat("idle") is True
        heartbeat = platform.submit_heartbeat.await_args.args[0]
        assert heartbeat.stack_health is not None
        assert heartbeat.stack_health.ditto_subnet.health == "healthy"
        assert heartbeat.stack_health.ollama is None

    async def test_long_benchmark_refreshes_running_heartbeat(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(worker_mod, "_ACTIVE_HEARTBEAT_SECONDS", 0.001)
        platform = _platform_with_ledger(jobs=[_job("5MinerA" + "x" * 41)], ledger=[])

        async def slow_score(**_: object) -> ScoreReport:
            await asyncio.sleep(0.005)
            return _report("run", 0.9)

        dittobench = MagicMock(score_tarball=AsyncMock(side_effect=slow_score))
        worker = ValidatorWorker(
            config=_config(),
            platform=platform,
            dittobench=dittobench,
            chain=MagicMock(),
            keypair=MagicMock(sign=MagicMock(return_value=b"\x01" * 64)),
        )

        await worker.run_once(set_weights=False)

        states = [
            call.args[0].state for call in platform.submit_heartbeat.await_args_list
        ]
        assert states.count("running_benchmark") >= 2
        assert states[-1] == "idle"

    async def test_ticketed_progress_maps_stages_and_clears_after_submit(self) -> None:
        job = _job("5MinerA" + "x" * 41)
        platform = _platform_with_ledger(jobs=[], ledger=[])

        async def score_with_progress(  # type: ignore[no-untyped-def]
            *, progress_callback, **_
        ) -> ScoreReport:
            for snapshot in (
                DittobenchProgressSnapshot(stage="building_harness"),
                DittobenchProgressSnapshot(stage="starting_harness"),
                DittobenchProgressSnapshot(stage="running_benchmark"),
                DittobenchProgressSnapshot(
                    stage="running_benchmark", completed=51, total=114
                ),
                DittobenchProgressSnapshot(
                    stage="finalizing", completed=114, total=114
                ),
            ):
                await progress_callback(snapshot)
            return _report("run", 0.9).model_copy(update={"n": 114})

        worker = ValidatorWorker(
            config=_config(),
            platform=platform,
            dittobench=MagicMock(
                score_tarball=AsyncMock(side_effect=score_with_progress)
            ),
            chain=MagicMock(),
            keypair=MagicMock(sign=MagicMock(return_value=b"\x01" * 64)),
        )

        report = await worker._score_job(job)

        assert report.n == 114
        progress = [
            call.args[0].benchmark_progress
            for call in platform.submit_heartbeat.await_args_list
            if call.args[0].benchmark_progress is not None
        ]
        assert [item.stage for item in progress] == [
            "preparing",
            "building_harness",
            "starting_harness",
            "running_benchmark",
            "finalizing",
            "submitting_result",
        ]
        assert all(item.ticket_deadline == job.deadline for item in progress)
        cleared = platform.submit_heartbeat.await_args_list[-1].args[0]
        assert cleared.state == "polling"
        assert cleared.active_agent_id is None
        assert cleared.benchmark_progress is None
        platform.submit_score.assert_awaited_once()

    async def test_required_ticket_inference_fails_as_validator_infrastructure(
        self,
    ) -> None:
        config = _config()
        config.dittobench_mock = False
        worker = ValidatorWorker(
            config=config,
            platform=_platform_with_ledger(jobs=[], ledger=[]),
            dittobench=MagicMock(),
            chain=MagicMock(),
            keypair=MagicMock(sign=MagicMock(return_value=b"\x01" * 64)),
        )

        with pytest.raises(
            ValidatorInfrastructureError,
            match="benchmark v8 requires platform inference",
        ):
            await worker._score_job(_job("5MinerA" + "x" * 41))

    @pytest.mark.parametrize("missing_identity", ["ticket", "exchange"])
    async def test_v8_rejects_incomplete_inference_route_identity(
        self, missing_identity: str
    ) -> None:
        deadline = datetime.now(UTC) + timedelta(hours=1)
        grant_id = uuid4()
        provider = None if missing_identity == "ticket" else "amazon-bedrock"
        profile = (
            None
            if missing_identity == "ticket"
            else "openrouter-amazon-bedrock-gpt-oss-20b-v1"
        )
        inference = InferenceGrantOffer(
            grant_id=grant_id,
            exchange_url="https://platform.test/exchange",
            proxy_url="https://platform.test/inference",
            allowed_models=["openai/gpt-oss-20b"],
            request_budget=401,
            token_budget=1_000_000,
            expires_at=deadline,
            provider=provider,
            profile_revision=profile,
        )
        exchange_provider = None if missing_identity == "exchange" else "amazon-bedrock"
        exchange_profile = (
            None
            if missing_identity == "exchange"
            else "openrouter-amazon-bedrock-gpt-oss-20b-v1"
        )
        exchange_model = (
            None if missing_identity == "exchange" else "openai/gpt-oss-20b"
        )
        platform = _platform_with_ledger(jobs=[], ledger=[])
        platform.exchange_inference_grant = AsyncMock(
            return_value=InferenceExchangeResponse(
                grant_id=grant_id,
                bearer="x" * 32,
                proxy_url=inference.proxy_url,
                expires_at=deadline,
                generation=1,
                provider=exchange_provider,
                profile_revision=exchange_profile,
                model=exchange_model,
            )
        )
        dittobench = MagicMock()
        dittobench.prepare_inference_session = AsyncMock(
            return_value=InferenceBrokerSession(
                session_id="session",
                activation_secret="activation",
                broker_public_key="a" * 43,
            )
        )
        dittobench.cancel_inference_session = AsyncMock()
        dittobench.activate_inference_session = AsyncMock()
        worker = ValidatorWorker(
            config=(_live_config := _config()),
            platform=platform,
            dittobench=dittobench,
            chain=MagicMock(),
            keypair=MagicMock(sign=MagicMock(return_value=b"\x01" * 64)),
        )
        _live_config.dittobench_mock = False
        job = _job("5MinerA" + "x" * 41, deadline=deadline).model_copy(
            update={
                "bench_version": 8,
                "minimum_screening_policy_version": 9,
                "requires_screened_image": True,
                "inference": inference,
            }
        )

        with pytest.raises(PlatformError, match="escaped ticket bounds"):
            await worker._score_job(job)
        dittobench.activate_inference_session.assert_not_awaited()
        dittobench.cancel_inference_session.assert_awaited_once_with("session")

    async def test_v8_binds_ticket_identity_through_activation_and_score(self) -> None:
        deadline = datetime.now(UTC) + timedelta(hours=1)
        grant_id = uuid4()
        profile_revision = "openrouter-amazon-bedrock-gpt-oss-20b-v1"
        inference = InferenceGrantOffer(
            grant_id=grant_id,
            exchange_url="https://platform.test/exchange",
            proxy_url="https://platform.test/inference",
            allowed_models=["openai/gpt-oss-20b"],
            request_budget=401,
            token_budget=1_000_000,
            expires_at=deadline,
            provider="amazon-bedrock",
            profile_revision=profile_revision,
        )
        job = _job(
            "5MinerA" + "x" * 41,
            slot_id="slot-3",
            deadline=deadline,
        ).model_copy(
            update={
                "bench_version": 8,
                "minimum_screening_policy_version": 9,
                "requires_screened_image": True,
                "inference": inference,
            }
        )
        platform = _platform_with_ledger(jobs=[], ledger=[])
        platform.exchange_inference_grant = AsyncMock(
            return_value=InferenceExchangeResponse(
                grant_id=grant_id,
                bearer="x" * 32,
                proxy_url=inference.proxy_url,
                expires_at=deadline,
                generation=1,
                provider="amazon-bedrock",
                profile_revision=profile_revision,
                model="openai/gpt-oss-20b",
                request_budget=inference.request_budget,
                token_budget=inference.token_budget,
                embedding_request_budget=100_000,
                embedding_token_budget=1_000_000_000,
                max_output_tokens=8192,
            )
        )
        artifact = platform.get_artifact.return_value.model_copy(
            update={
                "agent_id": job.agent_id,
                "bench_version": 8,
                "screening_policy_version": 9,
            }
        )
        platform.get_artifact = AsyncMock(return_value=artifact)
        dittobench = MagicMock()
        dittobench.prepare_inference_session = AsyncMock(
            return_value=InferenceBrokerSession(
                session_id="session-v8",
                activation_secret="activation",
                broker_public_key="a" * 43,
            )
        )
        dittobench.activate_inference_session = AsyncMock()
        dittobench.cancel_inference_session = AsyncMock()
        dittobench.score_tarball = AsyncMock(
            return_value=_report("run-v8", 0.9).model_copy(update={"bench_version": 8})
        )
        worker = ValidatorWorker(
            config=(_live_config := _config()),
            platform=platform,
            dittobench=dittobench,
            chain=MagicMock(),
            keypair=MagicMock(sign=MagicMock(return_value=b"\x01" * 64)),
        )
        _live_config.dittobench_mock = False

        await worker._score_job(job)

        activation = dittobench.activate_inference_session.await_args.kwargs
        assert activation["grant_id"] == grant_id
        assert activation["agent_id"] == job.agent_id
        assert activation["slot_id"] == "slot-3"
        assert activation["ticket_deadline"] == deadline
        assert activation["request_budget"] == inference.request_budget
        assert activation["token_budget"] == inference.token_budget
        assert activation["embedding_request_budget"] == 100_000
        assert activation["embedding_token_budget"] == 1_000_000_000
        assert activation["max_output_tokens"] == 8192
        score = dittobench.score_tarball.await_args.kwargs
        assert score["inference_session_id"] == "session-v8"
        assert score["inference_grant_id"] == grant_id
        assert score["inference_agent_id"] == job.agent_id
        assert score["inference_slot_id"] == "slot-3"
        assert score["inference_ticket_deadline"] == deadline
        dittobench.cancel_inference_session.assert_awaited_once_with("session-v8")

    async def test_failed_run_reports_only_generic_retry_stage(self) -> None:
        job = _job("5MinerA" + "x" * 41)
        platform = _platform_with_ledger(jobs=[], ledger=[])

        async def fail_score(  # type: ignore[no-untyped-def]
            *, progress_callback, **_
        ) -> ScoreReport:
            await progress_callback(
                DittobenchProgressSnapshot(stage="building_harness")
            )
            raise DittobenchError("private build log and container id")

        worker = ValidatorWorker(
            config=_config(),
            platform=platform,
            dittobench=MagicMock(score_tarball=AsyncMock(side_effect=fail_score)),
            chain=MagicMock(),
            keypair=MagicMock(sign=MagicMock(return_value=b"\x01" * 64)),
        )

        with pytest.raises(DittobenchError):
            await worker._score_job(job)

        serialized = [
            call.args[0].model_dump(mode="json")
            for call in platform.submit_heartbeat.await_args_list
        ]
        assert [
            body["benchmark_progress"]["stage"]
            for body in serialized
            if body["benchmark_progress"] is not None
        ] == ["preparing", "building_harness", "failed_retrying"]
        assert "private build log" not in str(serialized)
        assert serialized[-1]["benchmark_progress"]["stage"] == "failed_retrying"
        sent = platform.submit_heartbeat.await_count
        assert await worker._report_heartbeat("polling") is True
        assert platform.submit_heartbeat.await_count == sent
        platform.submit_score.assert_not_awaited()

    async def test_same_stage_counts_are_bucketed_throttled_and_reset(self) -> None:
        platform = _platform_with_ledger(jobs=[], ledger=[])
        worker = ValidatorWorker(
            config=_config(),
            platform=platform,
            dittobench=MagicMock(),
            chain=MagicMock(),
            keypair=MagicMock(sign=MagicMock(return_value=b"\x01" * 64)),
        )
        deadline = datetime.now(UTC) + timedelta(hours=1)

        await worker._begin_active_ticket(uuid4(), deadline)
        await worker._publish_benchmark_progress("running_benchmark")
        sent = platform.submit_heartbeat.await_count
        await worker._publish_benchmark_progress(
            "running_benchmark", completed=5, total=100
        )
        assert platform.submit_heartbeat.await_count == sent

        assert worker._last_progress_heartbeat_monotonic is not None
        worker._last_progress_heartbeat_monotonic -= 61
        await worker._publish_benchmark_progress(
            "running_benchmark", completed=10, total=100
        )
        assert platform.submit_heartbeat.await_count == sent + 1

        # A same-stage poll with unstable/malformed counts cannot erase a safe
        # aggregate already delivered, including on the periodic refresh.
        await worker._publish_benchmark_progress("running_benchmark")
        await worker._emit_active_heartbeat()
        retained = platform.submit_heartbeat.await_args_list[-1].args[0]
        assert retained.benchmark_progress.completed == 10
        assert retained.benchmark_progress.total == 100

        # Internal scorer phases may recur, but public lifecycle never regresses.
        await worker._on_dittobench_progress(
            DittobenchProgressSnapshot(stage="starting_harness")
        )
        assert worker._benchmark_progress is not None
        assert worker._benchmark_progress.stage == "running_benchmark"

        await worker._publish_benchmark_progress(
            "failed_retrying", completed=10, total=100
        )
        failed = platform.submit_heartbeat.await_args_list[-1].args[0]
        assert failed.benchmark_progress.stage == "failed_retrying"

        worker._clear_active_ticket()
        next_agent = uuid4()
        next_deadline = deadline + timedelta(minutes=30)
        await worker._begin_active_ticket(next_agent, next_deadline)
        latest = platform.submit_heartbeat.await_args_list[-1].args[0]
        assert latest.active_agent_id == next_agent
        assert latest.benchmark_progress is not None
        assert latest.benchmark_progress.stage == "preparing"
        assert latest.benchmark_progress.ticket_deadline == next_deadline

    async def test_failed_stage_is_retried_before_visibility_retention(self) -> None:
        job = _job("5MinerA" + "x" * 41)
        platform = _platform_with_ledger(jobs=[], ledger=[])
        accepted = lambda value: ValidatorHeartbeatResponse(  # noqa: E731
            accepted=value, seen_at=datetime.now(UTC)
        )
        platform.submit_heartbeat.side_effect = [
            accepted(True),  # preparing
            accepted(False),  # raw scorer failed stage
            accepted(True),  # exception-path forced retry
        ]

        async def fail_after_failed_status(  # type: ignore[no-untyped-def]
            *, progress_callback, **_
        ) -> ScoreReport:
            await progress_callback(DittobenchProgressSnapshot(stage="failed_retrying"))
            raise DittobenchError("private scorer failure")

        worker = ValidatorWorker(
            config=_config(),
            platform=platform,
            dittobench=MagicMock(
                score_tarball=AsyncMock(side_effect=fail_after_failed_status)
            ),
            chain=MagicMock(),
            keypair=MagicMock(sign=MagicMock(return_value=b"\x01" * 64)),
        )

        with pytest.raises(DittobenchError):
            await worker._score_job(job)

        progress = [
            call.args[0].benchmark_progress
            for call in platform.submit_heartbeat.await_args_list
        ]
        assert [item.stage for item in progress if item is not None] == [
            "preparing",
            "failed_retrying",
            "failed_retrying",
        ]
        assert platform.submit_heartbeat.await_count == 3
        sent = platform.submit_heartbeat.await_count
        assert await worker._report_heartbeat("polling") is True
        assert platform.submit_heartbeat.await_count == sent

    @pytest.mark.parametrize(
        ("n", "ticket_deadline"),
        [
            (0, datetime.now(UTC) + timedelta(hours=1)),
            (MAX_BENCHMARK_CHECKS + 1, datetime.now(UTC) + timedelta(hours=1)),
            (114, datetime(2026, 7, 14, 12, 0, 0)),
        ],
    )
    async def test_invalid_telemetry_cannot_block_terminal_score_submission(
        self, n: int, ticket_deadline: datetime
    ) -> None:
        platform = _platform_with_ledger(jobs=[], ledger=[])
        report = _report("run", 0.9).model_copy(update={"n": n})
        worker = ValidatorWorker(
            config=_config(),
            platform=platform,
            dittobench=MagicMock(score_tarball=AsyncMock(return_value=report)),
            chain=MagicMock(),
            keypair=MagicMock(sign=MagicMock(return_value=b"\x01" * 64)),
        )

        result = await worker._evaluate_and_submit(
            uuid4(),
            "ab" * 32,
            "5MinerA" + "x" * 41,
            seed=12345,
            dataset_sha256="cd" * 32,
            run_size="full",
            bench_version=8,
            ticket_deadline=ticket_deadline,
        )

        assert result.n == n
        platform.submit_score.assert_awaited_once()

    async def test_hanging_progress_heartbeat_cannot_block_terminal_submit(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(worker_mod, "_ACTIVE_TELEMETRY_TIMEOUT_SECONDS", 0.001)
        monkeypatch.setattr(worker_mod, "_ACTIVE_TELEMETRY_HARD_TIMEOUT_SECONDS", 0.01)
        job = _job("5MinerA" + "x" * 41)
        platform = _platform_with_ledger(jobs=[], ledger=[])

        async def hang(_: object) -> None:
            await asyncio.Event().wait()

        platform.submit_heartbeat = AsyncMock(side_effect=hang)
        worker = ValidatorWorker(
            config=_config(),
            platform=platform,
            dittobench=MagicMock(
                score_tarball=AsyncMock(return_value=_report("run", 0.9))
            ),
            chain=MagicMock(),
            keypair=MagicMock(sign=MagicMock(return_value=b"\x01" * 64)),
        )

        report = await asyncio.wait_for(worker._score_job(job), timeout=0.2)

        assert report.composite == 0.9
        platform.submit_score.assert_awaited_once()
        # Detached sends remain hard-bounded even when the transport never
        # returns, so the worker does not accumulate telemetry tasks.
        detached = tuple(worker._background_heartbeat_tasks)
        if detached:
            await asyncio.gather(*detached, return_exceptions=True)
            # Give each task's synchronous done callback one event-loop turn to
            # consume its result and release the worker's strong reference.
            await asyncio.sleep(0)
        assert not worker._background_heartbeat_tasks

    async def test_slow_preparing_heartbeat_finishes_after_caller_budget(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A busy heartbeat lane must not erase the first slot snapshot."""
        monkeypatch.setattr(worker_mod, "_ACTIVE_TELEMETRY_TIMEOUT_SECONDS", 0.001)
        monkeypatch.setattr(worker_mod, "_ACTIVE_TELEMETRY_HARD_TIMEOUT_SECONDS", 1.0)
        platform = _platform_with_ledger(jobs=[], ledger=[])
        send_started = asyncio.Event()
        allow_send = asyncio.Event()
        accepted = ValidatorHeartbeatResponse(accepted=True, seen_at=datetime.now(UTC))

        async def slow_send(_: object) -> ValidatorHeartbeatResponse:
            send_started.set()
            await allow_send.wait()
            return accepted

        platform.submit_heartbeat = AsyncMock(side_effect=slow_send)
        worker = ValidatorWorker(
            config=_config(),
            platform=platform,
            dittobench=MagicMock(),
            chain=MagicMock(),
            keypair=MagicMock(sign=MagicMock(return_value=b"\x01" * 64)),
        )
        agent_id = uuid4()
        deadline = datetime.now(UTC) + timedelta(hours=1)

        await worker._begin_active_ticket(agent_id, deadline)

        await send_started.wait()
        assert worker._background_heartbeat_tasks
        request = platform.submit_heartbeat.await_args.args[0]
        assert request.active_agent_id == agent_id
        assert request.benchmark_progress is not None
        assert request.benchmark_progress.stage == "preparing"

        allow_send.set()
        for _ in range(100):
            if not worker._background_heartbeat_tasks:
                break
            await asyncio.sleep(0)
        assert not worker._background_heartbeat_tasks
        assert worker._last_progress_heartbeat_monotonic is not None

    async def test_ticket_artifact_benchmark_version_mismatch_is_terminal(self) -> None:
        job = _job("5MinerA" + "x" * 41).model_copy(
            update={
                "bench_version": 8,
                "minimum_screening_policy_version": 9,
                "requires_screened_image": True,
            }
        )
        platform = _platform_with_ledger(jobs=[], ledger=[])
        artifact = platform.get_artifact.return_value.model_copy(
            update={"bench_version": 7}
        )
        platform.get_artifact = AsyncMock(return_value=artifact)
        dittobench = MagicMock(score_tarball=AsyncMock())
        worker = ValidatorWorker(
            config=_config(),
            platform=platform,
            dittobench=dittobench,
            chain=MagicMock(),
            keypair=MagicMock(sign=MagicMock(return_value=b"\x01" * 64)),
        )

        with pytest.raises(PlatformError, match="benchmark version mismatch"):
            await worker._score_job(job)
        dittobench.score_tarball.assert_not_awaited()

    async def test_sha_mismatch_skips_agent(self) -> None:
        # If the queue item and artifact disagree on the digest, the agent is
        # skipped (never scored), but the sweep continues and weights still come
        # from the durable ledger.
        job = _job("5MinerA" + "x" * 41)
        platform = _platform_with_ledger(
            jobs=[job], ledger=[_entry("5Champ" + "x" * 42, 0.85)]
        )
        # Artifact reports a DIFFERENT sha than the ticket's "ab" * 32.
        platform.get_artifact = AsyncMock(
            return_value=ArtifactResponse(
                agent_id=uuid4(),
                sha256="cd" * 32,
                download_url="https://signed.example/x.tar.gz?sig=1",
                expires_at=datetime.now(UTC),
            )
        )
        dittobench = MagicMock()
        dittobench.score_tarball = AsyncMock(return_value=_report("run", 0.9))
        chain = MagicMock(put_weights=AsyncMock())

        worker = ValidatorWorker(
            config=_config(),
            platform=platform,
            dittobench=dittobench,
            chain=chain,
            keypair=MagicMock(),
        )
        n = await worker.run_once()

        assert n.queue_depth == 1  # the item was pulled...
        dittobench.score_tarball.assert_not_awaited()  # ...but never scored
        platform.submit_score.assert_not_awaited()
        chain.put_weights.assert_awaited_once_with({"5Champ" + "x" * 42: 1.0})

    async def test_ground_seed_ticket_is_refused(self) -> None:
        # P2: a ticket whose seed does not re-derive from its pinned on-chain
        # block hash could have been chosen by the platform (seed grinding).
        # It is refused before the artifact is even fetched; the sweep
        # continues and weights still come from the ledger.
        agent_id = uuid4()
        block_hash = "0x" + "12" * 32
        job = _job("5MinerA" + "x" * 41).model_copy(
            update={
                "agent_id": agent_id,
                "dataset_seed_block_hash": block_hash,
                "seed": derive_seed(block_hash, agent_id) + 1,
            }
        )
        platform = _platform_with_ledger(
            jobs=[job], ledger=[_entry("5Champ" + "x" * 42, 0.85)]
        )
        dittobench = MagicMock()
        dittobench.score_tarball = AsyncMock(return_value=_report("run", 0.9))
        chain = MagicMock(put_weights=AsyncMock())

        worker = ValidatorWorker(
            config=_config(),
            platform=platform,
            dittobench=dittobench,
            chain=chain,
            keypair=MagicMock(),
        )
        n = await worker.run_once()

        assert n.queue_depth == 1  # counted against the sweep cap...
        platform.get_artifact.assert_not_awaited()  # ...but refused unscored
        dittobench.score_tarball.assert_not_awaited()
        platform.submit_score.assert_not_awaited()
        chain.put_weights.assert_awaited_once_with({"5Champ" + "x" * 42: 1.0})
        # ditto-subnet#2967: Platform's inconsistent pin is not the agent's
        # doing, so it must not spend the miner's base attempt as scoring_error.
        # The top-five lane already reports the same refusal as infrastructure.
        platform.report_ticket_failed.assert_awaited_once_with(
            job, "infrastructure", "seed_binding_mismatch", container_log_tail=None
        )
        assert "slot-0" not in worker._healthy_slots

    async def test_unsupported_bench_version_ticket_is_infrastructure(self) -> None:
        job = _job("5MinerA" + "x" * 41).model_copy(update={"bench_version": 999})
        platform = _platform_with_ledger(jobs=[job], ledger=[])
        dittobench = MagicMock(score_tarball=AsyncMock())
        worker = ValidatorWorker(
            config=_config(),
            platform=platform,
            dittobench=dittobench,
            chain=MagicMock(put_weights=AsyncMock()),
            keypair=MagicMock(),
        )

        await worker.run_once()

        dittobench.score_tarball.assert_not_awaited()
        platform.report_ticket_failed.assert_awaited_once_with(
            job, "infrastructure", "unsupported_bench_version", container_log_tail=None
        )

    async def test_artifact_fetch_502_is_not_charged_to_the_miner(self) -> None:
        # SN-426: an artifact-fetch 502 while Platform restarted for a deploy
        # was handed back as scoring_error and spent the miner's attempt.
        job = _job("5MinerA" + "x" * 41)
        platform = _platform_with_ledger(jobs=[job], ledger=[])
        platform.get_artifact = AsyncMock(
            side_effect=PlatformInfrastructureError("artifact unavailable (502): ")
        )
        dittobench = MagicMock(score_tarball=AsyncMock())
        worker = ValidatorWorker(
            config=_config(),
            platform=platform,
            dittobench=dittobench,
            chain=MagicMock(put_weights=AsyncMock()),
            keypair=MagicMock(),
        )

        await worker.run_once()

        platform.get_artifact.assert_awaited_once()
        dittobench.score_tarball.assert_not_awaited()
        platform.report_ticket_failed.assert_awaited_once()
        assert platform.report_ticket_failed.await_args.args[1] == "infrastructure"

    async def test_validator_scoped_seed_ticket_is_scored(self) -> None:
        agent_id = uuid4()
        block_hash = "0x" + "56" * 32
        validator_hotkey = _config().validator_hotkey
        job = _job("5MinerA" + "x" * 41).model_copy(
            update={
                "agent_id": agent_id,
                "dataset_seed_block_hash": block_hash,
                "seed_scope": "validator",
                "seed": derive_seed(block_hash, agent_id, validator_hotkey),
            }
        )
        platform = _platform_with_ledger(
            jobs=[job], ledger=[_entry("5MinerA" + "x" * 41, 0.9)]
        )
        dittobench = MagicMock()
        dittobench.score_tarball = AsyncMock(return_value=_report("run", 0.9))
        keypair = MagicMock(sign=MagicMock(return_value=b"\x01" * 64))
        worker = ValidatorWorker(
            config=_config(),
            platform=platform,
            dittobench=dittobench,
            chain=MagicMock(put_weights=AsyncMock()),
            keypair=keypair,
        )

        await worker.run_once()

        dittobench.score_tarball.assert_awaited_once()
        platform.submit_score.assert_awaited_once()

    async def test_lapsed_ticket_is_skipped_unscored(self) -> None:
        # A ticket already past its deadline is counted as pulled but never
        # scored — the platform re-opens it, so spending a full run would only
        # produce a score the platform would reject as late.
        job = _job(
            "5MinerA" + "x" * 41,
            deadline=datetime.now(UTC) - timedelta(seconds=1),
        )
        platform = _platform_with_ledger(
            jobs=[job], ledger=[_entry("5Champ" + "x" * 42, 0.85)]
        )
        dittobench = MagicMock()
        dittobench.score_tarball = AsyncMock(return_value=_report("run", 0.9))
        chain = MagicMock(put_weights=AsyncMock())

        worker = ValidatorWorker(
            config=_config(),
            platform=platform,
            dittobench=dittobench,
            chain=chain,
            keypair=MagicMock(),
        )
        n = await worker.run_once()

        assert n.queue_depth == 1  # counted against the sweep cap...
        platform.get_artifact.assert_not_awaited()  # ...but not even fetched
        dittobench.score_tarball.assert_not_awaited()
        platform.submit_score.assert_not_awaited()

    async def test_deregistered_champion_is_filtered_before_koth_fold(self) -> None:
        absent = "5Absent" + "x" * 40
        registered = "5Registered" + "x" * 36
        ledger = [_entry(absent, 0.90), _entry(registered, 0.80)]
        platform = _platform_with_ledger(jobs=[], ledger=ledger)
        chain = MagicMock()
        chain.get_recent_neurons = AsyncMock(
            return_value=[SimpleNamespace(hotkey=registered)]
        )
        chain.put_weights = AsyncMock()

        worker = ValidatorWorker(
            config=_config(),
            platform=platform,
            dittobench=MagicMock(),
            chain=chain,
            keypair=MagicMock(),
        )

        await worker.run_once()
        chain.put_weights.assert_awaited_once_with({registered: 1.0})

    async def test_uid_zero_without_owner_identity_is_not_burned(self) -> None:
        miner = "5UnrelatedMiner" + "x" * 33
        platform = _platform_with_ledger(jobs=[], ledger=[])
        chain = MagicMock()
        chain.get_recent_neurons = AsyncMock(
            return_value=[SimpleNamespace(uid=0, hotkey=miner)]
        )
        chain.get_subnet_owner_hotkey = AsyncMock(return_value="5AbsentOwner")
        chain.put_weights = AsyncMock()
        cfg = _config()
        cfg.burn_hotkey = None
        worker = ValidatorWorker(
            config=cfg,
            platform=platform,
            dittobench=MagicMock(),
            chain=chain,
            keypair=MagicMock(),
        )

        await worker.run_once()

        chain.put_weights.assert_not_awaited()

    async def test_empty_ledger_burns_to_registered_owner(self) -> None:
        owner = "5CurrentOwner" + "x" * 35
        platform = _platform_with_ledger(jobs=[], ledger=[])
        chain = MagicMock()
        chain.get_recent_neurons = AsyncMock(
            return_value=[SimpleNamespace(uid=0, hotkey=owner)]
        )
        chain.get_subnet_owner_hotkey = AsyncMock(return_value=owner)
        chain.put_weights = AsyncMock()
        cfg = _config()
        cfg.burn_hotkey = None
        worker = ValidatorWorker(
            config=cfg,
            platform=platform,
            dittobench=MagicMock(),
            chain=chain,
            keypair=MagicMock(),
        )

        await worker.run_once()

        chain.put_weights.assert_awaited_once_with({owner: 1.0})

    async def test_zero_burn_submits_without_reading_the_owner_hotkey(self) -> None:
        miner = "5Champion" + "x" * 39
        platform = _platform_with_ledger(jobs=[], ledger=[_entry(miner, 0.90)])
        chain = MagicMock()
        chain.get_recent_neurons = AsyncMock(
            return_value=[SimpleNamespace(hotkey=miner)]
        )
        chain.get_subnet_owner_hotkey = AsyncMock(side_effect=ChainError("finney down"))
        chain.put_weights = AsyncMock()
        cfg = _config()
        cfg.burn_hotkey = None
        worker = ValidatorWorker(
            config=cfg,
            platform=platform,
            dittobench=MagicMock(),
            chain=chain,
            keypair=MagicMock(),
        )

        await worker.run_once()

        chain.get_subnet_owner_hotkey.assert_not_awaited()
        chain.put_weights.assert_awaited_once_with({miner: 1.0})

    async def test_positive_burn_still_skips_when_the_owner_read_fails(self) -> None:
        miner = "5Champion" + "x" * 39
        platform = _platform_with_ledger(jobs=[], ledger=[_entry(miner, 0.90)])
        platform.get_ledger.return_value.burn_share = 0.4
        chain = MagicMock()
        chain.get_recent_neurons = AsyncMock(
            return_value=[
                SimpleNamespace(hotkey=miner),
                SimpleNamespace(hotkey="5CurrentOwner" + "x" * 35),
            ]
        )
        chain.get_subnet_owner_hotkey = AsyncMock(side_effect=ChainError("finney down"))
        chain.put_weights = AsyncMock()
        cfg = _config()
        cfg.burn_hotkey = None
        worker = ValidatorWorker(
            config=cfg,
            platform=platform,
            dittobench=MagicMock(),
            chain=chain,
            keypair=MagicMock(),
        )

        await worker.run_once()

        chain.get_subnet_owner_hotkey.assert_awaited_once_with(cfg.netuid)
        chain.put_weights.assert_not_awaited()

    async def test_chain_registration_read_failure_leaves_weights_unchanged(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        miner = "5Miner" + "x" * 42
        platform = _platform_with_ledger(jobs=[], ledger=[_entry(miner, 0.90)])
        chain = MagicMock()
        chain.get_recent_neurons = AsyncMock(side_effect=ChainError("pylon down"))
        chain.put_weights = AsyncMock()

        worker = ValidatorWorker(
            config=_config(),
            platform=platform,
            dittobench=MagicMock(),
            chain=chain,
            keypair=MagicMock(),
        )

        with caplog.at_level("WARNING"):
            await worker.run_once()
        chain.put_weights.assert_not_awaited()
        assert "weights unchanged" in caplog.text

    async def test_stale_ledger_is_still_folded_with_warning(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        # A platform-served last-known-good (stale) ledger must still set weights —
        # the pool is durable — but log that the platform is degraded.
        ledger = [_entry("5Champion" + "x" * 39, 0.85)]
        platform = _platform_with_ledger(jobs=[], ledger=ledger)
        platform.get_ledger = AsyncMock(
            return_value=LedgerResponse(
                entries=ledger, count=len(ledger), stale=True, age_seconds=120
            )
        )
        chain = MagicMock()
        chain.put_weights = AsyncMock()

        worker = ValidatorWorker(
            config=_config(),
            platform=platform,
            dittobench=MagicMock(),
            chain=chain,
            keypair=MagicMock(),
        )
        with caplog.at_level("WARNING"):
            await worker.run_once()
        chain.put_weights.assert_awaited_once_with({"5Champion" + "x" * 39: 1.0})
        assert any("STALE" in r.message for r in caplog.records)

    async def test_stale_ledger_past_the_age_bound_is_not_submitted(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        ledger = [_entry("5Champion" + "x" * 39, 0.85)]
        platform = _platform_with_ledger(jobs=[], ledger=ledger)
        platform.get_ledger = AsyncMock(
            return_value=LedgerResponse(
                entries=ledger,
                count=len(ledger),
                stale=True,
                age_seconds=worker_mod.MAX_STALE_LEDGER_AGE_SECONDS + 1,
            )
        )
        chain = MagicMock()
        chain.put_weights = AsyncMock()

        worker = ValidatorWorker(
            config=_config(),
            platform=platform,
            dittobench=MagicMock(),
            chain=chain,
            keypair=MagicMock(),
        )
        with caplog.at_level("WARNING"):
            outcome = await worker._update_weights()
        chain.put_weights.assert_not_awaited()
        assert outcome.submitted is False
        assert outcome.weights == {}
        assert outcome.leaderboard == [("5Champion" + "x" * 39, 0.85)]
        assert any("past the" in r.message for r in caplog.records)

    async def test_stale_receipt_pin_changes_request_id_with_the_chain_epoch(
        self,
    ) -> None:
        entry = _entry("5Champion" + "x" * 39, 0.85)
        calls: list[str] = []

        async def accept(request_id: str, body: dict[str, Any]) -> dict[str, str]:
            calls.append(request_id)
            digest = hashlib.sha256(
                json.dumps(
                    body, sort_keys=True, separators=(",", ":"), allow_nan=False
                ).encode()
            ).hexdigest()
            return {"request_id": request_id, "request_digest": digest}

        def platform_for() -> MagicMock:
            platform = _platform_with_ledger(jobs=[], ledger=[entry])
            platform.get_ledger = AsyncMock(
                return_value=LedgerResponse(
                    entries=[entry],
                    count=1,
                    stale=True,
                    age_seconds=120,
                    active_bench_version=13,
                    ledger_snapshot_id=UUID("550e8400-e29b-41d4-a716-446655440000"),
                    epoch_index=12,
                    ledger_digest="ab" * 32,
                )
            )
            return platform

        async def submit_at(epoch_block: int) -> None:
            chain = MagicMock()
            chain.put_weights = AsyncMock()
            chain.put_weights_with_receipt = accept
            chain.get_last_epoch_block = AsyncMock(return_value=epoch_block)
            worker = ValidatorWorker(
                config=_config(),
                platform=platform_for(),
                dittobench=MagicMock(),
                chain=chain,
                keypair=MagicMock(),
            )
            outcome = await worker._update_weights()
            assert outcome.submitted is True
            chain.put_weights.assert_not_awaited()

        await submit_at(9_000_000)
        await submit_at(9_000_000)
        await submit_at(9_000_360)
        assert calls[0] == calls[1]
        assert calls[0] != calls[2]

    async def test_stale_receipt_pin_is_not_submitted_without_a_chain_epoch(
        self,
    ) -> None:
        entry = _entry("5Champion" + "x" * 39, 0.85)
        platform = _platform_with_ledger(jobs=[], ledger=[entry])
        platform.get_ledger = AsyncMock(
            return_value=LedgerResponse(
                entries=[entry],
                count=1,
                stale=True,
                age_seconds=120,
                ledger_snapshot_id=UUID("550e8400-e29b-41d4-a716-446655440000"),
                epoch_index=12,
                ledger_digest="ab" * 32,
            )
        )
        chain = MagicMock()
        chain.put_weights = AsyncMock()
        chain.put_weights_with_receipt = AsyncMock()
        chain.get_last_epoch_block = AsyncMock(return_value=None)
        worker = ValidatorWorker(
            config=_config(),
            platform=platform,
            dittobench=MagicMock(),
            chain=chain,
            keypair=MagicMock(),
        )

        outcome = await worker._update_weights()

        assert outcome.submitted is False
        chain.put_weights.assert_not_awaited()
        chain.put_weights_with_receipt.assert_not_awaited()

    async def test_no_permit_skips_weight_submission(self) -> None:
        # A validator hotkey without a permit must not burn an epoch submitting
        # weights the chain will reject; skip loudly instead.
        ledger = [_entry("5Champion" + "x" * 39, 0.85)]
        platform = _platform_with_ledger(jobs=[], ledger=ledger)
        chain = MagicMock()
        chain.put_weights = AsyncMock()
        chain.has_validator_permit = AsyncMock(return_value=False)

        worker = ValidatorWorker(
            config=_config(),
            platform=platform,
            dittobench=MagicMock(),
            chain=chain,
            keypair=MagicMock(),
        )
        assert (await worker.run_once()).queue_depth == 0
        chain.has_validator_permit.assert_awaited_once()
        chain.put_weights.assert_not_awaited()

    async def test_permit_check_error_fails_open(self) -> None:
        # A flaky metagraph read must not wedge weight-setting; proceed and let
        # the chain enforce.
        ledger = [_entry("5Champion" + "x" * 39, 0.85)]
        platform = _platform_with_ledger(jobs=[], ledger=ledger)
        chain = MagicMock()
        chain.put_weights = AsyncMock()
        chain.has_validator_permit = AsyncMock(side_effect=ChainError("pylon down"))

        worker = ValidatorWorker(
            config=_config(),
            platform=platform,
            dittobench=MagicMock(),
            chain=chain,
            keypair=MagicMock(),
        )
        assert (await worker.run_once()).queue_depth == 0
        chain.put_weights.assert_awaited_once()

    async def test_stake_below_minimum_skips_weight_submission(self) -> None:
        # With VALIDATOR_MIN_STAKE_TAO set, a demonstrably short stake must not
        # burn an epoch on a guaranteed chain rejection.
        ledger = [_entry("5Champion" + "x" * 39, 0.85)]
        platform = _platform_with_ledger(jobs=[], ledger=ledger)
        cfg = _config()
        cfg.min_stake_tao = 1000.0
        chain = MagicMock()
        chain.put_weights = AsyncMock()
        chain.has_validator_permit = AsyncMock(return_value=True)
        chain.get_stake_tao = AsyncMock(return_value=10.0)

        worker = ValidatorWorker(
            config=cfg,
            platform=platform,
            dittobench=MagicMock(),
            chain=chain,
            keypair=MagicMock(),
        )
        assert (await worker.run_once()).queue_depth == 0
        chain.get_stake_tao.assert_awaited_once()
        chain.put_weights.assert_not_awaited()

    async def test_stake_above_minimum_sets_weights(self) -> None:
        ledger = [_entry("5Champion" + "x" * 39, 0.85)]
        platform = _platform_with_ledger(jobs=[], ledger=ledger)
        cfg = _config()
        cfg.min_stake_tao = 1000.0
        chain = MagicMock()
        chain.put_weights = AsyncMock()
        chain.has_validator_permit = AsyncMock(return_value=True)
        chain.get_stake_tao = AsyncMock(return_value=5000.0)

        worker = ValidatorWorker(
            config=cfg,
            platform=platform,
            dittobench=MagicMock(),
            chain=chain,
            keypair=MagicMock(),
        )
        assert (await worker.run_once()).queue_depth == 0
        chain.put_weights.assert_awaited_once_with({"5Champion" + "x" * 39: 1.0})

    async def test_stake_check_error_fails_open(self) -> None:
        # Same fail-open posture as the permit check: a flaky read proceeds.
        ledger = [_entry("5Champion" + "x" * 39, 0.85)]
        platform = _platform_with_ledger(jobs=[], ledger=ledger)
        cfg = _config()
        cfg.min_stake_tao = 1000.0
        chain = MagicMock()
        chain.put_weights = AsyncMock()
        chain.has_validator_permit = AsyncMock(return_value=True)
        chain.get_stake_tao = AsyncMock(side_effect=ChainError("pylon down"))

        worker = ValidatorWorker(
            config=cfg,
            platform=platform,
            dittobench=MagicMock(),
            chain=chain,
            keypair=MagicMock(),
        )
        assert (await worker.run_once()).queue_depth == 0
        chain.put_weights.assert_awaited_once()

    async def test_ledger_fetch_failure_leaves_weights_untouched(self) -> None:
        from ditto.validator.errors import PlatformError

        platform = _platform_with_ledger(jobs=[], ledger=[])
        platform.get_ledger = AsyncMock(side_effect=PlatformError("ledger 503"))
        chain = MagicMock()
        chain.put_weights = AsyncMock()

        worker = ValidatorWorker(
            config=_config(),
            platform=platform,
            dittobench=MagicMock(),
            chain=chain,
            keypair=MagicMock(),
        )
        assert (await worker.run_once()).queue_depth == 0
        chain.put_weights.assert_not_awaited()

    async def test_put_weights_gives_up_after_max_attempts(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(worker_mod, "_WEIGHT_SET_RETRY_SECONDS", 0.0)
        ledger = [_entry("5Champion" + "x" * 39, 0.85)]
        platform = _platform_with_ledger(jobs=[], ledger=ledger)
        chain = MagicMock()
        chain.put_weights = AsyncMock(side_effect=ChainError("down"))

        worker = ValidatorWorker(
            config=_config(),
            platform=platform,
            dittobench=MagicMock(),
            chain=chain,
            keypair=MagicMock(),
        )
        # Must not raise — the durable ledger means next epoch retries.
        await worker.run_once()
        assert chain.put_weights.await_count == worker_mod._WEIGHT_SET_ATTEMPTS


class TestRetryBackoff:
    def test_rate_limit_backoff_uses_block_time_base(self) -> None:
        # A rate-limit rejection retried inside the same block is a guaranteed
        # second rejection, so it backs off from a full block time.
        err = ChainError("subtensor returned: SettingWeightsTooFast")
        delays = [worker_mod._retry_delay_seconds(a, err) for a in (1, 2)]
        assert delays == [12.0, 24.0]


class TestChainCadenceFloor:
    def _worker(self, chain: MagicMock) -> ValidatorWorker:
        return ValidatorWorker(
            config=_config(),
            platform=MagicMock(),
            dittobench=MagicMock(),
            chain=chain,
            keypair=MagicMock(),
        )

    async def test_floor_uses_full_commit_reveal_tempo(self) -> None:
        chain = MagicMock()
        chain.get_weights_rate_limit = AsyncMock(return_value=100)
        chain.get_tempo = AsyncMock(return_value=360)
        assert await self._worker(chain)._chain_min_epoch_seconds() == 4320.0

    @staticmethod
    def _anchored_chain(
        *, last_update: int, head: int, rate_limit: int | None = 100
    ) -> MagicMock:
        # Live SN118 shape: epoch 25025 stepped at 9032389, tempo 360, rate
        # limit 100 blocks, so the next boundary is 9032749.
        chain = MagicMock()
        chain.get_last_update_block = AsyncMock(return_value=last_update)
        chain.get_latest_block = AsyncMock(return_value=SimpleNamespace(number=head))
        chain.get_last_epoch_block = AsyncMock(return_value=9_032_389)
        chain.get_tempo = AsyncMock(return_value=360)
        chain.get_weights_rate_limit = AsyncMock(return_value=rate_limit)
        return chain

    async def test_anchored_window_defers_a_boundary_straddling_commit(self) -> None:
        # Six blocks before the boundary a fresh commit could be included on
        # the far side, where Pylon's task would be expired. Wait for the next
        # anchor instead of creating a doomed task.
        chain = self._anchored_chain(last_update=9_032_100, head=9_032_745)
        assert await self._worker(chain)._seconds_until_weight_window(4320.0) == (
            (9_032_389 + 360 + 270 - 9_032_745) * 12.0
        )
        chain = self._anchored_chain(last_update=9_032_100, head=9_032_742)
        assert await self._worker(chain)._seconds_until_weight_window(4320.0) == 0.0

    async def test_anchored_window_never_undercuts_the_chain_rate_limit(self) -> None:
        # A late previous-epoch commit at 9032380 forbids another before
        # 9032480; with offset 0 the anchor 9032389 alone would be too fast.
        # The offset is a fleet constant, so the test pins it rather than
        # configuring it.
        with patch.object(worker_mod, "_WEIGHT_COMMIT_OFFSET_BLOCKS", 0):
            chain = self._anchored_chain(last_update=9_032_380, head=9_032_400)
            assert await self._worker(chain)._seconds_until_weight_window(4320.0) == (
                (9_032_380 + 100 + 1 - 9_032_400) * 12.0
            )
            # A hotkey that never set weights has LastUpdate 0 and no rate floor.
            chain = self._anchored_chain(last_update=0, head=9_032_400)
            assert await self._worker(chain)._seconds_until_weight_window(4320.0) == 0.0

    async def test_unusable_anchor_or_offset_keeps_the_last_update_cadence(
        self,
    ) -> None:
        # 1300 - 1000 elapsed of a 360-block cadence: 60 left plus one block.
        chain = self._anchored_chain(last_update=1_000, head=1_300)
        chain.get_last_epoch_block = AsyncMock(return_value=None)
        assert await self._worker(chain)._seconds_until_weight_window(4320.0) == 732.0
        chain = self._anchored_chain(last_update=1_000, head=1_300)
        chain.get_last_epoch_block = AsyncMock(side_effect=ChainError("down"))
        assert await self._worker(chain)._seconds_until_weight_window(4320.0) == 732.0
        chain = self._anchored_chain(last_update=1_000, head=1_300)
        chain.get_tempo = AsyncMock(return_value=None)
        assert await self._worker(chain)._seconds_until_weight_window(4320.0) == 732.0
        # An anchor ahead of the observed head is a stale or inconsistent read.
        chain = self._anchored_chain(last_update=1_000, head=1_300)
        chain.get_last_epoch_block = AsyncMock(return_value=1_301)
        assert await self._worker(chain)._seconds_until_weight_window(4320.0) == 732.0
        # A tempo so short that the fixed offset lands inside the inclusion
        # margin cannot be honoured inside one epoch.
        chain = self._anchored_chain(last_update=1_000, head=1_300)
        chain.get_last_epoch_block = AsyncMock(return_value=1_000)
        chain.get_tempo = AsyncMock(return_value=276)
        assert await self._worker(chain)._seconds_until_weight_window(4320.0) == 732.0

    async def test_due_or_unobservable_window_never_blocks_liveness(self) -> None:
        due_chain = MagicMock()
        due_chain.get_last_update_block = AsyncMock(return_value=1_000)
        due_chain.get_latest_block = AsyncMock(
            return_value=SimpleNamespace(number=1_360)
        )
        due_chain.get_last_epoch_block = AsyncMock(return_value=None)
        assert await self._worker(due_chain)._seconds_until_weight_window(4320.0) == 0.0

        unavailable_chain = MagicMock()
        unavailable_chain.get_last_update_block = AsyncMock(
            side_effect=ChainError("pylon down")
        )
        unavailable_chain.get_latest_block = AsyncMock()
        assert (
            await self._worker(unavailable_chain)._seconds_until_weight_window(4320.0)
            == 0.0
        )

    async def test_missing_read_method_falls_back_to_config(self) -> None:
        # A sink without the hyperparameter reads (older setter) keeps the
        # configured cadence: floor 0 means max() picks epoch_seconds.
        chain = MagicMock(spec=["put_weights"])
        assert await self._worker(chain)._chain_min_epoch_seconds() == 0.0

    async def test_read_error_falls_back_to_config(self) -> None:
        chain = MagicMock()
        chain.get_weights_rate_limit = AsyncMock(side_effect=ChainError("down"))
        assert await self._worker(chain)._chain_min_epoch_seconds() == 0.0

    async def test_non_numeric_read_falls_back_to_config(self) -> None:
        # A sink returning garbage must fail open, not crash the loop at boot.
        chain = MagicMock()
        chain.get_weights_rate_limit = AsyncMock(return_value=object())
        assert await self._worker(chain)._chain_min_epoch_seconds() == 0.0


class TestIndependentWeightLoop:
    async def test_weight_loop_restarts_after_an_unexpected_crash(self) -> None:
        config = _config()
        config.sweep_seconds = 0.001
        worker = ValidatorWorker(
            config=config,
            platform=MagicMock(),
            dittobench=MagicMock(),
            chain=MagicMock(),
            keypair=MagicMock(),
        )
        stop = asyncio.Event()
        calls = 0

        async def crash_then_stop(*_args: object, **_kwargs: object) -> None:
            nonlocal calls
            calls += 1
            if calls == 1:
                raise RuntimeError("unexpected weight-loop bug")
            stop.set()

        worker._run_weight_epochs = crash_then_stop  # type: ignore[method-assign]

        await asyncio.wait_for(worker._run_weights_forever(stop), timeout=5)

        assert calls == 2

    def _restart_worker(self) -> ValidatorWorker:
        config = _config()
        config.sweep_seconds = 30.0
        config.epoch_seconds = 3600.0
        worker = ValidatorWorker(
            config=config,
            platform=MagicMock(),
            dittobench=MagicMock(),
            chain=MagicMock(),
            keypair=MagicMock(),
        )
        worker._chain_min_epoch_seconds = AsyncMock(return_value=0.0)  # type: ignore[method-assign]
        return worker

    async def test_weight_restart_holds_the_full_epoch_despite_a_short_chain_guard(
        self,
    ) -> None:
        worker = self._restart_worker()
        worker._local_resubmit_guard_seconds = AsyncMock(return_value=600.0)  # type: ignore[method-assign]
        worker._last_weight_attempt_at = time.monotonic() - 100.0

        delay = await worker._weight_restart_delay()

        assert 3499.0 <= delay <= 3500.0

    async def test_post_submit_wait_holds_the_local_floor_without_a_ledger_read(
        self,
    ) -> None:
        platform = MagicMock()
        platform.get_ledger = AsyncMock()
        worker = ValidatorWorker(
            config=_config(),
            platform=platform,
            dittobench=MagicMock(),
            chain=MagicMock(),
            keypair=MagicMock(),
        )
        worker._seconds_until_weight_window = AsyncMock(return_value=0.0)  # type: ignore[method-assign]
        worker._local_resubmit_guard_seconds = AsyncMock(return_value=0.03)  # type: ignore[method-assign]

        started = time.monotonic()
        await worker._wait_for_weight_window(
            asyncio.Event(),
            epoch_seconds=0.03,
            drain_requested=None,
        )

        assert time.monotonic() - started >= 0.02
        platform.get_ledger.assert_not_awaited()

    async def test_drain_ack_waits_for_active_weight_update(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        weight_started = asyncio.Event()
        release_weight = asyncio.Event()
        stop = asyncio.Event()
        drain = asyncio.Event()
        config = _config()
        config.sweep_seconds = 0.001
        worker = ValidatorWorker(
            config=config,
            platform=MagicMock(),
            dittobench=MagicMock(),
            chain=MagicMock(),
            keypair=MagicMock(),
        )
        worker.run_once = AsyncMock(return_value=0)  # type: ignore[method-assign]
        worker._chain_min_epoch_seconds = AsyncMock(return_value=0.0)  # type: ignore[method-assign]
        worker._seconds_until_weight_window = AsyncMock(return_value=0.0)  # type: ignore[method-assign]

        async def blocked_weight_update() -> worker_mod._WeightOutcome:
            weight_started.set()
            await release_weight.wait()
            return worker_mod._WeightOutcome(submitted=True)

        worker._update_weights = blocked_weight_update  # type: ignore[method-assign]
        worker._observe_onchain_weight_state = AsyncMock(return_value=(1, 2))  # type: ignore[method-assign]
        worker._report_heartbeat = AsyncMock()  # type: ignore[method-assign]
        states: list[str] = []
        monkeypatch.setattr(
            worker_mod,
            "write_update_state",
            lambda state, **_kwargs: states.append(state),
        )

        task = asyncio.create_task(worker.run_forever(stop, drain_requested=drain))
        await asyncio.wait_for(weight_started.wait(), timeout=1)
        drain.set()
        for _ in range(10):
            await asyncio.sleep(0)
        assert "drained" not in states

        release_weight.set()
        for _ in range(100):
            if "drained" in states:
                break
            await asyncio.sleep(0.001)
        assert "drained" in states
        drain.clear()
        stop.set()
        await asyncio.wait_for(task, timeout=1)

    async def test_failed_sweep_rewrites_stale_platform_acceptance(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        stop = asyncio.Event()
        worker = ValidatorWorker(
            config=_config(),
            platform=MagicMock(),
            dittobench=MagicMock(),
            chain=MagicMock(),
            keypair=MagicMock(),
        )
        worker._platform_accepted = True
        worker.run_once = AsyncMock(side_effect=RuntimeError("boom"))  # type: ignore[method-assign]
        worker._chain_min_epoch_seconds = AsyncMock(return_value=0.0)  # type: ignore[method-assign]
        worker._seconds_until_weight_window = AsyncMock(return_value=0.0)  # type: ignore[method-assign]

        async def report_heartbeat(state: str, **_: object) -> bool:
            if state == "error":
                worker._platform_accepted = False
                stop.set()
            return worker._platform_accepted

        worker._report_heartbeat = report_heartbeat  # type: ignore[assignment]
        states: list[tuple[str, bool]] = []
        monkeypatch.setattr(
            worker_mod,
            "write_update_state",
            lambda state, **kwargs: states.append(
                (state, bool(kwargs.get("platform_accepted")))
            ),
        )

        await asyncio.wait_for(worker.run_forever(stop), timeout=1)

        assert ("ready", True) in states
        assert ("working", False) in states


class TestConfirmAndSubmit:
    """P4: the re-score confirmation over K common seeds submits exactly ONE
    signed score (the median-composite run) carrying every per-seed composite."""

    def _seeded_report(self, seed: int, composite: float) -> ScoreReport:
        r = _report(f"run-{seed}", composite)
        return r.model_copy(update={"seed": seed})

    async def _worker(self, dittobench: MagicMock, platform: MagicMock) -> Any:
        keypair = MagicMock()
        keypair.sign = MagicMock(return_value=b"\x01" * 64)
        return ValidatorWorker(
            config=_config(),
            platform=platform,
            dittobench=dittobench,
            chain=MagicMock(),
            keypair=keypair,
        )

    async def test_single_surviving_seed_has_no_confirmations(self) -> None:
        # If all but one seed fail, this degrades to a plain single-seed submit
        # (no confirmation_composites, so the fold uses the raw composite).
        agent_id = uuid4()

        async def _score(**kw: Any) -> ScoreReport:
            if kw["seed"] == 20:
                return self._seeded_report(20, 0.75).model_copy(
                    update={"bench_version": 8, "details": {"bench_version": 8}}
                )
            raise worker_mod.DittobenchError("boom")

        dittobench = MagicMock()
        dittobench.score_tarball = AsyncMock(side_effect=_score)
        dittobench.last_details = None
        platform = _platform_with_ledger(jobs=[], ledger=[])
        platform.get_artifact = AsyncMock(
            return_value=ArtifactResponse(
                agent_id=agent_id,
                sha256="ab" * 32,
                download_url="https://signed.example/x.tar.gz",
                expires_at=datetime.now(UTC),
                bench_version=8,
                screening_policy_version=9,
                screened_image_url="https://signed.example/image.tar",
                screened_image_sha256="12" * 32,
                screened_image_size_bytes=123,
                screened_image_id="sha256:" + "34" * 32,
                screened_image_ref=(
                    "ditto-screen/550e8400-e29b-41d4-a716-446655440000:latest"
                ),
            )
        )
        w = await self._worker(dittobench, platform)
        report = await w._confirm_and_submit(
            agent_id,
            "ab" * 32,
            "5Miner" + "x" * 42,
            bench_version=8,
            seeds=[10, 20, 30],
        )
        assert platform.submit_score.await_count == 1
        assert report is not None
        assert report.composite == 0.75
        assert report.confirmation_composites is None

    async def test_all_seeds_fail_returns_none_and_submits_nothing(self) -> None:
        agent_id = uuid4()
        dittobench = MagicMock()
        dittobench.score_tarball = AsyncMock(
            side_effect=worker_mod.DittobenchError("boom")
        )
        dittobench.last_details = None
        platform = _platform_with_ledger(jobs=[], ledger=[])
        platform.get_artifact = AsyncMock(
            return_value=ArtifactResponse(
                agent_id=agent_id,
                sha256="ab" * 32,
                download_url="https://signed.example/x.tar.gz",
                expires_at=datetime.now(UTC),
                bench_version=7,
                screening_policy_version=9,
                screened_image_url="https://signed.example/image.tar",
                screened_image_sha256="12" * 32,
                screened_image_size_bytes=123,
                screened_image_id="sha256:" + "34" * 32,
                screened_image_ref=(
                    "ditto-screen/550e8400-e29b-41d4-a716-446655440000:latest"
                ),
            )
        )
        w = await self._worker(dittobench, platform)
        out = await w._confirm_and_submit(
            agent_id,
            "ab" * 32,
            "5Miner" + "x" * 42,
            bench_version=7,
            seeds=[10, 20, 30],
        )
        assert out is None
        platform.submit_score.assert_not_awaited()

    async def test_multi_seed_submit_carries_the_worst_seeds_memory(self) -> None:
        """SN-500: the submission reports the heaviest seed, failed or not."""
        agent_id = uuid4()
        mib = 1 << 20

        def _memory(p95: int, peak: int) -> HarnessMemoryTelemetry:
            return HarnessMemoryTelemetry(
                peak_bytes=peak * mib,
                p50_bytes=100 * mib,
                p95_bytes=p95 * mib,
                samples=10,
                sampled_seconds=20.0,
                limit_bytes=2048 * mib,
            )

        by_run = {"run-10": _memory(300, 320), "run-20": _memory(500, 520)}
        failed = worker_mod.DittobenchError("seed 30 died")
        failed.harness_memory = _memory(900, 1000)

        async def _score(**kw: Any) -> ScoreReport:
            if kw["seed"] == 30:
                raise failed
            composite = {10: 0.8, 20: 0.7}[kw["seed"]]
            return self._seeded_report(kw["seed"], composite).model_copy(
                update={"bench_version": 8, "details": {"bench_version": 8}}
            )

        dittobench = MagicMock()
        dittobench.score_tarball = AsyncMock(side_effect=_score)
        # Consumes like the real client: once, then None.
        dittobench.take_harness_memory = MagicMock(
            side_effect=lambda run_id: by_run.pop(run_id, None)
        )
        dittobench.last_details = None
        platform = _platform_with_ledger(jobs=[], ledger=[])
        platform.get_artifact = AsyncMock(
            return_value=ArtifactResponse(
                agent_id=agent_id,
                sha256="ab" * 32,
                download_url="https://signed.example/x.tar.gz",
                expires_at=datetime.now(UTC),
                bench_version=8,
                screening_policy_version=9,
                screened_image_url="https://signed.example/image.tar",
                screened_image_sha256="12" * 32,
                screened_image_size_bytes=123,
                screened_image_id="sha256:" + "34" * 32,
                screened_image_ref=(
                    "ditto-screen/550e8400-e29b-41d4-a716-446655440000:latest"
                ),
            )
        )
        w = await self._worker(dittobench, platform)
        await w._confirm_and_submit(
            agent_id,
            "ab" * 32,
            "5Miner" + "x" * 42,
            bench_version=8,
            seeds=[10, 20, 30],
        )

        assert platform.submit_score.await_count == 1
        submitted = platform.submit_score.await_args.kwargs["harness_memory"]
        assert submitted.p95_bytes == 900 * mib
        # Every scored seed's cached entry was consumed, not left to evict.
        assert by_run == {}

    def test_worst_seed_memory_orders_by_p95_then_peak(self) -> None:
        mib = 1 << 20

        def _memory(p95: int, peak: int) -> HarnessMemoryTelemetry:
            return HarnessMemoryTelemetry(
                peak_bytes=peak * mib,
                p50_bytes=50 * mib,
                p95_bytes=p95 * mib,
                samples=1,
                sampled_seconds=1.0,
            )

        assert worker_mod.worst_seed_memory([]) is None
        tie = [_memory(400, 410), _memory(400, 450), _memory(300, 900)]
        worst = worker_mod.worst_seed_memory(tie)
        assert worst is not None and worst.peak_bytes == 450 * mib


class TestTranscriptPublication:
    """Offline reproducibility (v3 finding 3): the worker binds a declared
    transcript digest into the score signature and publishes the held bytes
    after the score is accepted — best-effort, never unwinding the score."""

    _DIGEST = "cd" * 32

    def _report_with_transcript(self) -> ScoreReport:
        report = _report("run_t", 0.9)
        return report.model_copy(
            update={
                "bench_version": 3,
                "details": {
                    "bench_version": 3,
                    "transcript_sha256": self._DIGEST,
                },
            }
        )

    async def test_transcript_publication_failure_never_unwinds_score(self) -> None:
        platform = _platform_with_ledger(jobs=[], ledger=[])
        platform.submit_transcript = AsyncMock(
            side_effect=PlatformError("digest mismatch")
        )
        dittobench = MagicMock()
        dittobench.take_transcript = MagicMock(return_value=b'{"cases":[]}')
        worker = ValidatorWorker(
            config=_config(),
            platform=platform,
            dittobench=dittobench,
            chain=MagicMock(),
            keypair=MagicMock(sign=MagicMock(return_value=b"\x01" * 64)),
        )

        report = await worker._submit_report(
            uuid4(), "5MinerA" + "x" * 41, self._report_with_transcript()
        )
        assert report.composite == 0.9
        platform.submit_score.assert_awaited_once()


class TestContestedDethroneConfirmation:
    """Near-band crown contests re-score the whole contested set on common CRN
    seeds so the fold decides on the paired statistic instead of seed luck."""

    def _seeded_report(self, seed: int, composite: float) -> ScoreReport:
        r = _report(f"run-{seed}", composite)
        return r.model_copy(update={"seed": seed})

    def _worker(self, dittobench: MagicMock, platform: MagicMock) -> ValidatorWorker:
        cfg = _config()
        cfg.koth_confirmation_seeds = 3
        return ValidatorWorker(
            config=cfg,
            platform=platform,
            dittobench=dittobench,
            chain=MagicMock(),
            keypair=MagicMock(sign=MagicMock(return_value=b"\x01" * 64)),
        )

    async def test_settled_champion_not_rescored_for_fresh_entrant(self) -> None:
        # The champion already carries its anchored seeds; a fresh in-band
        # entrant must be confirmed WITHOUT re-running the champion (the
        # O(1)-per-entrant guard against confirmation amplification).
        from ditto.validator.crn import confirmation_seeds

        champ_id = _entry("5A" + "a" * 44, 0.80).agent_id
        seeds = confirmation_seeds([str(champ_id)], version=8, count=3)
        champ = _entry("5A" + "a" * 44, 0.80, agent_id=champ_id).model_copy(
            update={
                "bench_version": 8,
                "confirmation_seeds": seeds,
                "confirmation_composites": [0.80, 0.80, 0.80],
            }
        )
        entrant = _entry(
            "5C" + "c" * 44, 0.795, first_seen=_T0 + timedelta(minutes=2)
        ).model_copy(update={"bench_version": 8})

        async def _score(**kw: Any) -> ScoreReport:
            return self._seeded_report(kw["seed"], 0.79)

        dittobench = MagicMock()
        dittobench.score_tarball = AsyncMock(side_effect=_score)
        dittobench.last_details = {}
        platform = _platform_with_ledger(jobs=[], ledger=[])
        platform.get_artifact = AsyncMock(
            return_value=ArtifactResponse(
                agent_id=entrant.agent_id,
                sha256="ab" * 32,
                download_url="https://signed.example/x.tar.gz",
                expires_at=datetime.now(UTC),
                bench_version=8,
                screening_policy_version=9,
                screened_image_url="https://signed.example/image.tar",
                screened_image_sha256="12" * 32,
                screened_image_size_bytes=123,
                screened_image_id="sha256:" + "34" * 32,
                screened_image_ref=(
                    "ditto-screen/550e8400-e29b-41d4-a716-446655440000:latest"
                ),
            )
        )
        w = self._worker(dittobench, platform)

        await w._confirm_contested_dethrone(
            LedgerResponse(entries=[champ, entrant], active_bench_version=8, count=2)
        )

        # Only the entrant runs (3 seeds, 1 submission); the champion is untouched.
        assert dittobench.score_tarball.await_count == 3
        assert platform.submit_score.await_count == 1
        submitted_agent = platform.submit_score.await_args.args[0]
        assert submitted_agent == entrant.agent_id

    async def test_clear_lead_runs_nothing(self) -> None:
        champ = _entry("5A" + "a" * 44, 0.80)
        laggard = _entry("5B" + "b" * 44, 0.60, first_seen=_T0 + timedelta(minutes=1))

        dittobench = MagicMock()
        dittobench.score_tarball = AsyncMock()
        platform = _platform_with_ledger(jobs=[], ledger=[])
        w = self._worker(dittobench, platform)

        await w._confirm_contested_dethrone(
            LedgerResponse(entries=[champ, laggard], active_bench_version=8, count=2)
        )

        dittobench.score_tarball.assert_not_awaited()
        platform.submit_score.assert_not_awaited()


class TestResourceConstrainedAdmission:
    """A host past its own ceilings declines work -- visibly, not silently.

    The failure mode this guards against is the one that already cost a day on
    this subnet (#274 / platform #496): a validator that simply goes quiet is
    indistinguishable from one that is free. So a constrained worker keeps
    heartbeating, keeps advertising how many slots it has, and says *why* it is
    idle -- it just offers none of them.
    """

    @staticmethod
    def _collector(*, cpu: int = 0, memory: int = 0, disk: int = 0) -> MagicMock:
        collector = MagicMock()
        collector.collect = MagicMock(
            return_value=SystemMetrics(
                collected_at=int(datetime.now(UTC).timestamp()),
                cpu_percent=cpu,
                memory_percent=memory,
                disk_percent=disk,
                docker=DockerHealth(
                    status="healthy", running_containers=1, unhealthy_containers=0
                ),
            )
        )
        return collector

    def _worker(
        self, *, collector: MagicMock, ceilings: ResourceCeilings | None = None
    ) -> tuple[ValidatorWorker, MagicMock]:
        platform = _platform_with_ledger(jobs=[], ledger=[])
        platform.request_job = AsyncMock(return_value=None)
        config = _config()
        config.benchmark_capacity = 4
        config.resource_ceilings = ceilings or DEFAULT_RESOURCE_CEILINGS
        dittobench = MagicMock()
        dittobench.full_run_capacity = 4
        dittobench.preflight = AsyncMock()
        worker = ValidatorWorker(
            config=config,
            platform=platform,
            dittobench=dittobench,
            chain=MagicMock(),
            keypair=MagicMock(sign=MagicMock(return_value=b"\x01" * 64)),
            system_metrics=collector,
        )
        return worker, platform

    def test_host_memory_admits_only_caps_that_fit(self) -> None:
        """Sum of harness caps must fit host memory less the reserve.

        Eight 8 GiB caps on a 16 GiB host let two in-cap harnesses exhaust the
        host together; the kernel then kills one for a fault it did not commit.
        """
        collector = self._collector()
        collector.host_specs = MagicMock(
            return_value=HostSpecs(
                cpu_count=8,
                memory_total_mib=16_000,
                disk_total_gib=100,
                architecture="x86_64",
            )
        )
        worker, _ = self._worker(collector=collector)
        worker._sandbox_memory_limit_mib = 8192
        # (16000 - 1024 reserve) // 8192 = 1 of 4 configured slots.
        assert len(worker._available_slots()) == 1
        worker._sandbox_memory_limit_mib = 3072
        assert len(worker._available_slots()) == 4
        # A host that fits one cap plus 1 GiB keeps one slot whatever the
        # reserve, so it stays in the canonical quorum.
        worker._sandbox_memory_limit_mib = 8192
        worker._resource_ceilings = dataclasses.replace(
            worker._resource_ceilings, host_memory_reserve_mib=8192
        )
        assert len(worker._available_slots()) == 1

    def _memory_host(self, memory_total_mib: int) -> ValidatorWorker:
        collector = self._collector()
        collector.host_specs = MagicMock(
            return_value=HostSpecs(
                cpu_count=4,
                memory_total_mib=memory_total_mib,
                disk_total_gib=200,
                architecture="x86_64",
            )
        )
        worker, _ = self._worker(collector=collector)
        worker._sandbox_memory_limit_mib = 8192
        return worker

    async def test_a_running_lease_keeps_its_cap_after_the_live_cap_drops(
        self, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
    ) -> None:
        """Lowering the cap must not over-admit around a lease issued above it.

        32,099 MiB host, one lease running at 8192 MiB, live cap lowered to
        4096: 8192 + 5 x 4096 fits in 31,075 MiB, a seventh slot would not.
        Sizing every slot at the new cap would claim 7.
        """
        worker = self._memory_host(32099)
        monkeypatch.setattr(worker, "_publish_benchmark_progress", AsyncMock())
        token = worker_mod._CURRENT_SLOT.set("slot-0")
        try:
            lease = SimpleNamespace(
                benchmark_runtime=SimpleNamespace(sandbox_memory_limit_mib=8192)
            )
            await worker._begin_active_ticket(
                uuid4(),
                datetime.now(UTC) + timedelta(hours=1),
                18,
                memory_limit_mib=worker_mod._lease_memory_limit_mib(lease),
            )
            assert worker._slots["slot-0"].memory_limit_mib == 8192
            with caplog.at_level(logging.WARNING, logger=worker_mod.logger.name):
                worker._adopt_live_sandbox_cap(4096)
                assert worker._memory_admitted_slots() == 6
            # Configured 4 at 4096 fit a clean host, so the log is only about
            # what the older lease holds: there is no hardware to add.
            assert not [
                record
                for record in caplog.records
                if "host memory admits" in record.getMessage()
            ]
            worker._clear_active_ticket()
            assert worker._slots["slot-0"].memory_limit_mib is None
            # The lease ended: every slot is sized at the live cap again.
            assert worker._memory_admitted_slots() == 7
        finally:
            worker_mod._CURRENT_SLOT.reset(token)

    def test_heartbeat_reply_resizes_admission_to_the_live_cap(self) -> None:
        """A host admitting no slot gets no lease; the heartbeat must tell it."""
        worker = self._memory_host(7934)
        assert worker._available_slots() == set()
        worker._adopt_live_sandbox_cap(6144)
        assert worker._sandbox_memory_limit_mib == 6144
        assert len(worker._available_slots()) == 1
        # Not answered, or nonsense from a fake, keeps the cap last seen.
        for unanswered in (None, MagicMock(), True, 0):
            worker._adopt_live_sandbox_cap(unanswered)  # type: ignore[arg-type]
            assert worker._sandbox_memory_limit_mib == 6144

    async def test_a_heartbeat_reply_cap_reaches_the_next_capacity_snapshot(
        self,
    ) -> None:
        worker = self._memory_host(7934)
        submit = AsyncMock(
            return_value=ValidatorHeartbeatResponse(
                accepted=True,
                seen_at=datetime.now(UTC),
                leases=None,
                sandbox_memory_limit_mib=6144,
            )
        )
        worker._platform.submit_heartbeat = submit  # type: ignore[method-assign]

        await worker.run_once(set_weights=False)

        final = submit.await_args_list[-1].args[0]
        assert final.benchmark_capacity is not None
        # Advertised at 8192 MiB as nothing; at the live 6144 MiB, one slot.
        assert final.benchmark_capacity.healthy_slots == ["slot-0"]

    async def test_nearly_exhausted_memory_declines_the_same_way(self) -> None:
        worker, platform = self._worker(collector=self._collector(memory=95))

        await worker.run_once(set_weights=False)

        platform.request_job.assert_not_awaited()
        final = platform.submit_heartbeat.await_args_list[-1].args[0]
        assert final.benchmark_capacity is not None
        assert final.benchmark_capacity.admission == "resource_constrained"

    async def test_recovery_needs_no_restart(self) -> None:
        collector = self._collector(disk=95)
        worker, platform = self._worker(collector=collector)

        await worker.run_once(set_weights=False)
        platform.request_job.assert_not_awaited()

        collector.collect.return_value = SystemMetrics(
            collected_at=int(datetime.now(UTC).timestamp()),
            cpu_percent=0,
            memory_percent=20,
            disk_percent=45,
            docker=DockerHealth(
                status="healthy", running_containers=1, unhealthy_containers=0
            ),
        )
        await worker.run_once(set_weights=False)

        assert platform.request_job.await_count == 4
        final = platform.submit_heartbeat.await_args_list[-1].args[0]
        assert final.benchmark_capacity is not None
        assert final.benchmark_capacity.admission == "accepting"

    async def test_a_collector_failure_never_stops_the_validator(self) -> None:
        """psutil hiccupping must not be read as a full disk."""
        collector = MagicMock()
        collector.collect = MagicMock(side_effect=OSError("/proc unavailable"))
        worker, platform = self._worker(collector=collector)

        await worker.run_once(set_weights=False)

        assert platform.request_job.await_count == 4
        final = platform.submit_heartbeat.await_args_list[-1].args[0]
        assert final.benchmark_capacity is not None
        assert final.benchmark_capacity.admission == "accepting"

    async def test_a_drain_outranks_a_resource_decline(self) -> None:
        """Both stop work; the deliberate one must be what the fleet view says."""
        worker, platform = self._worker(collector=self._collector(disk=100))
        drain = asyncio.Event()
        drain.set()

        await worker.run_once(set_weights=False, drain_requested=drain)

        final = platform.submit_heartbeat.await_args_list[-1].args[0]
        assert final.benchmark_capacity is not None
        assert final.benchmark_capacity.admission == "draining"


async def test_weight_epoch_refreshes_an_active_heartbeat_before_the_ledger_read() -> (
    None
):
    """Busy slots must not let the treasury ledger read follow a stale heartbeat.

    The weight loop keeps the ``running_benchmark`` state while a benchmark is
    active. It used to skip the heartbeat entirely then, so a lane that stopped
    heartbeating left Platform's managed fleet gate refusing the ledger (428).
    """
    worker = ValidatorWorker(
        config=_config(),
        platform=MagicMock(),
        dittobench=MagicMock(),
        chain=MagicMock(),
        keypair=MagicMock(),
    )
    stop = asyncio.Event()
    order: list[str] = []
    worker._active_agent_id = uuid4()
    worker._chain_min_epoch_seconds = AsyncMock(return_value=0.0)  # type: ignore[method-assign]
    worker._seconds_until_weight_window = AsyncMock(return_value=0.0)  # type: ignore[method-assign]
    worker._observe_onchain_weight_state = AsyncMock(return_value=(None, None))  # type: ignore[method-assign]

    async def emit_active() -> bool:
        order.append("active_heartbeat")
        return True

    async def report(state: str, **_kwargs: object) -> bool:
        order.append(state)
        return True

    from ditto.validator.worker import _WeightOutcome

    async def update() -> _WeightOutcome:
        order.append("ledger")
        stop.set()
        return _WeightOutcome()

    worker._emit_active_heartbeat = emit_active  # type: ignore[method-assign]
    worker._report_heartbeat = report  # type: ignore[method-assign]
    worker._update_weights = update  # type: ignore[method-assign]
    worker._sleep_or_stop_or_drain = AsyncMock()  # type: ignore[method-assign]

    await worker._run_weight_epochs(stop)

    assert order[:2] == ["active_heartbeat", "ledger"]
    assert "updating_weights" not in order


def _stale_gate() -> PlatformHeartbeatRequiredError:
    return PlatformHeartbeatRequiredError(
        "job request rejected (428): validator heartbeat is stale"
    )


def _heartbeat_worker(platform: MagicMock, *, slots: int = 1) -> ValidatorWorker:
    config = _config()
    config.benchmark_capacity = slots
    dittobench = MagicMock()
    dittobench.full_run_capacity = slots
    return ValidatorWorker(
        config=config,
        platform=platform,
        dittobench=dittobench,
        chain=MagicMock(),
        keypair=MagicMock(sign=MagicMock(return_value=b"\x01" * 64)),
    )


class TestJobHeartbeatFreshness:
    """Platform 428s a job claim once the last heartbeat is past its window.

    Idle slots re-poll inside one sweep without heartbeating, so a sweep that
    outlived the window used to lose every slot to the stale-heartbeat gate.
    """

    async def test_stale_heartbeat_is_refreshed_before_the_claim(self) -> None:
        platform = _platform_with_ledger(jobs=[], ledger=[])
        order: list[str] = []

        def heartbeat(_request: object) -> ValidatorHeartbeatResponse:
            order.append("heartbeat")
            return ValidatorHeartbeatResponse(accepted=True, seen_at=datetime.now(UTC))

        def request_job(**_: object) -> None:
            order.append("job")

        platform.submit_heartbeat.side_effect = heartbeat
        platform.request_job = AsyncMock(side_effect=request_job)
        worker = _heartbeat_worker(platform)
        clock = worker._heartbeat_clock
        assert isinstance(clock, _ImmediateHeartbeatClock)
        assert await worker._report_heartbeat("polling")
        order.clear()

        clock.now += worker_mod._JOB_HEARTBEAT_REFRESH_SECONDS - 1
        assert await worker._request_job_with_fresh_heartbeat("slot-0") is None
        assert order == ["job"]

        clock.now += 2
        assert await worker._request_job_with_fresh_heartbeat("slot-0") is None
        assert order == ["job", "heartbeat", "job"]

    async def test_rejected_heartbeat_does_not_count_as_fresh(self) -> None:
        platform = _platform_with_ledger(jobs=[], ledger=[])
        platform.submit_heartbeat.return_value = ValidatorHeartbeatResponse(
            accepted=False, seen_at=datetime.now(UTC)
        )
        platform.request_job = AsyncMock(return_value=None)
        worker = _heartbeat_worker(platform)
        await worker._report_heartbeat("polling")
        sent = platform.submit_heartbeat.await_count

        await worker._request_job_with_fresh_heartbeat("slot-0")

        assert platform.submit_heartbeat.await_count == sent + 1

    async def test_heartbeats_emit_fresh_unique_signed_nonces(self) -> None:
        from uuid import UUID

        from ditto.validator.signing import heartbeat_signing_message

        platform = _platform_with_ledger(jobs=[], ledger=[])
        signed_messages: list[bytes] = []

        class _RecordingKeypair:
            def sign(self, message: bytes) -> bytes:
                signed_messages.append(message)
                return b"\xab" * 64

        worker = _heartbeat_worker(platform)
        worker._keypair = _RecordingKeypair()

        assert await worker._report_heartbeat("polling") is True
        assert await worker._report_heartbeat("polling") is True

        first = platform.submit_heartbeat.await_args_list[-2].args[0]
        second = platform.submit_heartbeat.await_args_list[-1].args[0]
        assert isinstance(first.nonce, UUID)
        assert isinstance(second.nonce, UUID)
        assert first.nonce != second.nonce
        assert signed_messages[-2] == heartbeat_signing_message(
            validator_hotkey=first.validator_hotkey,
            software_version=first.software_version,
            protocol_version=first.protocol_version,
            code_digest=first.code_digest,
            state=first.state,
            active_agent_id=first.active_agent_id,
            system_metrics=first.system_metrics,
            benchmark_progress=first.benchmark_progress,
            capabilities=first.capabilities,
            stack=first.stack,
            stack_health=first.stack_health,
            benchmark_capacity=first.benchmark_capacity,
            confirmation_progress=first.confirmation_progress,
            updater_status=first.updater_status,
            weights_fold=first.weights_fold,
            host_specs=first.host_specs,
            timestamp=first.timestamp,
            nonce=first.nonce,
        )
        assert signed_messages[-2].endswith(f":nonce={first.nonce}".encode())

    async def test_stale_gate_refreshes_once_and_retries_the_claim(self) -> None:
        platform = _platform_with_ledger(jobs=[], ledger=[])
        job = _job("5MinerA" + "x" * 41, slot_id="slot-0")
        platform.request_job = AsyncMock(side_effect=[_stale_gate(), job])
        worker = _heartbeat_worker(platform)
        await worker._report_heartbeat("polling")
        sent = platform.submit_heartbeat.await_count

        assert await worker._request_job_with_fresh_heartbeat("slot-0") is job

        assert platform.request_job.await_count == 2
        assert platform.submit_heartbeat.await_count == sent + 1

    async def test_slots_rejected_together_share_one_refresh(self) -> None:
        platform = _platform_with_ledger(jobs=[], ledger=[])
        rejected: set[str] = set()
        all_sent = asyncio.Event()

        async def request_job(*, slot_id: str) -> JobResponse | None:
            if slot_id in rejected:
                return None
            rejected.add(slot_id)
            if len(rejected) == 4:
                all_sent.set()
            await all_sent.wait()
            raise _stale_gate()

        platform.request_job = AsyncMock(side_effect=request_job)
        worker = _heartbeat_worker(platform, slots=4)
        await worker._report_heartbeat("polling")
        sent = platform.submit_heartbeat.await_count

        results = await asyncio.gather(
            *(
                worker._request_job_with_fresh_heartbeat(f"slot-{index}")
                for index in range(4)
            )
        )

        assert results == [None] * 4
        assert platform.submit_heartbeat.await_count == sent + 1

    async def test_idle_slots_stop_repolling_each_other_after_the_bound(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Mutually pending idle claims alone must not keep a sweep alive.

        slot-1's claim never resolves until the test releases it, so slot-0
        always sees a sibling claim in flight: without the idle bound it
        re-polls for as long as that lasts.
        """
        monkeypatch.setattr(worker_mod, "_IDLE_SLOT_REPOLL_SECONDS", 0.01)
        monkeypatch.setattr(worker_mod, "_IDLE_SWEEP_MAX_SECONDS", 0.05)
        polls: list[str] = []
        release = asyncio.Event()

        async def request_job(*, slot_id: str) -> JobResponse | None:
            polls.append(slot_id)
            if slot_id == "slot-1":
                await release.wait()
            return None

        platform = _platform_with_ledger(jobs=[], ledger=[])
        platform.request_job = AsyncMock(side_effect=request_job)
        worker = _heartbeat_worker(platform, slots=2)

        sweep = asyncio.create_task(worker.run_once(set_weights=False))
        await asyncio.sleep(0.3)
        settled = polls.count("slot-0")
        await asyncio.sleep(0.1)

        assert settled >= 2
        assert polls.count("slot-0") == settled
        release.set()
        await asyncio.wait_for(sweep, timeout=2)


def _retry_later(seconds: float = 15.0) -> PlatformRetryLaterError:
    return PlatformRetryLaterError(
        "job request deferred (503): dueling slice preparation pending",
        retry_after_seconds=seconds,
    )


class TestJobRetryLater:
    """A 503 + Retry-After job refusal waits and re-polls the same slot.

    Platform answers a bench v16+ seed's first lease this way while it prepares
    the dueling slice. Isolating the slot instead idled it until the longest
    sibling lease finished, stalling every fresh v16 seed for a whole sweep.
    """

    @staticmethod
    def _recording_sleep(
        worker: ValidatorWorker, monkeypatch: pytest.MonkeyPatch
    ) -> list[float]:
        waits: list[float] = []

        async def sleep(seconds: float, *_events: asyncio.Event | None) -> bool:
            waits.append(seconds)
            await asyncio.sleep(0)
            return False

        monkeypatch.setattr(worker, "_sleep_or_interrupt", sleep)
        return waits

    async def test_consecutive_deferrals_are_bounded_then_isolate(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        cap = worker_mod._JOB_RETRY_LATER_MAX_CONSECUTIVE
        platform = _platform_with_ledger(jobs=[], ledger=[])
        platform.request_job = AsyncMock(side_effect=lambda **_: _raise_retry_later())
        worker = _heartbeat_worker(platform)
        waits = self._recording_sleep(worker, monkeypatch)

        await asyncio.wait_for(worker.run_once(set_weights=False), timeout=5)

        assert platform.request_job.await_count == cap + 1
        assert waits == [15.0] * cap

    async def test_plain_refusal_still_isolates_without_waiting(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        platform = _platform_with_ledger(jobs=[], ledger=[])
        platform.request_job = AsyncMock(
            side_effect=PlatformError("job request rejected (403): not permitted")
        )
        worker = _heartbeat_worker(platform)
        waits = self._recording_sleep(worker, monkeypatch)

        await asyncio.wait_for(worker.run_once(set_weights=False), timeout=5)

        assert platform.request_job.await_count == 1
        assert waits == []

    async def test_confirmation_claim_deferrals_are_bounded(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        cap = worker_mod._JOB_RETRY_LATER_MAX_CONSECUTIVE
        platform = _platform_with_ledger(jobs=[], ledger=[])
        platform.request_top5_confirmation_job = AsyncMock(
            side_effect=lambda **_: _raise_retry_later()
        )
        worker = _heartbeat_worker(platform)
        waits = self._recording_sleep(worker, monkeypatch)

        assert await worker._run_top5_confirmation_lane() is False

        assert platform.request_top5_confirmation_job.await_count == cap + 1
        assert waits == [15.0] * cap
        # Nothing was leased, so nothing is handed back against the agent.
        platform.report_ticket_failed.assert_not_awaited()

    async def test_deferral_dispatches_generator_rounds_bounded_and_resets_counter(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Repeated 503 deferrals keep generator rounds running without starving.

        At most one sibling dispatches ``_run_generator_round_lane`` at a time,
        claiming a round job resets ``retry_laters`` so the slot re-polls
        immediately instead of isolating, and busy siblings still sleep
        ``Retry-After``.
        """
        cap = worker_mod._JOB_RETRY_LATER_MAX_CONSECUTIVE
        round_jobs_target = cap + 3
        round_jobs_run = 0
        in_flight = 0
        max_in_flight = 0
        sibling_slept = asyncio.Event()
        first_round_started = asyncio.Event()
        release_first_round = asyncio.Event()

        async def request_job(*, slot_id: str) -> JobResponse | None:  # noqa: ARG001
            if round_jobs_run < round_jobs_target:
                raise _retry_later(15.0)
            return None

        platform = _platform_with_ledger(jobs=[], ledger=[])
        platform.request_job = AsyncMock(side_effect=request_job)
        worker = _heartbeat_worker(platform, slots=3)
        worker._scorer_runs_generator_rounds = True
        monkeypatch.setattr(worker, "_report_heartbeat", AsyncMock())
        monkeypatch.setattr(worker_mod, "_IDLE_SLOT_REPOLL_SECONDS", 0.0, raising=False)

        waits: list[float] = []

        async def sleep(seconds: float, *_events: asyncio.Event | None) -> bool:
            waits.append(seconds)
            if first_round_started.is_set():
                sibling_slept.set()
                release_first_round.set()
            await asyncio.sleep(0)
            return False

        monkeypatch.setattr(worker, "_sleep_or_interrupt", sleep)

        retest_calls = 0

        async def run_retests(**_kwargs: object) -> bool:
            nonlocal retest_calls
            retest_calls += 1
            return False

        async def run_round(**_kwargs: object) -> bool:
            nonlocal round_jobs_run, in_flight, max_in_flight
            in_flight += 1
            max_in_flight = max(max_in_flight, in_flight)
            try:
                if round_jobs_run == 0:
                    first_round_started.set()
                    await asyncio.wait_for(release_first_round.wait(), timeout=2)
                else:
                    await asyncio.sleep(0)
                if round_jobs_run < round_jobs_target:
                    round_jobs_run += 1
                    return True
                return False
            finally:
                in_flight -= 1

        monkeypatch.setattr(worker, "_run_top5_confirmation_lane", run_retests)
        monkeypatch.setattr(worker, "_run_generator_round_lane", run_round)

        await asyncio.wait_for(worker.run_once(set_weights=False), timeout=5)

        assert round_jobs_run == round_jobs_target
        assert max_in_flight == 1
        assert retest_calls == 1
        assert sibling_slept.is_set()
        assert 15.0 in waits

    async def test_deferral_round_claim_resets_retry_later_streak_before_cap(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A single claimed round job clears an accumulated retry-later streak."""
        cap = worker_mod._JOB_RETRY_LATER_MAX_CONSECUTIVE
        polls = 0

        async def request_job(*, slot_id: str) -> JobResponse | None:  # noqa: ARG001
            nonlocal polls
            polls += 1
            raise _retry_later(15.0)

        platform = _platform_with_ledger(jobs=[], ledger=[])
        platform.request_job = AsyncMock(side_effect=request_job)
        worker = _heartbeat_worker(platform, slots=1)
        worker._scorer_runs_generator_rounds = True
        monkeypatch.setattr(worker, "_report_heartbeat", AsyncMock())
        monkeypatch.setattr(worker_mod, "_IDLE_SLOT_REPOLL_SECONDS", 0.0, raising=False)
        waits = self._recording_sleep(worker, monkeypatch)

        retest_calls = 0

        async def run_retests(**_kwargs: object) -> bool:
            nonlocal retest_calls
            retest_calls += 1
            return False

        # Empty for the first ``cap`` deferrals (streak reaches ``cap``), then
        # one round job on deferral ``cap + 1`` resets the streak to 0, after
        # which ``cap + 1`` more empty deferrals isolate the slot.
        round_calls = 0

        async def run_round(**_kwargs: object) -> bool:
            nonlocal round_calls
            round_calls += 1
            return round_calls == cap + 1

        monkeypatch.setattr(worker, "_run_top5_confirmation_lane", run_retests)
        monkeypatch.setattr(worker, "_run_generator_round_lane", run_round)

        await asyncio.wait_for(worker.run_once(set_weights=False), timeout=5)

        assert retest_calls == 1
        # ``cap`` empty deferrals + 1 round-claiming deferral (no wait) +
        # ``cap + 1`` empty deferrals to hit isolation.
        assert polls == (cap + 1) + (cap + 1)
        assert waits == [15.0] * (cap + cap)

    async def test_deferral_dispatches_confirmation_once_and_breaks_circular_wait(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """503 deferrals still run confirmation once per sweep across sibling slots."""
        anchor_pinned = False
        retest_calls = 0
        retest_started = asyncio.Event()
        release_retest = asyncio.Event()
        sibling_waited = asyncio.Event()
        polls = 0

        async def request_job(*, slot_id: str) -> JobResponse | None:  # noqa: ARG001
            nonlocal polls
            polls += 1
            if not anchor_pinned:
                raise _retry_later(15.0)
            return None

        platform = _platform_with_ledger(jobs=[], ledger=[])
        platform.request_job = AsyncMock(side_effect=request_job)
        worker = _heartbeat_worker(platform, slots=2)
        monkeypatch.setattr(worker, "_report_heartbeat", AsyncMock())

        waits: list[float] = []

        async def sleep(seconds: float, *_events: asyncio.Event | None) -> bool:
            waits.append(seconds)
            if retest_started.is_set():
                sibling_waited.set()
                release_retest.set()
            await asyncio.sleep(0)
            return False

        monkeypatch.setattr(worker, "_sleep_or_interrupt", sleep)

        async def run_retests(**_kwargs: object) -> bool:
            nonlocal retest_calls, anchor_pinned
            retest_calls += 1
            retest_started.set()
            await asyncio.wait_for(release_retest.wait(), timeout=2)
            anchor_pinned = True
            return True

        monkeypatch.setattr(worker, "_run_top5_confirmation_lane", run_retests)

        await asyncio.wait_for(worker.run_once(set_weights=False), timeout=5)

        assert retest_calls == 1
        assert anchor_pinned is True
        assert sibling_waited.is_set()
        assert polls >= 3

    async def test_deferral_falls_through_from_empty_confirmation_to_round(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """When confirmation has no work on 503, the same slot checks rounds."""
        events: list[str] = []
        deferred = True

        async def request_job(*, slot_id: str) -> JobResponse | None:  # noqa: ARG001
            nonlocal deferred
            if deferred:
                deferred = False
                events.append("job:503")
                raise _retry_later(15.0)
            events.append("job:None")
            return None

        platform = _platform_with_ledger(jobs=[], ledger=[])
        platform.request_job = AsyncMock(side_effect=request_job)
        worker = _heartbeat_worker(platform, slots=1)
        worker._scorer_runs_generator_rounds = True
        monkeypatch.setattr(worker, "_report_heartbeat", AsyncMock())
        waits = self._recording_sleep(worker, monkeypatch)

        async def run_retests(**_kwargs: object) -> bool:
            events.append("retest")
            return False

        round_claimed = False

        async def run_round(**_kwargs: object) -> bool:
            nonlocal round_claimed
            events.append("round")
            if not round_claimed:
                round_claimed = True
                return True
            return False

        monkeypatch.setattr(worker, "_run_top5_confirmation_lane", run_retests)
        monkeypatch.setattr(worker, "_run_generator_round_lane", run_round)

        await asyncio.wait_for(worker.run_once(set_weights=False), timeout=5)

        # After claiming round work on 503, the slot re-polls immediately
        # without sleeping Retry-After; the follow-up None poll checks round
        # work once more (or finishes cleanly) once the queue is empty.
        assert events[:4] == ["job:503", "retest", "round", "job:None"]
        assert waits == []

    async def test_deferral_with_both_lanes_empty_preserves_backoff_and_isolation(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Empty confirmation + empty round lanes keep Retry-After and quiet window."""
        cap = worker_mod._JOB_RETRY_LATER_MAX_CONSECUTIVE
        platform = _platform_with_ledger(jobs=[], ledger=[])
        platform.request_job = AsyncMock(side_effect=lambda **_: _raise_retry_later())
        worker = _heartbeat_worker(platform, slots=1)
        worker._scorer_runs_generator_rounds = True
        monkeypatch.setattr(worker, "_report_heartbeat", AsyncMock())
        monkeypatch.setattr(
            worker_mod, "_IDLE_SLOT_REPOLL_SECONDS", 60.0, raising=False
        )
        waits = self._recording_sleep(worker, monkeypatch)

        retest_mock = AsyncMock(return_value=False)
        round_mock = AsyncMock(return_value=False)
        monkeypatch.setattr(worker, "_run_top5_confirmation_lane", retest_mock)
        monkeypatch.setattr(worker, "_run_generator_round_lane", round_mock)

        await asyncio.wait_for(worker.run_once(set_weights=False), timeout=5)

        assert platform.request_job.await_count == cap + 1
        assert waits == [15.0] * cap
        assert retest_mock.await_count == 1
        # Quiet window prevents hammering the round lane on every fast deferral.
        assert round_mock.await_count == 1

    @pytest.mark.parametrize("signal_kind", ["stop", "drain"])
    async def test_deferral_skips_maintenance_when_stop_or_drain_is_set(
        self, monkeypatch: pytest.MonkeyPatch, signal_kind: str
    ) -> None:
        """Stop or drain during /validator/job blocks round and retest launch."""
        signal = asyncio.Event()

        async def request_job(*, slot_id: str) -> JobResponse | None:  # noqa: ARG001
            signal.set()
            raise _retry_later(15.0)

        platform = _platform_with_ledger(jobs=[], ledger=[])
        platform.request_job = AsyncMock(side_effect=request_job)
        worker = _heartbeat_worker(platform, slots=1)
        worker._scorer_runs_generator_rounds = True
        monkeypatch.setattr(worker, "_report_heartbeat", AsyncMock())
        waits = self._recording_sleep(worker, monkeypatch)

        retest_mock = AsyncMock(return_value=True)
        round_mock = AsyncMock(return_value=True)
        monkeypatch.setattr(worker, "_run_top5_confirmation_lane", retest_mock)
        monkeypatch.setattr(worker, "_run_generator_round_lane", round_mock)

        kwargs = (
            {"stop_requested": signal}
            if signal_kind == "stop"
            else {"drain_requested": signal}
        )
        await asyncio.wait_for(worker.run_once(set_weights=False, **kwargs), timeout=5)

        assert platform.request_job.await_count == 1
        retest_mock.assert_not_awaited()
        round_mock.assert_not_awaited()
        assert waits == []

    @pytest.mark.parametrize("signal_kind", ["stop", "drain"])
    async def test_deferral_skips_round_fallthrough_on_mid_retest_signal(
        self, monkeypatch: pytest.MonkeyPatch, signal_kind: str
    ) -> None:
        """Stop/drain during confirmation suppresses round fallthrough and sleep."""
        signal = asyncio.Event()

        platform = _platform_with_ledger(jobs=[], ledger=[])
        platform.request_job = AsyncMock(side_effect=lambda **_: _raise_retry_later())
        worker = _heartbeat_worker(platform, slots=1)
        worker._scorer_runs_generator_rounds = True
        monkeypatch.setattr(worker, "_report_heartbeat", AsyncMock())
        waits = self._recording_sleep(worker, monkeypatch)

        async def run_retests(**_kwargs: object) -> bool:
            signal.set()
            return False

        round_mock = AsyncMock(return_value=True)
        monkeypatch.setattr(worker, "_run_top5_confirmation_lane", run_retests)
        monkeypatch.setattr(worker, "_run_generator_round_lane", round_mock)

        kwargs = (
            {"stop_requested": signal}
            if signal_kind == "stop"
            else {"drain_requested": signal}
        )
        await asyncio.wait_for(worker.run_once(set_weights=False, **kwargs), timeout=5)

        assert platform.request_job.await_count == 1
        round_mock.assert_not_awaited()
        assert waits == []

    async def test_deferral_failed_round_lease_does_not_reset_retry_later_cap(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Claimed-but-failed round leases must not reset retry_laters past the cap."""
        from ditto.api_models.generator_round_validator import GeneratorRoundJobResponse

        cap = worker_mod._JOB_RETRY_LATER_MAX_CONSECUTIVE
        platform = _platform_with_ledger(jobs=[], ledger=[])
        platform.request_job = AsyncMock(side_effect=lambda **_: _raise_retry_later())
        platform.request_generator_round_job = AsyncMock(
            side_effect=lambda **_: GeneratorRoundJobResponse.model_validate(
                {
                    "round_index": 12,
                    "agent_id": uuid4(),
                    "slot_id": "slot-mismatch",
                    "miner_hotkey": "5PanelMiner0",
                    "sha256": "ab" * 32,
                    "deadline": datetime.now(UTC) + timedelta(minutes=90),
                    "bench_version": 13,
                    "dataset_sha256": "cd" * 32,
                    "seed": 99,
                    "case_count": 2,
                }
            )
        )
        platform.fail_generator_round_job = AsyncMock(return_value=None)
        worker = _heartbeat_worker(platform, slots=1)
        worker._scorer_runs_generator_rounds = True
        monkeypatch.setattr(worker, "_report_heartbeat", AsyncMock())
        monkeypatch.setattr(worker_mod, "_IDLE_SLOT_REPOLL_SECONDS", 0.0, raising=False)
        monkeypatch.setattr(
            worker, "_run_top5_confirmation_lane", AsyncMock(return_value=False)
        )
        waits = self._recording_sleep(worker, monkeypatch)

        await asyncio.wait_for(worker.run_once(set_weights=False), timeout=5)

        assert platform.request_job.await_count == cap + 1
        assert platform.fail_generator_round_job.await_count == cap + 1
        assert waits == []

    async def test_transient_slice_wait_outlasts_old_90s_budget_and_claims_job(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A fresh v20 dueling slice build takes 93-262s; waiting through 10x15s
        (150s) must succeed instead of isolating the slot at 90s."""
        assert worker_mod._JOB_RETRY_LATER_MAX_CONSECUTIVE >= 12
        job = _job("5MinerSliceWait" + "x" * 33, slot_id="slot-0")
        calls = 0

        async def request_job(*, slot_id: str) -> JobResponse | None:  # noqa: ARG001
            nonlocal calls
            calls += 1
            if calls <= 10:
                raise _retry_later(15.0)
            if calls == 11:
                return job
            return None

        platform = _platform_with_ledger(jobs=[], ledger=[])
        platform.request_job = AsyncMock(side_effect=request_job)
        worker = _heartbeat_worker(platform, slots=1)
        monkeypatch.setattr(worker, "_report_heartbeat", AsyncMock())
        score_mock = AsyncMock(return_value=_report("run-slice-wait", 0.75))
        monkeypatch.setattr(worker, "_score_job", score_mock)
        waits = self._recording_sleep(worker, monkeypatch)

        await asyncio.wait_for(worker.run_once(set_weights=False), timeout=5)

        assert score_mock.await_count == 1
        assert waits == [15.0] * 10

    async def test_transient_deferrals_cool_down_while_sibling_runs(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """While a sibling slot is actively running a benchmark, exhausting
        transient slice-preparation retries must cool down and re-poll instead
        of permanently isolating the free slot for the rest of the sweep."""
        cap = worker_mod._JOB_RETRY_LATER_MAX_CONSECUTIVE
        job_a = _job("5MinerSibA" + "x" * 38, slot_id="slot-0")
        job_b = _job("5MinerSibB" + "x" * 38, slot_id="slot-1")
        sibling_started = asyncio.Event()
        release_sibling = asyncio.Event()
        slot1_polls = 0
        slot1_claimed = asyncio.Event()

        async def request_job(*, slot_id: str) -> JobResponse | None:
            nonlocal slot1_polls
            if slot_id == "slot-0":
                if not sibling_started.is_set():
                    return job_a
                return None
            slot1_polls += 1
            if slot1_polls <= cap + 2:
                raise _retry_later(15.0)
            if slot1_polls == cap + 3:
                slot1_claimed.set()
                return job_b
            return None

        async def score_job(job: JobResponse) -> ScoreReport:
            if job.agent_id == job_a.agent_id:
                sibling_started.set()
                await asyncio.wait_for(release_sibling.wait(), timeout=5)
            else:
                release_sibling.set()
            return _report(f"run-{job.slot_id}", 0.7)

        platform = _platform_with_ledger(jobs=[], ledger=[])
        platform.request_job = AsyncMock(side_effect=request_job)
        worker = _heartbeat_worker(platform, slots=2)
        monkeypatch.setattr(worker, "_report_heartbeat", AsyncMock())
        score_mock = AsyncMock(side_effect=score_job)
        monkeypatch.setattr(worker, "_score_job", score_mock)
        waits = self._recording_sleep(worker, monkeypatch)

        await asyncio.wait_for(worker.run_once(set_weights=False), timeout=5)

        assert slot1_claimed.is_set()
        assert score_mock.await_count == 2
        assert worker_mod._DEFERRED_SLOT_COOLDOWN_SECONDS in waits

    async def test_operator_review_refusal_isolates_tightly_even_with_active_sibling(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A 503 failed/operator-review refusal (Retry-After: 300) must isolate
        promptly at the tight operator-review cap even while a sibling runs."""
        op_cap = worker_mod._JOB_OPERATOR_REVIEW_RETRY_LATER_MAX_CONSECUTIVE
        job_a = _job("5MinerSibOp" + "x" * 37, slot_id="slot-0")
        sibling_started = asyncio.Event()
        release_sibling = asyncio.Event()
        slot1_polls = 0

        async def request_job(*, slot_id: str) -> JobResponse | None:
            nonlocal slot1_polls
            if slot_id == "slot-0":
                if not sibling_started.is_set():
                    return job_a
                return None
            slot1_polls += 1
            if slot1_polls >= op_cap + 1:
                release_sibling.set()
            raise PlatformRetryLaterError(
                "job request deferred (503, retry after 120s): "
                "dueling slice preparation failed; operator review required",
                retry_after_seconds=120.0,
                raw_retry_after_seconds=300.0,
            )

        async def score_job(job: JobResponse) -> ScoreReport:
            sibling_started.set()
            await asyncio.wait_for(release_sibling.wait(), timeout=5)
            return _report(f"run-{job.slot_id}", 0.7)

        platform = _platform_with_ledger(jobs=[], ledger=[])
        platform.request_job = AsyncMock(side_effect=request_job)
        worker = _heartbeat_worker(platform, slots=2)
        monkeypatch.setattr(worker, "_report_heartbeat", AsyncMock())
        score_mock = AsyncMock(side_effect=score_job)
        monkeypatch.setattr(worker, "_score_job", score_mock)
        waits = self._recording_sleep(worker, monkeypatch)

        await asyncio.wait_for(worker.run_once(set_weights=False), timeout=5)

        assert slot1_polls == op_cap + 1
        assert score_mock.await_count == 1
        assert waits.count(120.0) == op_cap

    async def test_unanswered_claim_beside_a_running_sibling_is_never_stranded(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A Platform restart must not cost an idle slot the rest of the sweep.

        2026-12-25: one API restart stopped every idle slot on three hosts from
        polling ``/validator/job`` until each host's running benchmark ended.
        """
        cap = worker_mod._JOB_TRANSIENT_MAX_CONSECUTIVE
        job_a = _job("5MinerTrnA" + "x" * 38, slot_id="slot-0")
        job_b = _job("5MinerTrnB" + "x" * 38, slot_id="slot-1")
        sibling_started = asyncio.Event()
        release_sibling = asyncio.Event()
        slot1_polls = 0

        async def request_job(*, slot_id: str) -> JobResponse | None:
            nonlocal slot1_polls
            if slot_id == "slot-0":
                return None if sibling_started.is_set() else job_a
            await sibling_started.wait()
            slot1_polls += 1
            if slot1_polls <= cap + 2:
                raise PlatformTransientError("job request failed: ConnectError")
            return job_b if slot1_polls == cap + 3 else None

        async def score_job(job: JobResponse) -> ScoreReport:
            if job.agent_id == job_a.agent_id:
                sibling_started.set()
                await asyncio.wait_for(release_sibling.wait(), timeout=5)
            else:
                release_sibling.set()
            return _report(f"run-{job.slot_id}", 0.7)

        platform = _platform_with_ledger(jobs=[], ledger=[])
        platform.request_job = AsyncMock(side_effect=request_job)
        worker = _heartbeat_worker(platform, slots=2)
        monkeypatch.setattr(worker, "_report_heartbeat", AsyncMock())
        score_mock = AsyncMock(side_effect=score_job)
        monkeypatch.setattr(worker, "_score_job", score_mock)
        self._recording_sleep(worker, monkeypatch)

        await asyncio.wait_for(worker.run_once(set_weights=False), timeout=5)

        assert release_sibling.is_set()
        assert score_mock.await_count == 2

    async def test_unanswered_claims_end_an_idle_sweep_after_the_bound(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        cap = worker_mod._JOB_TRANSIENT_MAX_CONSECUTIVE
        platform = _platform_with_ledger(jobs=[], ledger=[])
        platform.request_job = AsyncMock(
            side_effect=PlatformTransientError("job request rejected (502): bad")
        )
        worker = _heartbeat_worker(platform)
        monkeypatch.setattr(worker_mod, "_jittered", lambda seconds: seconds)
        waits = self._recording_sleep(worker, monkeypatch)

        await asyncio.wait_for(worker.run_once(set_weights=False), timeout=5)

        assert platform.request_job.await_count == cap + 1
        assert waits == [2.0, 4.0, 8.0, 16.0, 30.0, 30.0]


def _raise_retry_later() -> None:
    raise _retry_later(15.0)
