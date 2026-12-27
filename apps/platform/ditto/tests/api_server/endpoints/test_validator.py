"""Unit tests for :mod:`ditto.api_server.endpoints.validator`.

These exercise the real endpoints end to end against an in-memory SQLite
database (real queries, real status transitions) with the chain + storage
dependencies mocked. Signatures are produced with a real sr25519 dev
keypair so the signature-verification path runs for real.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import statistics
from collections.abc import AsyncIterator, Iterator, Sequence
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID, uuid4

import bittensor
import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import event, false, func, select, text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
)

from ditto.api_models.agent_status import AgentStatus
from ditto.api_models.benchmark_capacity import (
    BenchmarkCapacity,
    benchmark_capacity_signing_token,
)
from ditto.api_models.benchmark_progress import (
    BenchmarkProgress,
    benchmark_progress_signing_token,
)
from ditto.api_models.confirmation_progress import (
    ConfirmationProgress,
    confirmation_progress_signing_token,
)
from ditto.api_models.generator import GeneratorCompetitionSettings
from ditto.api_models.popi import PopiMode
from ditto.api_models.queue_policy_settings import (
    PrevGenCarryoverSettings,
    QueuePolicySettings,
)
from ditto.api_models.scoring_lease_settings import ScoringLeaseSettings
from ditto.api_models.screener import SCREENING_POLICY_VERSION
from ditto.api_models.stack_health import (
    ValidatorStackHealth,
    validator_stack_health_signing_token,
)
from ditto.api_models.system_health import (
    HostSpecs,
    SystemMetrics,
    host_specs_signing_token,
    system_metrics_signing_token,
)
from ditto.api_models.ticket_status import TicketPurpose, TicketStatus
from ditto.api_models.validator_capabilities import (
    InferenceCalibrationRoute,
    ScorerBenchmarkCapability,
    V7InferenceCalibration,
    ValidatorCapabilities,
    ValidatorStackIdentity,
    validator_identity_signing_token,
)
from ditto.api_models.validator_updater import (
    ValidatorUpdaterStatus,
    validator_updater_status_signing_token,
)
from ditto.api_models.validator_weights_fold import (
    WeightsFold,
    weights_fold_signing_token,
)
from ditto.api_server import validator_request_outcomes
from ditto.api_server.config import ValidatorCompatibilityConfig
from ditto.api_server.dependencies import (
    get_chain_client,
    get_dataset_generator,
    get_session,
    get_storage_client,
)
from ditto.api_server.dispatch_fence_monitor import DispatchFenceMonitor
from ditto.api_server.endpoints import validator as validator_endpoint
from ditto.api_server.endpoints.validator import (
    _fresh_submission_lane_due,
    _heartbeat_signing_message,
    _issue_source_backfill_ticket,
)
from ditto.api_server.generator_competition import settings_checksum
from ditto.api_server.middleware.error_envelope import (
    ERROR_CODE_AGENT_NOT_EVALUATABLE,
    ERROR_CODE_BENCH_VERSION_RETIRED,
    ERROR_CODE_VALIDATOR_AUTH,
)
from ditto.chain.models import NeuronInfo
from ditto.db.models import (
    Agent,
    ArtifactFetchAudit,
    AthReview,
    AthReviewAction,
    BenchmarkDataset,
    BenchmarkRollout,
    BenchmarkRolloutMember,
    ConfirmationBundle,
    ConfirmationBundleSettingsRevision,
    ConfirmationBundleSubject,
    ConfirmationBundleTicket,
    ConfirmationScore,
    ContinualRetestSettingsRevision,
    GeneratorCompetitionSettingsRevision,
    HarnessMemoryObservation,
    InferenceGrant,
    InferenceProviderRoute,
    InferenceRoutingPolicy,
    Score,
    ScoreAuditEntry,
    TranscriptMirrorSettingsRevision,
    ValidatorHeartbeat,
    ValidatorQueueWithdrawal,
    ValidatorRequestNonce,
    ValidatorSlotSettingsRevision,
    ValidatorTicket,
)
from ditto.db.queries.audit import (
    EVENT_COPY_NO_OPPORTUNITY,
    EVENT_FINALIZED,
)
from ditto.db.queries.benchmark_rollout import MIN_SCOREABLE_BENCH_VERSION
from ditto.db.queries.confirmation_scores import (
    ConfirmationSeedScore,
    append_confirmation_scores,
)
from ditto.db.queries.king_reign import (
    record_first_crowned,
    record_weight_confirmed,
)
from ditto.db.queries.queue_policy_settings import (
    insert_queue_policy_settings_revision,
    latest_queue_policy_settings_revision,
)
from ditto.db.queries.rollout_dispatch import ROLLOUT_DISPATCH_LOCK_KEY
from ditto.db.queries.scoring_lease_settings import (
    insert_scoring_lease_settings_revision,
    latest_scoring_lease_settings_revision,
)
from ditto.db.queries.tickets import (
    issue_confirmation_ticket,
    issue_ticket,
)
from ditto.metrics import (
    VALIDATOR_QUORUM_EXTREME_SPREAD,
    VALIDATOR_QUORUM_SPREAD,
    VALIDATOR_TRANSCRIPT_UPLOADS,
)
from ditto.tests.legacy_era import retired_era_writes_allowed
from ditto.tests.source_release_fixtures import (
    record_collected_proof,
    set_release_policy_history,
)

# Real dev keypairs: sign for real so _verify_signature runs end to end. The k=3
# quorum needs three distinct permitted validators before an agent finalizes.
_KEYPAIRS = [
    bittensor.Keypair.create_from_uri(uri) for uri in ("//Alice", "//Bob", "//Charlie")
]
_KEYPAIR = _KEYPAIRS[0]
_VALIDATOR_HOTKEY = _KEYPAIR.ss58_address
# A fourth validator, used only to prove an expired ticket re-opens a slot for a
# validator that was shut out when the k=3 pool was full.
_DAVE = bittensor.Keypair.create_from_uri("//Dave")
_MINER_HOTKEY = "5DhaT8U7LVwnnJNUU8VL1XEipicatoaDVVq7cHo227gogVZm"
_SHA256 = "ab" * 32
_TICKET_DEADLINE = datetime(2030, 1, 1, tzinfo=UTC)
# The generic "a benchmark version" fixture value. It used to be 2 simply
# because 2 was the oldest number available; nothing in the tests that use it
# is about v2. Since the floor landed, v2-v6 cannot be written at all -- the
# ``scores_bench_version_floor`` CHECK and the ``validator_tickets`` insert
# trigger refuse them -- so the arbitrary value has to sit at or above
# MIN_SCOREABLE_BENCH_VERSION. Tests that need several distinct versions count
# up from here (7/8/9); tests that are genuinely about the retired era say so
# and reach for ``retired_era_writes_allowed``.
_BENCH_VERSION = 7
# The one calibrated route the v7 fixtures agree on. The scorer advertises this
# pair in its heartbeat and ``select_route`` matches the stored route against
# it, so the same literal has to appear on both sides or the grant comes back
# ``None`` and the lane answers 503 with nothing pointing at the mismatch.
_V7_ROUTE_PROFILE = "openrouter-route-test-v1"
_V7_CALIBRATION_MANIFEST = "c" * 64


def test_v9_heartbeat_matches_shared_cross_repo_vectors() -> None:
    """Both the managed-GHCR and source-Compose v9 vectors verify byte-for-byte."""
    fixtures = json.loads(
        (
            Path(__file__).parents[2] / "contract" / "validator_heartbeat_v9.json"
        ).read_text()
    )
    for name in ("managed", "source"):
        request = fixtures[name]["request"]
        capabilities = ValidatorCapabilities.model_validate_json(
            json.dumps(request["capabilities"])
        )
        stack = ValidatorStackIdentity.model_validate_json(json.dumps(request["stack"]))
        stack_health = ValidatorStackHealth.model_validate_json(
            json.dumps(request["stack_health"])
        )
        actual = _heartbeat_signing_message(
            validator_hotkey=request["validator_hotkey"],
            software_version=request["software_version"],
            protocol_version=request["protocol_version"],
            code_digest=request["code_digest"],
            state=request["state"],
            active_agent_id=request["active_agent_id"],
            system_metrics=request["system_metrics"],
            benchmark_progress=request["benchmark_progress"],
            capabilities=capabilities,
            stack=stack,
            stack_health=stack_health,
            timestamp=request["timestamp"],
        )
        assert actual == fixtures[name]["expected_message_utf8"].encode(), name
        assert (
            hashlib.sha256(actual).hexdigest()
            == fixtures[name]["expected_message_sha256"]
        ), name


def test_scorer_benchmark_capability_is_conservative_unless_fresh_verified() -> None:
    legacy = ScorerBenchmarkCapability(
        status="legacy_v2", supported_bench_versions=(2,)
    )
    assert legacy.supported_bench_versions == (2,)
    unavailable = ScorerBenchmarkCapability(
        status="unreachable", supported_bench_versions=()
    )
    assert unavailable.supported_bench_versions == ()

    with pytest.raises(
        ValueError, match="may advertise no work or legacy benchmark v2"
    ):
        ScorerBenchmarkCapability(
            status="identity_mismatch", supported_bench_versions=(2, 3)
        )
    with pytest.raises(ValueError, match="requires observation and identity"):
        ScorerBenchmarkCapability(
            status="fresh_verified", supported_bench_versions=(2, 3)
        )

    verified = ScorerBenchmarkCapability(
        status="fresh_verified",
        supported_bench_versions=(2, 3),
        observed_at=1784020800,
        software_version="1.3.0",
        source_revision="a" * 40,
    )
    assert verified.supported_bench_versions == (2, 3)

    legacy_v7 = ScorerBenchmarkCapability(
        status="fresh_verified",
        supported_bench_versions=(2, 7),
        observed_at=1784020800,
        software_version="1.3.0",
        source_revision="a" * 40,
    )
    assert legacy_v7.v7_calibration is None
    calibrated = ScorerBenchmarkCapability(
        status="fresh_verified",
        supported_bench_versions=(2, 7),
        observed_at=1784020800,
        software_version="1.3.0",
        source_revision="a" * 40,
        v7_calibration=V7InferenceCalibration(
            manifest_sha256="b" * 64,
            supported_routes=(
                InferenceCalibrationRoute(
                    provider="Groq",
                    profile_revision="openrouter-route-groq-v1",
                    model="openai/gpt-oss-20b",
                ),
            ),
        ),
    )
    assert calibrated.v7_calibration is not None

    # Heartbeats arrive as JSON, where tuples are necessarily encoded as arrays.
    # Strict validation must preserve the immutable tuple internally without
    # rejecting the wire representation before the endpoint can authenticate it.
    from_wire = V7InferenceCalibration.model_validate(
        {
            "manifest_sha256": "b" * 64,
            "supported_routes": [
                {
                    "provider": "openrouter",
                    "profile_revision": "openrouter-route-groq-v1",
                    "model": "openai/gpt-oss-20b",
                }
            ],
        }
    )
    assert isinstance(from_wire.supported_routes, tuple)
    assert from_wire.supported_routes[0].provider == "openrouter"

    with pytest.raises(ValueError, match="calibration requires benchmark v7 support"):
        ScorerBenchmarkCapability(
            status="fresh_verified",
            supported_bench_versions=(2, 6),
            observed_at=1784020800,
            software_version="1.3.0",
            source_revision="a" * 40,
            v7_calibration=calibrated.v7_calibration,
        )


def _sign(message: str) -> str:
    return _KEYPAIR.sign(message.encode()).hex()


_HARNESS_MEMORY = {
    "peak_bytes": 1900 << 20,
    "p50_bytes": 600 << 20,
    "p95_bytes": 1700 << 20,
    "samples": 812,
    "sampled_seconds": 1624.0,
    "limit_bytes": 2048 << 20,
}


def _score_payload(
    agent_id: UUID,
    run_id: str = "run_test_1",
    *,
    keypair: bittensor.Keypair = _KEYPAIR,
    **overrides: object,
) -> dict:
    ticket_deadline = overrides.pop("ticket_deadline", _TICKET_DEADLINE)
    assert isinstance(ticket_deadline, datetime)
    report = {
        "run_id": run_id,
        "seed": 8675309,
        "composite": 0.82,
        "tool_mean": 0.88,
        "memory_mean": 0.73,
        "median_ms": 812,
        "n": 30,
        "generated_at": "2026-06-08T12:04:30Z",
        "per_case": [],
        # Bound explicitly, because a version-less report is no longer a
        # generic one. ``report.bench_version or LEGACY_BENCH_VERSION`` reads
        # an omitted version as v2, and v2 is beneath the scoreable floor, so
        # the endpoint now answers 410 before it ever looks for a lease. Pass
        # ``bench_version=None`` to get the legacy-shaped payload back for the
        # handful of tests that are about that path.
        "bench_version": _BENCH_VERSION,
    }
    report.update(overrides)
    hotkey = keypair.ss58_address
    lease = ticket_deadline.astimezone(UTC).isoformat(timespec="microseconds")
    signed = (
        f"{hotkey}:{agent_id}:{lease}:{run_id}:{report['composite']!r}:{report['seed']}"
    )
    # CANONICAL ORDER, mirroring _score_signing_message and ditto-subnet:
    #   base : bench_version? : transcript_sha256? : base_evidence_sha256(v9)?
    if report.get("bench_version") is not None:
        signed += f":{report['bench_version']}"
    details = report.get("details")
    transcript = details.get("transcript_sha256") if isinstance(details, dict) else None
    if isinstance(transcript, str) and transcript:
        signed += f":{transcript}"
    base_evidence = report.get("base_evidence_sha256")
    if isinstance(base_evidence, str) and base_evidence:
        signed += f":{base_evidence}"
    return {
        "validator_hotkey": hotkey,
        "ticket_deadline": ticket_deadline.isoformat(),
        "signature": keypair.sign(signed.encode()).hex(),
        "report": report,
    }


def _payout_signature(
    agent_id: UUID,
    run_id: str = "run_test_1",
    *,
    keypair: bittensor.Keypair = _KEYPAIR,
    netuid: int,
    miner_hotkey: str = _MINER_HOTKEY,
    n: int = 30,
    ticket_deadline: datetime = _TICKET_DEADLINE,
) -> str:
    """A payout receipt built literally, independent of the endpoint's builder."""
    lease = ticket_deadline.astimezone(UTC).isoformat(timespec="microseconds")
    message = (
        f"ditto-score-payout:v1:{netuid}:{keypair.ss58_address}:{agent_id}:"
        f"{lease}:{run_id}:{miner_hotkey}:{n}"
    )
    return keypair.sign(message.encode()).hex()


def _v9_score_overrides() -> dict[str, Any]:
    vector_path = (
        Path(__file__).resolve().parents[6]
        / "services/dittobench-api/testdata/v9_base_contract_vectors.json"
    )
    vector = json.loads(vector_path.read_text())["vectors"][0]
    evidence = vector["details"]
    return {
        "bench_version": 9,
        "base_evidence_sha256": vector["base_evidence_sha256"],
        "composite": evidence["effective_composite_micros"] / 1_000_000,
        "composite_stderr": evidence["effective_stderr_micros"] / 1_000_000,
        "n": evidence["score_gates"]["model_use"]["administered_cases"],
        "details": {
            "dataset_sha256": evidence["dataset_sha256"],
            "transcript_sha256": evidence["transcript_sha256"],
            "v9_base": evidence,
        },
    }


def _job_payload(
    keypair: bittensor.Keypair = _KEYPAIR,
    *,
    nonce: UUID | None = None,
    requested_at: datetime | None = None,
    slot_id: str | None = None,
) -> dict:
    nonce = nonce or uuid4()
    requested_at = requested_at or datetime.now(UTC)
    requested = requested_at.astimezone(UTC).isoformat(timespec="microseconds")
    signed = (
        f"validator-job:{keypair.ss58_address}:{nonce}:{requested}"
        if slot_id is None
        else f"validator-job:v2:{keypair.ss58_address}:{slot_id}:{nonce}:{requested}"
    ).encode()
    payload = {
        "validator_hotkey": keypair.ss58_address,
        "nonce": str(nonce),
        "requested_at": requested_at.isoformat(),
        "signature": keypair.sign(signed).hex(),
    }
    if slot_id is not None:
        payload["slot_id"] = slot_id
    return payload


def _job_fail_payload(
    agent_id: UUID,
    keypair: bittensor.Keypair = _KEYPAIR,
    *,
    nonce: UUID | None = None,
    requested_at: datetime | None = None,
    ticket_deadline: datetime = _TICKET_DEADLINE,
    reason: str = "infrastructure",
    failure_detail: str | None = None,
    container_log_tail: str | None = None,
) -> dict:
    nonce = nonce or uuid4()
    requested_at = requested_at or datetime.now(UTC)
    deadline = ticket_deadline.astimezone(UTC).isoformat(timespec="microseconds")
    requested = requested_at.astimezone(UTC).isoformat(timespec="microseconds")
    # failure_detail is deliberately absent from the signed payload, exactly as
    # `reason` is: neither authorizes anything, and signing it would have made
    # the field a protocol break instead of an additive one.
    signed = (
        f"validator-job-fail:v1:{keypair.ss58_address}:{agent_id}:{deadline}:"
        f"{nonce}:{requested}"
    ).encode()
    payload = {
        "validator_hotkey": keypair.ss58_address,
        "agent_id": str(agent_id),
        "ticket_deadline": ticket_deadline.isoformat(),
        "reason": reason,
        "nonce": str(nonce),
        "requested_at": requested_at.isoformat(),
        "signature": keypair.sign(signed).hex(),
    }
    # Omitted entirely when None, so the default shape is byte-identical to what
    # a validator predating the field sends.
    if failure_detail is not None:
        payload["failure_detail"] = failure_detail
    if container_log_tail is not None:
        payload["container_log_tail"] = container_log_tail
    return payload


def _artifact_headers(
    agent_id: UUID,
    keypair: bittensor.Keypair = _KEYPAIR,
    *,
    nonce: UUID | None = None,
    requested_at: datetime | None = None,
) -> dict[str, str]:
    nonce = nonce or uuid4()
    requested_at = requested_at or datetime.now(UTC)
    requested = requested_at.astimezone(UTC).isoformat(timespec="microseconds")
    signed = (
        f"validator-artifact:v1:{keypair.ss58_address}:{agent_id}:{nonce}:{requested}"
    ).encode()
    return {
        "X-Validator-Hotkey": keypair.ss58_address,
        "X-Validator-Artifact-Nonce": str(nonce),
        "X-Validator-Artifact-Requested-At": requested_at.isoformat(),
        "X-Validator-Artifact-Signature": keypair.sign(signed).hex(),
    }


def _transcript_headers(
    agent_id: UUID,
    run_id: str,
    body: bytes,
    keypair: bittensor.Keypair = _KEYPAIR,
    *,
    transcript_sha256: str | None = None,
    nonce: UUID | None = None,
    requested_at: datetime | None = None,
) -> dict[str, str]:
    nonce = nonce or uuid4()
    requested_at = requested_at or datetime.now(UTC)
    digest = (
        transcript_sha256
        if transcript_sha256 is not None
        else hashlib.sha256(body).hexdigest()
    )
    requested = requested_at.astimezone(UTC).isoformat(timespec="microseconds")
    signed = (
        f"validator-transcript:v1:{keypair.ss58_address}:{agent_id}:{run_id}:"
        f"{digest}:{nonce}:{requested}"
    ).encode()
    return {
        "X-Validator-Hotkey": keypair.ss58_address,
        "X-Validator-Transcript-Sha256": digest,
        "X-Validator-Transcript-Nonce": str(nonce),
        "X-Validator-Transcript-Requested-At": requested_at.isoformat(),
        "X-Validator-Transcript-Signature": keypair.sign(signed).hex(),
    }


def _heartbeat_payload(
    *,
    keypair: bittensor.Keypair = _KEYPAIR,
    timestamp: int | None = None,
    code_digest: str = "ab" * 32,
    state: str = "idle",
    protocol_version: int = 1,
    active_agent_id: UUID | None = None,
    system_metrics: dict[str, object] | None = None,
    benchmark_progress: dict[str, object] | None = None,
    capabilities: dict[str, object] | None = None,
    stack: dict[str, object] | None = None,
    stack_health: dict[str, object] | None = None,
    benchmark_capacity: dict[str, object] | None = None,
    confirmation_progress: list[dict[str, object]] | None = None,
    updater_status: dict[str, object] | None = None,
    weights_fold: dict[str, object] | None = None,
    host_specs: dict[str, object] | None = None,
    nonce: UUID | None = None,
) -> dict[str, object]:
    ts = timestamp if timestamp is not None else int(datetime.now(UTC).timestamp())
    hotkey = keypair.ss58_address
    if protocol_version >= 7:
        metrics = (
            SystemMetrics.model_validate(system_metrics)
            if system_metrics is not None
            else None
        )
        progress = (
            BenchmarkProgress.model_validate_json(json.dumps(benchmark_progress))
            if benchmark_progress is not None
            else None
        )
        typed_capabilities = ValidatorCapabilities.model_validate_json(
            json.dumps(capabilities)
        )
        typed_stack = ValidatorStackIdentity.model_validate_json(json.dumps(stack))
        identity_token = validator_identity_signing_token(
            typed_capabilities, typed_stack
        )
        if protocol_version >= 10:
            typed_health = ValidatorStackHealth.model_validate_json(
                json.dumps(stack_health)
            )
            typed_capacity = BenchmarkCapacity.model_validate_json(
                json.dumps(benchmark_capacity)
            )
            if protocol_version >= 22:
                typed_confirmation = [
                    ConfirmationProgress.model_validate(item)
                    for item in (confirmation_progress or [])
                ]
                if protocol_version >= 23:
                    typed_updater = ValidatorUpdaterStatus.model_validate(
                        updater_status
                    )
                    domain = "v27" if weights_fold is not None else "v23"
                    fold_token = (
                        f"{weights_fold_signing_token(WeightsFold.model_validate(weights_fold))}:"
                        if weights_fold is not None
                        else ""
                    )
                    if host_specs is not None:
                        typed_fold = (
                            WeightsFold.model_validate(weights_fold)
                            if weights_fold is not None
                            else None
                        )
                        typed_specs = HostSpecs.model_validate(host_specs)
                        domain = "v32"
                        fold_token = (
                            f"{weights_fold_signing_token(typed_fold)}:"
                            f"{host_specs_signing_token(typed_specs)}:"
                        )
                    message = (
                        f"ditto-validator-heartbeat:{domain}:{hotkey}:0.1.0:"
                        f"{protocol_version}:{code_digest}:{state}:"
                        f"{active_agent_id or ''}:"
                        f"{system_metrics_signing_token(metrics)}:"
                        f"{benchmark_progress_signing_token(progress)}:"
                        f"{identity_token}:"
                        f"{validator_stack_health_signing_token(typed_health)}:"
                        f"{benchmark_capacity_signing_token(typed_capacity)}:"
                        f"{confirmation_progress_signing_token(typed_confirmation)}:"
                        f"{validator_updater_status_signing_token(typed_updater)}:"
                        f"{fold_token}{ts}"
                    )
                else:
                    message = (
                        f"ditto-validator-heartbeat:v22:{hotkey}:0.1.0:"
                        f"{protocol_version}:{code_digest}:{state}:"
                        f"{active_agent_id or ''}:"
                        f"{system_metrics_signing_token(metrics)}:"
                        f"{benchmark_progress_signing_token(progress)}:"
                        f"{identity_token}:"
                        f"{validator_stack_health_signing_token(typed_health)}:"
                        f"{benchmark_capacity_signing_token(typed_capacity)}:"
                        f"{confirmation_progress_signing_token(typed_confirmation)}:"
                        f"{ts}"
                    )
            else:
                domain = "v11" if protocol_version >= 11 else "v10"
                message = (
                    f"ditto-validator-heartbeat:{domain}:{hotkey}:0.1.0:"
                    f"{protocol_version}:{code_digest}:{state}:"
                    f"{active_agent_id or ''}:"
                    f"{system_metrics_signing_token(metrics)}:"
                    f"{benchmark_progress_signing_token(progress)}:"
                    f"{identity_token}:"
                    f"{validator_stack_health_signing_token(typed_health)}:"
                    f"{benchmark_capacity_signing_token(typed_capacity)}:{ts}"
                )
        elif protocol_version >= 9:
            typed_health = ValidatorStackHealth.model_validate_json(
                json.dumps(stack_health)
            )
            message = (
                f"ditto-validator-heartbeat:v9:{hotkey}:0.1.0:{protocol_version}:"
                f"{code_digest}:{state}:{active_agent_id or ''}:"
                f"{system_metrics_signing_token(metrics)}:"
                f"{benchmark_progress_signing_token(progress)}:"
                f"{identity_token}:"
                f"{validator_stack_health_signing_token(typed_health)}:{ts}"
            )
        else:
            domain = "v8" if protocol_version >= 8 else "v7"
            message = (
                f"ditto-validator-heartbeat:{domain}:{hotkey}:0.1.0:"
                f"{protocol_version}:"
                f"{code_digest}:{state}:{active_agent_id or ''}:"
                f"{system_metrics_signing_token(metrics)}:"
                f"{benchmark_progress_signing_token(progress)}:"
                f"{identity_token}:{ts}"
            )
    elif protocol_version >= 4:
        metrics = (
            SystemMetrics.model_validate(system_metrics)
            if system_metrics is not None
            else None
        )
        progress = (
            BenchmarkProgress.model_validate_json(json.dumps(benchmark_progress))
            if benchmark_progress is not None
            else None
        )
        message = (
            f"ditto-validator-heartbeat:v4:{hotkey}:0.1.0:{protocol_version}:"
            f"{code_digest}:{state}:{active_agent_id or ''}:"
            f"{system_metrics_signing_token(metrics)}:"
            f"{benchmark_progress_signing_token(progress)}:{ts}"
        )
    elif protocol_version >= 3:
        metrics = (
            SystemMetrics.model_validate(system_metrics)
            if system_metrics is not None
            else None
        )
        message = (
            f"ditto-validator-heartbeat:v3:{hotkey}:0.1.0:{protocol_version}:"
            f"{code_digest}:{state}:{active_agent_id or ''}:"
            f"{system_metrics_signing_token(metrics)}:{ts}"
        )
    elif protocol_version >= 2:
        message = (
            f"ditto-validator-heartbeat:v2:{hotkey}:0.1.0:{protocol_version}:"
            f"{code_digest}:{state}:{active_agent_id or ''}:{ts}"
        )
    else:
        message = (
            f"ditto-validator-heartbeat:v1:{hotkey}:0.1.0:1:{code_digest}:{state}:{ts}"
        )
    if nonce is not None:
        message = f"{message}:nonce={nonce}"
    payload: dict[str, object] = {
        "validator_hotkey": hotkey,
        "software_version": "0.1.0",
        "protocol_version": protocol_version,
        "code_digest": code_digest,
        "state": state,
        "timestamp": ts,
        "signature": keypair.sign(message.encode()).hex(),
    }
    if nonce is not None:
        payload["nonce"] = str(nonce)
    if active_agent_id is not None:
        payload["active_agent_id"] = str(active_agent_id)
    if system_metrics is not None:
        payload["system_metrics"] = system_metrics
    if benchmark_progress is not None:
        payload["benchmark_progress"] = benchmark_progress
    if capabilities is not None:
        payload["capabilities"] = capabilities
    if stack is not None:
        payload["stack"] = stack
    if stack_health is not None:
        payload["stack_health"] = stack_health
    if benchmark_capacity is not None:
        payload["benchmark_capacity"] = benchmark_capacity
    if confirmation_progress is not None:
        payload["confirmation_progress"] = confirmation_progress
    if weights_fold is not None:
        payload["weights_fold"] = weights_fold
    if host_specs is not None:
        payload["host_specs"] = host_specs
    if updater_status is not None:
        payload["updater_status"] = updater_status
    return payload


def _progress(
    stage: str,
    *,
    completed: int | None = None,
    total: int | None = None,
    ticket_deadline: datetime = _TICKET_DEADLINE,
) -> dict[str, object]:
    """Build the exact privacy-safe progress shape accepted by protocol v4."""
    return {
        "stage": stage,
        "completed": completed,
        "total": total,
        "ticket_deadline": ticket_deadline.isoformat(),
    }


def _as_utc(value: datetime) -> datetime:
    """The SQLite unit-test fallback hands back naive datetimes; compare in UTC."""
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


async def _score_to_quorum(
    client: httpx.AsyncClient,
    agent_id: UUID,
    *,
    maker: async_sessionmaker[AsyncSession],
    run_id: str = "run_q",
    composite: float = 0.82,
    **overrides: object,
) -> httpx.Response:
    """Seed a ticket for each quorum validator and post one score each (all at
    ``composite``, so the median is ``composite``); return the final response,
    finalized on the last."""
    resp: httpx.Response | None = None
    for i, kp in enumerate(_KEYPAIRS):
        await _seed_ticket(maker, agent_id, keypair=kp)
        resp = await client.post(
            f"/api/v1/validator/agent/{agent_id}/score",
            json=_score_payload(
                agent_id,
                run_id=f"{run_id}_{i}",
                keypair=kp,
                composite=composite,
                **overrides,
            ),
        )
        assert resp.status_code == 200, resp.text
    assert resp is not None
    return resp


# --- DB + dependency wiring ------------------------------------------------


def _install_db(app: FastAPI, maker: async_sessionmaker[AsyncSession]) -> None:
    async def _session() -> AsyncIterator[AsyncSession]:
        async with maker() as s:
            yield s

    app.dependency_overrides[get_session] = _session


async def _write_scoring_ttl(
    app: FastAPI, maker: async_sessionmaker[AsyncSession], *, minutes: int
) -> None:
    """Append one operator scoring lease revision and make issuance see it."""
    settings = ScoringLeaseSettings(scoring_ticket_ttl_minutes=minutes)
    payload = settings.model_dump(mode="json")
    async with maker() as session, session.begin():
        latest = await latest_scoring_lease_settings_revision(session)
        await insert_scoring_lease_settings_revision(
            session,
            parent_revision=latest.revision if latest is not None else 0,
            scope="*",
            settings=payload,
            checksum=hashlib.sha256(
                json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
            ).hexdigest(),
            reason=f"test: scoring lease TTL {minutes} minutes",
            actor="test",
        )
    # The resolver reads through app.state, not the request session override.
    app.state.session_maker = maker
    app.state.scoring_lease_settings.invalidate()


async def _widest_carryover_policy(
    app: FastAPI, maker: async_sessionmaker[AsyncSession]
) -> None:
    """Write the most permissive previous-generation policy still expressible.

    This used to be ``_enable_retired_era_backfill``, and it set exactly one
    field: ``allow_retired_era_backfill``. That field is gone, along with the
    branch that read it, so the helper's job has inverted. It now writes every
    remaining carryover knob wide open and lets the endpoint's own resolver
    pick the revision up, which is what makes "no setting can re-open a retired
    era" a claim about the settings board rather than about a default.
    """
    settings = QueuePolicySettings(
        prev_gen_carryover=PrevGenCarryoverSettings(
            enabled=True,
            include_exhausted=True,
            dedupe_scope="none",
            require_cohort_complete=False,
            require_desired_era_drained=False,
        )
    )
    payload = settings.model_dump(mode="json")
    async with maker() as session, session.begin():
        await insert_queue_policy_settings_revision(
            session,
            parent_revision=0,
            scope="*",
            settings=payload,
            checksum=hashlib.sha256(
                json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
            ).hexdigest(),
            reason="test: widest previous-generation carryover policy",
            actor="test",
        )
    # The resolver reads through app.state, not the request session override.
    app.state.session_maker = maker
    app.state.queue_policy_settings.invalidate()


async def _install_retired_bypass_revision(
    app: FastAPI, maker: async_sessionmaker[AsyncSession]
) -> None:
    """Store a pre-retirement revision that set ``deferred_source_review`` to bypass.

    The block is no longer a queue-policy field, so it is written as raw JSON,
    exactly as revisions from before 2026-11-07 hold it.
    """
    payload = QueuePolicySettings().model_dump(mode="json")
    payload["deferred_source_review"] = {
        "mode": "bypass",
        "integrity_double_check_mode": "off",
        "min_cohort_size": 8,
        "composite_mad_multiplier": 6.0,
        "axis_mad_multiplier": 6.0,
        "min_composite_delta": 0.10,
        "min_axis_delta": 0.15,
    }
    async with maker() as session, session.begin():
        await insert_queue_policy_settings_revision(
            session,
            parent_revision=0,
            scope="*",
            settings=payload,
            checksum=hashlib.sha256(
                json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
            ).hexdigest(),
            reason="test: deferred source review mode bypass",
            actor="test",
        )
    app.state.session_maker = maker
    app.state.queue_policy_settings.invalidate()
    # Self-verifying: the legacy revision is the one in force, and it resolves
    # (the retired block is dropped, not a validation error that would fall
    # back to the default).
    async with maker() as session:
        latest = await latest_queue_policy_settings_revision(session)
    assert latest is not None
    assert latest.settings["deferred_source_review"]["mode"] == "bypass"
    resolved = await app.state.queue_policy_settings.resolve(maker)
    assert not hasattr(resolved, "deferred_source_review")


async def _seed_activated_era(
    maker: async_sessionmaker[AsyncSession],
    *,
    version: int = _BENCH_VERSION,
    activated_at: datetime | None = None,
) -> UUID:
    """Record the activation that puts the fleet on ``version``.

    With no rollout row at all ``active_bench_version`` still answers
    ``DEFAULT_BENCH_VERSION``, which is 2 -- and 2 is now beneath the ticket
    floor, so every lease the job endpoint tries to cut is refused by the
    ``validator_tickets_bench_version_floor`` trigger and surfaces as a 500
    that says nothing about benchmarks. Production is never in that state: it
    has the v6 -> v7 activation on record. A test that asks the platform to
    issue work has to say the same thing.

    Activated an hour in the past so agents seeded with ``created_at=now`` are
    submissions of this era and pass ``benchmark_admission_predicate``.
    """
    when = activated_at or (datetime.now(UTC) - timedelta(hours=1))
    # Idempotent: (from_version, desired_version) is UNIQUE, and more than one
    # fixture legitimately wants the fleet on this era -- the autouse
    # ``_current_era`` fixtures and ``_seed_top5_emission_set`` both say so.
    # Returning the existing transition lets them compose instead of colliding
    # on a duplicate-key error that says nothing about benchmarks.
    async with maker() as probe:
        existing = await probe.scalar(
            select(BenchmarkRollout.rollout_id).where(
                BenchmarkRollout.from_version == version - 1,
                BenchmarkRollout.desired_version == version,
            )
        )
    if existing is not None:
        return existing
    rollout_id = uuid4()
    async with maker() as session:
        # An activation into a RETIRED era is history, and history is exactly
        # what production holds: `benchmark_rollout_desired_floor` is NOT VALID,
        # so the real v2->v3 and v3->v4 rows are grandfathered. A fresh test
        # database has nothing to grandfather, so it has to write them the same
        # way -- beneath a lifted floor, which is then restored.
        if version < 7:
            async with retired_era_writes_allowed(session), session.begin():
                session.add(
                    BenchmarkRollout(
                        rollout_id=rollout_id,
                        from_version=version - 1,
                        desired_version=version,
                        status="activated",
                        cohort_size=5,
                        created_at=when,
                        activated_at=when,
                    )
                )
        else:
            async with session.begin():
                session.add(
                    BenchmarkRollout(
                        rollout_id=rollout_id,
                        from_version=version - 1,
                        desired_version=version,
                        status="activated",
                        cohort_size=5,
                        created_at=when,
                        activated_at=when,
                    )
                )
    return rollout_id


# The one healthy, accepting slot the v7 job fixtures lease through. Any
# heartbeat at protocol >= 10 is required to publish capacity, and ``request_job``
# answers 204 for a slot that is not in ``healthy_slots`` or for an admission
# that is not ``accepting`` -- so this is the minimum shape that still issues.
_ACCEPTING_CAPACITY: dict[str, object] = {
    "configured_slots": 1,
    "healthy_slots": ["slot-0"],
    "admission": "accepting",
    "active": [],
}
# The slot those fixtures claim. Protocol >= 10 claims MUST name a slot (409
# otherwise), which is why the v7 job tests pass ``slot_id`` where the v2 ones
# could send a bare claim.
_SLOT_ID = "slot-0"


async def _seed_capable_pool(
    maker: async_sessionmaker[AsyncSession],
    *,
    version: int = _BENCH_VERSION,
    keypairs: Sequence[bittensor.Keypair] = _KEYPAIRS,
) -> None:
    """Heartbeats the allocator will actually count as capable of ``version``.

    At v2 a validator needed no heartbeat at all to be handed work, so most of
    these fixtures never seeded one. From v7 the bar is concrete and stacked:
    ``verified_scorer_for_version`` wants ticket inference, a signed score
    quorum and a v7 calibration manifest; ``request_job`` additionally refuses
    to treat inference as ready below protocol 11 (10 for pre-v7 targets); and
    protocol >= 10 makes published capacity and a named slot mandatory.

    Protocol 13 with ``_ACCEPTING_CAPACITY`` clears all of it. Claims against
    this pool have to name ``_SLOT_ID``.
    """
    capabilities = _scorer_capable_capabilities(
        now=datetime.now(UTC), versions=(version,)
    )
    for keypair in keypairs:
        await _seed_validator_heartbeat(
            maker,
            keypair=keypair,
            protocol_version=13,
            capabilities=capabilities,
            stack=_V7_STACK,
            benchmark_capacity=_ACCEPTING_CAPACITY,
        )


async def _install_ticket_inference(
    app: FastAPI,
    maker: async_sessionmaker[AsyncSession],
    *,
    version: int = _BENCH_VERSION,
) -> None:
    """Make a ticket-scoped inference grant actually mintable for ``version``.

    v7 is not simply a larger number on the lease. ``request_job`` and the
    top-five lane both refuse outright -- 503 ``ticket inference capability is
    unavailable`` -- unless ``ensure_inference_grant`` can produce a grant, and
    that needs the proxy enabled, a routing policy for the era's model, and one
    calibration-eligible route whose profile and manifest match what the
    scorer advertises. None of this existed below v7, which is why fixtures
    that only ever leased v2 never had to state it.
    """
    from ditto.api_server.inference_routing import benchmark_model

    now = datetime.now(UTC)
    model = benchmark_model(version)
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
                provider="Groq",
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


def _install_dataset_generator(app: FastAPI) -> MagicMock:
    """A deterministic full-run dataset generator, keyed by (version, seed)."""
    generator = MagicMock(run_size="full")
    generator.generate = AsyncMock(
        side_effect=lambda seed, *, bench_version: hashlib.sha256(
            f"{bench_version}:{seed}".encode()
        ).hexdigest()
    )
    app.dependency_overrides[get_dataset_generator] = lambda: generator
    return generator


def _install_chain(
    app: FastAPI,
    *,
    permitted: bool = True,
    registered: bool = True,
    extra_keypairs: tuple[bittensor.Keypair, ...] = (),
) -> None:
    neurons = []
    if registered:
        for uid, kp in enumerate((*_KEYPAIRS, *extra_keypairs), start=1):
            neurons.append(
                NeuronInfo(
                    hotkey=kp.ss58_address,
                    coldkey="5GReceiverColdkeyPlaceholderXXXXXXXXXXXXXXXXXXX",
                    uid=uid,
                    stake=1000.0,
                    validator_permit=permitted,
                )
            )

    async def _chain() -> MagicMock:
        c = MagicMock()
        c.get_recent_neurons = AsyncMock(return_value=neurons)
        return c

    app.dependency_overrides[get_chain_client] = _chain


def _install_storage(app: FastAPI) -> MagicMock:
    storage = MagicMock()
    storage.presigned_get_url = AsyncMock(
        return_value="https://signed.example/ditto-agents/x.tar.gz?sig=1"
    )

    async def _storage() -> MagicMock:
        return storage

    app.dependency_overrides[get_storage_client] = _storage
    return storage


async def _seed_agent(
    maker: async_sessionmaker[AsyncSession],
    *,
    status: AgentStatus,
    name: str = "alpha-agent",
    created_at: datetime | None = None,
    agent_id: UUID | None = None,
    miner_hotkey: str = _MINER_HOTKEY,
    sha256: str = _SHA256,
    content_fingerprint: dict | None = None,
    size_bytes: int = 524288,
    screening_policy_version: int = SCREENING_POLICY_VERSION,
    screened_image: bool = True,
    dataset_version: int | None = _BENCH_VERSION,
) -> UUID:
    """Seed a submission in the shape the current era admits.

    ``screened_image`` defaults on because every contract from v3 up sets
    ``requires_screened_image``, and the allocator's candidate filter drops a
    submission without a verified one. While the only fixture era was v2 that
    never mattered -- v2 is the one contract that does not require it -- so an
    agent seeded with none was still leasable. Pass ``False`` where the absence
    is the point.

    ``dataset_version`` pins the versioned dataset the allocator requires for
    the same reason. ``queue_candidate_predicate`` demands a
    ``benchmark_datasets`` row for the era being leased on every version except
    2 -- literally ``if bench_version != 2`` -- so the one era these fixtures
    used to run in was also the one era that needed no pin. Now that the floor
    puts them on v7, an agent without one is silently unleasable: it is simply
    absent from the candidate set, and the endpoint answers 204 with nothing
    pointing at the dataset. Pass ``None`` where the missing pin is the point.
    """
    aid = agent_id or uuid4()
    now = datetime.now(UTC)
    async with maker() as s, s.begin():
        s.add(
            Agent(
                agent_id=aid,
                miner_hotkey=miner_hotkey,
                name=name,
                sha256=sha256,
                content_fingerprint=content_fingerprint,
                size_bytes=size_bytes,
                status=status,
                screening_policy_version=screening_policy_version,
                created_at=created_at or now,
                screened_image_sha256="12" * 32 if screened_image else None,
                screened_image_size_bytes=123 if screened_image else None,
                screened_image_id=("sha256:" + "34" * 32) if screened_image else None,
                screened_image_ref=(
                    f"ditto-screen/{aid}:latest" if screened_image else None
                ),
                screened_image_upload_id=uuid4() if screened_image else None,
                screened_image_verified_at=now if screened_image else None,
            )
        )
        if dataset_version is not None:
            # After the agent row exists: benchmark_datasets carries an FK onto
            # agents, and nothing relates the two mappers, so the unit of work
            # is free to order the inserts the other way round.
            await s.flush()
            s.add(
                BenchmarkDataset(
                    agent_id=aid,
                    bench_version=dataset_version,
                    seed=8675309,
                    sha256="cd" * 32,
                    run_size="full",
                )
            )
    return aid


async def _seed_revoked_grant(
    maker: async_sessionmaker[AsyncSession],
    agent_id: UUID,
    *,
    bench_version: int = _BENCH_VERSION,
    deadline: datetime = _TICKET_DEADLINE,
    status: str = "revoked",
    keypair: bittensor.Keypair = _KEYPAIR,
    prompt_tokens: int = 0,
    completion_tokens: int = 0,
    request_count: int = 0,
    request_budget: int = 1000,
    token_budget: int = 1_000_000,
    usage_accounting_version: int = 2,
) -> None:
    """Record the platform having terminated a lease's inference grant.

    Mirrors what begin_inference_request writes when it finds the owning ticket
    no longer ISSUED or its deadline rewritten: the grant flips to ``revoked``
    and every later request on it is declined 429.
    """
    async with maker() as s, s.begin():
        s.add(
            InferenceGrant(
                grant_id=uuid4(),
                agent_id=agent_id,
                bench_version=bench_version,
                validator_hotkey=keypair.ss58_address,
                slot_id="slot-0",
                ticket_deadline=deadline,
                expires_at=deadline,
                status=status,
                generation=0,
                allowed_models=["qwen/qwen3-32b"],
                request_budget=request_budget,
                token_budget=token_budget,
                request_count=request_count,
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                usage_accounting_version=usage_accounting_version,
                embedding_model="test-embed",
                embedding_profile="test-embed-v1",
                embedding_provider="test",
                embedding_dimensions=768,
                embedding_request_budget=1000,
                embedding_token_budget=1_000_000,
            )
        )


async def _seed_ticket(
    maker: async_sessionmaker[AsyncSession],
    agent_id: UUID,
    *,
    keypair: bittensor.Keypair = _KEYPAIR,
    deadline: datetime = _TICKET_DEADLINE,
    bench_version: int = _BENCH_VERSION,
    issued_at: datetime | None = None,
    slot_id: str = "slot-0",
    purpose: TicketPurpose = TicketPurpose.CANONICAL_QUORUM,
    purpose_revision: int = 1,
    legacy_completion_allowed: bool = False,
    seed: int | None = None,
    dataset_sha256: str | None = None,
) -> None:
    """Seat (or re-open) an issued ticket for a specific (agent, validator) so a
    score against that agent is accepted by the k=3 gate. Upserts so a test can
    simulate the platform re-issuing a ticket to the same validator."""
    issued = (
        issued_at if issued_at is not None else datetime.now(UTC) - timedelta(seconds=1)
    )
    async with maker() as s:
        # A ticket in a RETIRED era is a lease that predates the floor. The
        # trigger refuses to create or re-lease one, which is the whole point,
        # so seeding it needs the floor lifted -- exactly as production's
        # surviving v6 leases predate the constraint. The floor is restored
        # before the test runs, so the drain it then asserts is a real drain.
        ctx: contextlib.AbstractAsyncContextManager[None]
        if bench_version < MIN_SCOREABLE_BENCH_VERSION:
            ctx = retired_era_writes_allowed(s)
        else:
            ctx = contextlib.nullcontext()
        async with ctx, s.begin():
            await _seed_ticket_row(
                s,
                agent_id=agent_id,
                bench_version=bench_version,
                keypair=keypair,
                slot_id=slot_id,
                purpose=purpose,
                purpose_revision=purpose_revision,
                legacy_completion_allowed=legacy_completion_allowed,
                issued=issued,
                deadline=deadline,
                seed=seed,
                dataset_sha256=dataset_sha256,
            )


async def _seed_ticket_row(
    s: AsyncSession,
    *,
    agent_id: UUID,
    bench_version: int,
    keypair: bittensor.Keypair,
    slot_id: str,
    purpose: TicketPurpose,
    purpose_revision: int,
    legacy_completion_allowed: bool,
    issued: datetime,
    deadline: datetime,
    seed: int | None,
    dataset_sha256: str | None,
) -> None:
    existing = await s.get(
        ValidatorTicket, (agent_id, bench_version, keypair.ss58_address)
    )
    if existing is None:
        s.add(
            ValidatorTicket(
                agent_id=agent_id,
                bench_version=bench_version,
                validator_hotkey=keypair.ss58_address,
                slot_id=slot_id,
                status=TicketStatus.ISSUED,
                purpose=purpose,
                purpose_revision=purpose_revision,
                legacy_completion_allowed=legacy_completion_allowed,
                issued_at=issued,
                deadline=deadline,
                seed=seed,
                dataset_sha256=dataset_sha256,
            )
        )
    else:
        existing.status = TicketStatus.ISSUED
        existing.purpose = purpose
        existing.purpose_revision = purpose_revision
        existing.legacy_completion_allowed = legacy_completion_allowed
        existing.slot_id = slot_id
        existing.issued_at = issued
        existing.deadline = deadline
        existing.seed = seed
        existing.dataset_sha256 = dataset_sha256


async def _seed_validator_heartbeat(
    maker: async_sessionmaker[AsyncSession],
    *,
    keypair: bittensor.Keypair = _KEYPAIR,
    software_version: str = "0.7.0",
    protocol_version: int = 4,
    seen_at: datetime | None = None,
    capabilities: dict[str, object] | None = None,
    stack: dict[str, object] | None = None,
    state: str = "polling",
    benchmark_capacity: dict[str, object] | None = None,
) -> None:
    now = seen_at or datetime.now(UTC)
    async with maker() as s, s.begin():
        # ``merge``, not ``add``: the v7 lane fixtures seed a capable heartbeat
        # for the whole pool up front, and a test that wants a DIFFERENT shape
        # for one hotkey (v2-only, stale, capability-less) has to be able to say
        # so by seeding over it. With ``add`` that second call is a primary-key
        # violation on ``validator_hotkey`` instead of an override.
        await s.merge(
            ValidatorHeartbeat(
                validator_hotkey=keypair.ss58_address,
                software_version=software_version,
                protocol_version=protocol_version,
                code_digest="ab" * 32,
                state=state,
                active_agent_id=None,
                first_seen_at=now,
                system_metrics=None,
                benchmark_progress=None,
                benchmark_progress_reported=False,
                benchmark_progress_agent_id=None,
                capabilities=capabilities,
                stack=stack,
                benchmark_capacity=benchmark_capacity,
                reported_at=now,
                seen_at=now,
                signature="ab" * 64,
            )
        )


_AUTH_HEADER = {"X-Validator-Hotkey": _VALIDATOR_HOTKEY}
_SYSTEM_METRICS = {
    "collected_at": 0,
    "cpu_percent": 15,
    "memory_percent": 40,
    "disk_percent": 55,
    "docker": {
        "status": "healthy",
        "running_containers": 4,
        "unhealthy_containers": 0,
    },
}

_V7_CAPABILITIES: dict[str, object] = {
    "screened_images": True,
    "require_screened_image": False,
    "source_build_fallback": True,
    "full_stack_managed": False,
    "stack_updater": False,
    "sandbox_egress_restricted": True,
    "executor_isolation": "rootless_dind",
}
_V7_COMPONENTS: dict[str, object] = {
    name: {
        "source_revision": f"{index:x}" * 40,
        "version": f"1.2.{index}",
        "provenance": "committed_pin",
    }
    for index, name in enumerate(
        (
            "ditto_subnet",
            "dittobench_api",
            "sandbox_docker",
            "model_relay",
            "pylon",
            "ollama",
        ),
        start=1,
    )
}
_V7_STACK: dict[str, object] = {
    "mode": "source",
    "compose_schema": 1,
    "release_descriptor_digest": None,
    "components": _V7_COMPONENTS,
}


_V9_SCORER: dict[str, object] = {
    "status": "fresh_verified",
    # The era the fleet is on, not [2, 3].
    #
    # These were arbitrary "some versions the scorer supports" and the telemetry
    # tests using this blob are not about version support. They became
    # load-bearing once the active era stopped defaulting to 2: a scorer that
    # advertises only retired versions cannot serve the active benchmark, and
    # `bench_serviceability != "serving"` is ranked CRITICAL in the fleet
    # health roll-up -- correctly, but it swamped every unrelated health
    # assertion in this file.
    "supported_bench_versions": [_BENCH_VERSION],
    "observed_at": 1_784_020_800,
    "software_version": "1.2.2",
    "source_revision": "2" * 40,
}
_V9_CAPABILITIES: dict[str, object] = {
    **_V7_CAPABILITIES,
    "scorer_benchmarks": _V9_SCORER,
}
_V9_STACK_HEALTH: dict[str, object] = {
    "ditto_subnet": {
        "health": "healthy",
        "required": True,
        "observed_at": 1_784_020_800,
        "ready": True,
        "observed_identity": {"version": "1.2.3"},
    },
    "dittobench_api": {
        "health": "healthy",
        "required": True,
        "observed_at": 1_784_020_800,
        "ready": True,
        "observed_identity": {"source_revision": "2" * 40, "version": "1.2.2"},
    },
    "sandbox_docker": {
        "health": "unknown",
        "required": True,
    },
    "model_relay": {
        "health": "identity_mismatch",
        "required": True,
        "observed_at": 1_784_020_700,
        "ready": True,
        "model_ready": True,
        "observed_identity": {"source_revision": "c" * 40},
    },
    "pylon": {
        "health": "degraded",
        "required": True,
        "observed_at": 1_784_020_700,
        "ready": False,
    },
    "ollama": {
        "health": "unreachable",
        "required": True,
        "observed_at": 1_784_017_200,
    },
}


# A v10+ capacity that claims no occupied slot. The lease roster is derived from
# the ledger and not from this, so an idle claim is the cleanest way to show the
# two are independent: the platform answers with the leases it issued regardless
# of what the reporter says it is running.
_IDLE_CAPACITY: dict[str, object] = {
    "configured_slots": 2,
    "healthy_slots": ["slot-0", "slot-1"],
    "admission": "accepting",
    "active": [],
}


async def test_v22_heartbeat_persists_only_live_signed_confirmation_progress(
    app: FastAPI,
    client: httpx.AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    """The independent LongMem lane is visible but cannot forge Platform work."""
    agent_id = await _seed_agent(
        session_maker,
        status=AgentStatus.SCORED,
        name="confirmation-progress-agent",
        sha256="ef" * 32,
    )
    now = datetime.now(UTC)
    deadline = now + timedelta(minutes=90)
    bundle_id = uuid4()
    ticket_id = uuid4()
    async with session_maker() as session, session.begin():
        revision = ConfirmationBundleSettingsRevision(
            parent_revision=0,
            scope="*",
            settings={},
            checksum="a" * 64,
            reason="exercise signed confirmation heartbeat progress",
            actor="pytest@example.com",
        )
        session.add(revision)
        await session.flush()
        session.add(
            ConfirmationBundle(
                bundle_id=bundle_id,
                artifact_sha256="ef" * 32,
                bench_version=9,
                profile_revision="longmemeval-s-native-memory-tools-v2",
                profile_checksum="b" * 64,
                settings_revision=revision.revision,
                settings_checksum=revision.checksum,
                state="leased",
            )
        )
        await session.flush()
        session.add(
            ConfirmationBundleSubject(
                agent_id=agent_id,
                bench_version=9,
                artifact_sha256="ef" * 32,
                bundle_id=bundle_id,
                result_status="provisional",
                base_evidence_sha256="c" * 64,
                base_quality_micros=900_000,
                base_stderr_micros=10_000,
                base_model_factor_bps=10_000,
                base_tool_factor_bps=10_000,
            )
        )
        session.add(
            ConfirmationBundleTicket(
                ticket_id=ticket_id,
                bundle_id=bundle_id,
                validator_hotkey=_KEYPAIR.ss58_address,
                slot_id="longmem-0",
                status="issued",
                attempt=1,
                issued_at=now,
                deadline=deadline,
            )
        )
    _install_db(app, session_maker)
    _install_chain(app)
    capabilities = _quorum_capabilities()
    progress = {
        "bundle_id": str(bundle_id),
        "ticket_id": str(ticket_id),
        "agent_id": str(agent_id),
        "slot_id": "longmem-0",
        "stage": "running_confirmation",
        "completed": 17,
        "total": 500,
        "ticket_deadline": deadline.isoformat(),
    }
    accepted = await client.post(
        "/api/v1/validator/heartbeat",
        headers=_AUTH_HEADER,
        json=_heartbeat_payload(
            protocol_version=22,
            state="polling",
            timestamp=int(now.timestamp()),
            capabilities=capabilities,
            stack=_V7_STACK,
            stack_health=_V9_STACK_HEALTH,
            benchmark_capacity=_IDLE_CAPACITY,
            confirmation_progress=[progress],
        ),
    )
    assert accepted.status_code == 200, accepted.text
    async with session_maker() as session:
        stored = await session.get(ValidatorHeartbeat, _KEYPAIR.ss58_address)
        assert stored is not None
        assert stored.confirmation_progress is not None
        assert ConfirmationProgress.model_validate(
            stored.confirmation_progress[0]
        ) == ConfirmationProgress.model_validate(progress)
        assert stored.benchmark_capacity is not None
        assert stored.benchmark_capacity["active"] == []

    forged = {**progress, "ticket_id": str(uuid4())}
    dropped = await client.post(
        "/api/v1/validator/heartbeat",
        headers=_AUTH_HEADER,
        json=_heartbeat_payload(
            protocol_version=22,
            state="polling",
            timestamp=int(now.timestamp()) + 1,
            capabilities=capabilities,
            stack=_V7_STACK,
            stack_health=_V9_STACK_HEALTH,
            benchmark_capacity=_IDLE_CAPACITY,
            confirmation_progress=[forged],
        ),
    )
    assert dropped.status_code == 200, dropped.text
    async with session_maker() as session:
        stored = await session.get(ValidatorHeartbeat, _KEYPAIR.ss58_address)
        assert stored is not None
        assert stored.confirmation_progress == []


def _quorum_capabilities() -> dict[str, object]:
    """A fresh, mutable v12+ capability set that can serve the current era.

    Serving the era is new here, and it is not decoration. The public fleet view
    grades a validator ``critical`` when it cannot serve the benchmark being
    scored, ahead of every host-metric and stack finding -- and with no rollout
    row at all the era is now the floor (v7), not ``DEFAULT_BENCH_VERSION``. A
    capability set advertising only ``[2, 3]`` therefore reads as
    ``software_obsolete``, which swamps the badge the probe and stall tests are
    actually asserting on. Protocol 12 is exactly the floor at which a heartbeat
    may advertise v7, so a "v12+ capability set" that could not is a fixture
    describing a validator that cannot exist.
    """
    capabilities = json.loads(json.dumps(_V9_CAPABILITIES))
    capabilities["signed_score_quorum"] = True
    capabilities["ticket_inference"] = True
    capabilities["scorer_benchmarks"] = _scorer_capable_capabilities(
        now=datetime.now(UTC), versions=(_BENCH_VERSION,)
    )["scorer_benchmarks"]
    return dict(capabilities)


def _screener_heartbeat_payload(
    *, timestamp: int, system_metrics: dict[str, object]
) -> dict[str, object]:
    metrics = SystemMetrics.model_validate(system_metrics)
    message = (
        "ditto-screener-heartbeat:v1:"
        f"{_KEYPAIR.ss58_address}:0.4.2:1:{SCREENING_POLICY_VERSION}:polling::"
        f"{system_metrics_signing_token(metrics)}:{timestamp}"
    )
    return {
        "screener_hotkey": _KEYPAIR.ss58_address,
        "software_version": "0.4.2",
        "protocol_version": 1,
        "policy_version": SCREENING_POLICY_VERSION,
        "state": "polling",
        "timestamp": timestamp,
        "signature": _KEYPAIR.sign(message.encode()).hex(),
        "system_metrics": system_metrics,
    }


# --- Queue -----------------------------------------------------------------


class TestHeartbeat:
    async def test_v23_persists_and_publicly_projects_only_closed_updater_state(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        _install_db(app, session_maker)
        _install_chain(app)
        timestamp = int(datetime.now(UTC).timestamp())
        current = "ghcr.io/ditto-assistant/ditto-subnet-stack@sha256:" + "a" * 64
        candidate = "ghcr.io/ditto-assistant/ditto-subnet-stack@sha256:" + "b" * 64
        updater = {
            "enabled": True,
            "channel": "compat-2",
            "state": "backoff",
            "current_descriptor": current,
            "current_version": "0.63.1",
            "candidate_descriptor": candidate,
            "candidate_version": "0.64.0",
            "failed_candidate_count": 2,
            "retry_after": timestamp + 900,
            "suppressed": False,
            "last_failure_at": timestamp - 30,
            "last_failure_reason": "candidate_readiness_failed",
            "observed_at": timestamp,
        }
        payload = _heartbeat_payload(
            timestamp=timestamp,
            protocol_version=23,
            capabilities=_quorum_capabilities(),
            stack=_V7_STACK,
            stack_health=_V9_STACK_HEALTH,
            benchmark_capacity=_IDLE_CAPACITY,
            confirmation_progress=[],
            updater_status=updater,
        )

        response = await client.post(
            "/api/v1/validator/heartbeat", headers=_AUTH_HEADER, json=payload
        )
        assert response.status_code == 200, response.text
        async with session_maker() as session:
            row = await session.get(ValidatorHeartbeat, _VALIDATOR_HOTKEY)
            assert row is not None
            assert row.updater_status == updater

        fleet = (await client.get("/api/v1/public/validators")).json()
        member = next(
            item
            for item in fleet["validators"]
            if item["validator_hotkey"] == _VALIDATOR_HOTKEY
        )
        assert member["updater_status"] == {
            **updater,
            "transaction_phase": None,
            "last_success_at": None,
            "self_refresh_installed": None,
            "self_refresh_revision": None,
            "self_refresh_last_success_at": None,
        }
        assert "error" not in json.dumps(member["updater_status"])

        malformed = dict(payload)
        malformed["updater_status"] = {**updater, "journal": "secret host log"}
        accepted = await client.post(
            "/api/v1/validator/heartbeat", headers=_AUTH_HEADER, json=malformed
        )
        assert accepted.status_code == 200, accepted.text
        async with session_maker() as session:
            row = await session.get(ValidatorHeartbeat, _VALIDATOR_HOTKEY)
            assert row is not None
            assert row.updater_status == updater

    async def test_v32_persists_and_publishes_host_specs(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        _install_db(app, session_maker)
        _install_chain(app)
        timestamp = int(datetime.now(UTC).timestamp())
        specs = {
            "cpu_count": 16,
            "cpu_physical_cores": 8,
            "memory_total_mib": 65_536,
            "disk_total_gib": 500,
            "architecture": "x86_64",
        }
        common: dict[str, Any] = {
            "timestamp": timestamp,
            "protocol_version": 32,
            "capabilities": _quorum_capabilities(),
            "stack": _V7_STACK,
            "stack_health": _V9_STACK_HEALTH,
            "benchmark_capacity": _IDLE_CAPACITY,
            "confirmation_progress": [],
            "updater_status": {
                "enabled": True,
                "channel": "compat-2",
                "state": "idle",
                "current_descriptor": (
                    "ghcr.io/ditto-assistant/ditto-subnet-stack@sha256:" + "a" * 64
                ),
                "current_version": "0.370.0",
                "candidate_descriptor": None,
                "candidate_version": None,
                "failed_candidate_count": 0,
                "retry_after": None,
                "suppressed": False,
                "last_failure_at": None,
                "last_failure_reason": None,
                "observed_at": timestamp,
                "self_refresh_installed": False,
            },
        }
        # A failed probe omits the block and signs the v23 domain.
        without = await client.post(
            "/api/v1/validator/heartbeat",
            headers=_AUTH_HEADER,
            json=_heartbeat_payload(**common),
        )
        assert without.status_code == 200, without.text

        announced = await client.post(
            "/api/v1/validator/heartbeat",
            headers=_AUTH_HEADER,
            json=_heartbeat_payload(
                **{**common, "timestamp": timestamp + 1}, host_specs=specs
            ),
        )
        assert announced.status_code == 200, announced.text
        async with session_maker() as session:
            row = await session.get(ValidatorHeartbeat, _VALIDATOR_HOTKEY)
            assert row is not None
            assert row.host_specs == specs

        fleet = (await client.get("/api/v1/public/validators")).json()
        member = next(
            item
            for item in fleet["validators"]
            if item["validator_hotkey"] == _VALIDATOR_HOTKEY
        )
        assert member["host_specs"] == specs

        # A later failed probe keeps the last announced hardware.
        omitted = await client.post(
            "/api/v1/validator/heartbeat",
            headers=_AUTH_HEADER,
            json=_heartbeat_payload(**{**common, "timestamp": timestamp + 2}),
        )
        assert omitted.status_code == 200, omitted.text
        async with session_maker() as session:
            row = await session.get(ValidatorHeartbeat, _VALIDATOR_HOTKEY)
            assert row is not None
            assert row.host_specs == specs

        # The specs are signed: an inflated RAM figure fails verification.
        tampered = _heartbeat_payload(
            **{**common, "timestamp": timestamp + 3}, host_specs=specs
        )
        tampered["host_specs"] = {**specs, "memory_total_mib": 262_144}
        rejected = await client.post(
            "/api/v1/validator/heartbeat", headers=_AUTH_HEADER, json=tampered
        )
        assert rejected.status_code == 401, rejected.text

        # Below v32 the block is refused outright.
        legacy = _heartbeat_payload(**{**common, "protocol_version": 31})
        legacy["host_specs"] = specs
        refused = await client.post(
            "/api/v1/validator/heartbeat", headers=_AUTH_HEADER, json=legacy
        )
        assert refused.status_code == 422, refused.text

    async def test_v27_persists_and_publishes_the_weights_fold(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        _install_db(app, session_maker)
        _install_chain(app)
        timestamp = int(datetime.now(UTC).timestamp())
        updater = {
            "enabled": True,
            "channel": "compat-2",
            "state": "idle",
            "current_descriptor": (
                "ghcr.io/ditto-assistant/ditto-subnet-stack@sha256:" + "a" * 64
            ),
            "current_version": "0.250.0",
            "candidate_descriptor": None,
            "candidate_version": None,
            "failed_candidate_count": 0,
            "retry_after": None,
            "suppressed": False,
            "last_failure_at": None,
            "last_failure_reason": None,
            "observed_at": timestamp,
            "self_refresh_installed": False,
        }
        fold = {
            "epoch_index": 25_028,
            "ledger_digest": "cd" * 32,
            "vector_digest": "ef" * 32,
            "champion_agent_id": str(UUID(int=43)),
            "folded_at": timestamp - 5,
        }
        common: dict[str, Any] = {
            "timestamp": timestamp,
            "protocol_version": 27,
            "capabilities": _quorum_capabilities(),
            "stack": _V7_STACK,
            "stack_health": _V9_STACK_HEALTH,
            "benchmark_capacity": _IDLE_CAPACITY,
            "confirmation_progress": [],
            "updater_status": updater,
        }
        # A v27 validator that has not folded yet signs on the v23 domain.
        without = await client.post(
            "/api/v1/validator/heartbeat",
            headers=_AUTH_HEADER,
            json=_heartbeat_payload(**common),
        )
        assert without.status_code == 200, without.text

        with_fold = await client.post(
            "/api/v1/validator/heartbeat",
            headers=_AUTH_HEADER,
            json=_heartbeat_payload(
                **{**common, "timestamp": timestamp + 1}, weights_fold=fold
            ),
        )
        assert with_fold.status_code == 200, with_fold.text
        async with session_maker() as session:
            row = await session.get(ValidatorHeartbeat, _VALIDATOR_HOTKEY)
            assert row is not None
            assert row.weights_fold == fold
            from ditto.db.models import ValidatorWeightsFoldHistory

            history = (await session.scalars(select(ValidatorWeightsFoldHistory))).all()
            assert len(history) == 1
            assert history[0].weights_fold == fold
            assert history[0].signed_heartbeat is not None
            assert history[0].signed_heartbeat["weights_fold"] == fold
            assert history[0].signature == history[0].signed_heartbeat["signature"]

        fleet = (await client.get("/api/v1/public/validators")).json()
        member = next(
            item
            for item in fleet["validators"]
            if item["validator_hotkey"] == _VALIDATOR_HOTKEY
        )
        assert member["weights_fold"] == fold

        # The fold is signed: a tampered digest fails verification.
        tampered = _heartbeat_payload(
            **{**common, "timestamp": timestamp + 2}, weights_fold=fold
        )
        tampered["weights_fold"] = {**fold, "vector_digest": "00" * 32}
        rejected = await client.post(
            "/api/v1/validator/heartbeat", headers=_AUTH_HEADER, json=tampered
        )
        assert rejected.status_code == 401
        async with session_maker() as session:
            assert (
                len((await session.scalars(select(ValidatorWeightsFoldHistory))).all())
                == 1
            )

        # A fold on a pre-v27 protocol is a contract violation, not a heartbeat.
        old = _heartbeat_payload(
            **{**common, "protocol_version": 26, "timestamp": timestamp + 3},
            weights_fold=fold,
        )
        assert (
            await client.post(
                "/api/v1/validator/heartbeat", headers=_AUTH_HEADER, json=old
            )
        ).status_code in (401, 422)

    async def test_pre_v23_heartbeat_remains_valid_without_updater_state(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        _install_db(app, session_maker)
        _install_chain(app)
        payload = _heartbeat_payload(
            protocol_version=22,
            capabilities=_quorum_capabilities(),
            stack=_V7_STACK,
            stack_health=_V9_STACK_HEALTH,
            benchmark_capacity=_IDLE_CAPACITY,
            confirmation_progress=[],
        )

        assert (
            await client.post(
                "/api/v1/validator/heartbeat", headers=_AUTH_HEADER, json=payload
            )
        ).status_code == 200

    async def test_v10_persists_and_publishes_every_active_slot(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        engine: AsyncEngine,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        first = await _seed_agent(
            session_maker, status=AgentStatus.EVALUATING, name="slot-a"
        )
        second = await _seed_agent(
            session_maker,
            status=AgentStatus.EVALUATING,
            name="slot-b",
            miner_hotkey="5SecondMiner" + "x" * 35,
        )
        await _seed_ticket(session_maker, first, slot_id="slot-0")
        await _seed_ticket(session_maker, second, slot_id="slot-1")
        _install_db(app, session_maker)
        _install_chain(app)
        first_progress = _progress("running_benchmark", completed=3, total=10)
        second_progress = _progress("running_benchmark", completed=7, total=10)
        capacity = {
            "configured_slots": 2,
            "healthy_slots": ["slot-0", "slot-1"],
            "admission": "accepting",
            "active": [
                {
                    "slot_id": "slot-0",
                    "agent_id": str(first),
                    "bench_version": _BENCH_VERSION,
                    "progress": first_progress,
                },
                {
                    "slot_id": "slot-1",
                    "agent_id": str(second),
                    "bench_version": _BENCH_VERSION,
                    "progress": second_progress,
                },
            ],
        }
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
            response = await client.post(
                "/api/v1/validator/heartbeat",
                headers=_AUTH_HEADER,
                json=_heartbeat_payload(
                    protocol_version=10,
                    state="running_benchmark",
                    active_agent_id=first,
                    benchmark_progress=first_progress,
                    capabilities=_V9_CAPABILITIES,
                    stack=_V7_STACK,
                    stack_health=_V9_STACK_HEALTH,
                    benchmark_capacity=capacity,
                ),
            )
        finally:
            event.remove(engine.sync_engine, "before_cursor_execute", record_statement)
        assert response.status_code == 200, response.text
        slot_ticket_reads = [
            statement
            for statement in statements
            if "FROM validator_tickets" in statement
            and "validator_tickets.slot_id" in statement
        ]
        # Validation plus SKIP-LOCKED first-report stamping: constant at two
        # ticket round trips instead of two or three per active slot.
        assert len(slot_ticket_reads) == 2

        public = (await client.get("/api/v1/public/validators")).json()["validators"][0]
        assert public["configured_slots"] == 2
        assert public["healthy_slots"] == ["slot-0", "slot-1"]
        assert public["admission"] == "accepting"
        assert [item["slot_id"] for item in public["active_benchmarks"]] == [
            "slot-0",
            "slot-1",
        ]
        assert public["active_benchmark"] == public["active_benchmarks"][0]

    async def test_v17_answers_with_the_leases_the_ledger_holds(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        """The roster is the platform's assignment truth, not the reporter's."""
        first = await _seed_agent(session_maker, status=AgentStatus.EVALUATING)
        second = await _seed_agent(session_maker, status=AgentStatus.EVALUATING)
        await _seed_ticket(session_maker, first, slot_id="slot-0")
        await _seed_ticket(session_maker, second, slot_id="slot-1", bench_version=3)
        _install_db(app, session_maker)
        _install_chain(app)

        response = await client.post(
            "/api/v1/validator/heartbeat",
            headers=_AUTH_HEADER,
            json=_heartbeat_payload(
                protocol_version=17,
                capabilities=_quorum_capabilities(),
                stack=_V7_STACK,
                stack_health=_V9_STACK_HEALTH,
                benchmark_capacity=_IDLE_CAPACITY,
            ),
        )

        assert response.status_code == 200, response.text
        body = response.json()
        assert body["accepted"] is True
        assert [(lease["slot_id"], lease["agent_id"]) for lease in body["leases"]] == [
            ("slot-0", str(first)),
            ("slot-1", str(second)),
        ]
        # One live-era lease and one grandfathered v3 lease still draining --
        # which is the shape that makes the point: the roster reports the era
        # of each lease the ledger holds, not one era for the whole fleet.
        assert [lease["bench_version"] for lease in body["leases"]] == [
            _BENCH_VERSION,
            3,
        ]
        for lease in body["leases"]:
            assert datetime.fromisoformat(lease["deadline"]) == _TICKET_DEADLINE

    async def test_heartbeat_reply_carries_the_live_sandbox_memory_cap(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """A host admitting no slot gets no lease, so this is how it learns the cap.

        An unreadable cap never fails the heartbeat: ``null`` means "keep the
        cap you last saw".
        """
        _install_db(app, session_maker)
        _install_chain(app)

        async def post() -> httpx.Response:
            return await client.post(
                "/api/v1/validator/heartbeat",
                headers=_AUTH_HEADER,
                json=_heartbeat_payload(
                    protocol_version=17,
                    capabilities=_quorum_capabilities(),
                    stack=_V7_STACK,
                    stack_health=_V9_STACK_HEALTH,
                    benchmark_capacity=_IDLE_CAPACITY,
                ),
            )

        response = await post()
        assert response.status_code == 200, response.text
        # No operator revision: the published default cap.
        assert response.json()["sandbox_memory_limit_mib"] == 6144

        async def unreadable(_session_maker: object) -> object:
            raise RuntimeError("settings store down")

        monkeypatch.setattr(
            app.state.inference_concurrency_settings, "resolve", unreadable
        )
        # A fresh signature second: heartbeats are rate limited per second.
        await asyncio.sleep(1.1)
        response = await post()
        assert response.status_code == 200, response.text
        assert response.json()["sandbox_memory_limit_mib"] is None

    async def test_a_failed_roster_read_answers_null_and_never_an_empty_list(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """A broken read must degrade to silence, never to "you hold nothing".

        This is the single most dangerous line in the feature. A reporter cancels
        on an authoritative empty roster, so answering ``[]`` when the query blew
        up would kill every run on the fleet at once. Absence of information has
        to stay absence of information -- the same inverted burden of proof that
        #437, #443 and #496 each had to be written to restore.
        """
        agent_id = await _seed_agent(session_maker, status=AgentStatus.EVALUATING)
        await _seed_ticket(session_maker, agent_id, slot_id="slot-0")
        _install_db(app, session_maker)
        _install_chain(app)

        async def boom(*_args: object, **_kwargs: object) -> list[ValidatorTicket]:
            raise RuntimeError("lease roster read exploded")

        monkeypatch.setattr(
            "ditto.api_server.endpoints.validator.list_validator_live_leases", boom
        )

        response = await client.post(
            "/api/v1/validator/heartbeat",
            headers=_AUTH_HEADER,
            json=_heartbeat_payload(
                protocol_version=17,
                capabilities=_quorum_capabilities(),
                stack=_V7_STACK,
                stack_health=_V9_STACK_HEALTH,
                benchmark_capacity=_IDLE_CAPACITY,
            ),
        )

        assert response.status_code == 200, response.text
        body = response.json()
        assert body["leases"] is None
        # Liveness still lands: a failed roster read is not a failed heartbeat.
        assert body["accepted"] is True
        async with session_maker() as session:
            stored = await session.get(ValidatorHeartbeat, _VALIDATOR_HOTKEY)
            assert stored is not None
            assert stored.protocol_version == 17

    async def test_v15_publishes_the_evidence_behind_the_scorer_status(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        """The TAO.com sidecar, end to end.

        Its ``/v1/capabilities`` route 404d, so the validator reported
        ``legacy_v2`` with every identity field null -- byte-identical to a real
        pre-capabilities scorer. The fleet view read ``warning`` beside
        ``accepting`` while the validator took leases it could never finish.
        With the probe the same heartbeat is publicly ``critical`` and says why.
        """
        _install_db(app, session_maker)
        _install_chain(app)
        capabilities = _quorum_capabilities()
        capabilities["scorer_benchmarks"] = {
            "status": "legacy_v2",
            "supported_bench_versions": [2],
            "probe": {
                "outcome": "http_error",
                "observed_at": 1_784_020_800,
                "http_status": 404,
                "consecutive_failures": 97,
            },
        }
        capacity = {
            "configured_slots": 1,
            "healthy_slots": ["slot-0"],
            "admission": "accepting",
            "active": [],
        }

        accepted = await client.post(
            "/api/v1/validator/heartbeat",
            headers=_AUTH_HEADER,
            json=_heartbeat_payload(
                protocol_version=15,
                capabilities=capabilities,
                stack=_V7_STACK,
                stack_health=_V9_STACK_HEALTH,
                benchmark_capacity=capacity,
            ),
        )
        assert accepted.status_code == 200, accepted.text

        public = (await client.get("/api/v1/public/validators")).json()["validators"][0]
        assert public["scorer_liveness"] == "not_serving"
        assert public["health"] == "critical"
        assert "scorer not serving: http 404 (97 in a row)" in public["health_reasons"]
        probe = public["capabilities"]["scorer_benchmarks"]["probe"]
        assert probe["outcome"] == "http_error"
        assert probe["http_status"] == 404
        assert probe.get("last_served_at") is None
        # Admission semantics are deliberately untouched by this change: the
        # validator is now visibly broken, and whether it should stop accepting
        # work is a separate fleet-wide policy decision.
        assert public["admission"] == "accepting"

    async def test_probe_evidence_requires_protocol_v15(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        """A validator cannot claim an old protocol and send a new field.

        The signed envelope and the declared protocol have to agree, or the
        platform cannot reason about what a given protocol number guarantees.
        """
        _install_db(app, session_maker)
        _install_chain(app)
        capabilities = _quorum_capabilities()
        scorer = cast(dict[str, object], capabilities["scorer_benchmarks"])
        scorer["probe"] = {
            "outcome": "served",
            "observed_at": 1_784_020_800,
            "http_status": 200,
            "last_served_at": 1_784_020_800,
        }
        capacity = {
            "configured_slots": 1,
            "healthy_slots": ["slot-0"],
            "admission": "accepting",
            "active": [],
        }

        rejected = await client.post(
            "/api/v1/validator/heartbeat",
            headers=_AUTH_HEADER,
            json=_heartbeat_payload(
                protocol_version=14,
                capabilities=capabilities,
                stack=_V7_STACK,
                stack_health=_V9_STACK_HEALTH,
                benchmark_capacity=capacity,
            ),
        )
        assert rejected.status_code == 422, rejected.text

        accepted = await client.post(
            "/api/v1/validator/heartbeat",
            headers=_AUTH_HEADER,
            json=_heartbeat_payload(
                protocol_version=15,
                capabilities=capabilities,
                stack=_V7_STACK,
                stack_health=_V9_STACK_HEALTH,
                benchmark_capacity=capacity,
            ),
        )
        assert accepted.status_code == 200, accepted.text

    async def test_a_v14_validator_keeps_working_against_a_v15_platform(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        """Old validators must be unaffected while the fleet rolls forward.

        Nothing about their signing bytes changed, so the only observable
        difference is that they read ``unreported`` rather than claiming a
        liveness they never measured.
        """
        _install_db(app, session_maker)
        _install_chain(app)
        capacity = {
            "configured_slots": 1,
            "healthy_slots": ["slot-0"],
            "admission": "accepting",
            "active": [],
        }

        accepted = await client.post(
            "/api/v1/validator/heartbeat",
            headers=_AUTH_HEADER,
            json=_heartbeat_payload(
                protocol_version=14,
                capabilities=_quorum_capabilities(),
                stack=_V7_STACK,
                stack_health=_V9_STACK_HEALTH,
                benchmark_capacity=capacity,
            ),
        )
        assert accepted.status_code == 200, accepted.text

        public = (await client.get("/api/v1/public/validators")).json()["validators"][0]
        assert public["scorer_liveness"] == "unreported"
        assert public["health"] != "critical"
        assert public["capabilities"]["scorer_benchmarks"]["probe"] is None
        # No scorer-liveness reason is invented for software that cannot report
        # one; the reasons it does carry are the pre-existing stack findings.
        assert not [
            reason
            for reason in public["health_reasons"]
            if reason.startswith("scorer ")
        ]

    async def test_malformed_stored_stack_health_is_omitted_publicly(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        _install_db(app, session_maker)
        _install_chain(app)
        accepted = await client.post(
            "/api/v1/validator/heartbeat",
            headers=_AUTH_HEADER,
            json=_heartbeat_payload(
                protocol_version=9,
                capabilities=_V9_CAPABILITIES,
                stack=_V7_STACK,
                stack_health=_V9_STACK_HEALTH,
            ),
        )
        assert accepted.status_code == 200, accepted.text
        async with session_maker() as session, session.begin():
            row = await session.get(ValidatorHeartbeat, _VALIDATOR_HOTKEY)
            assert row is not None
            row.stack_health = {"hostname": "validator-vm", "logs": ["leak"]}

        public = (await client.get("/api/v1/public/validators")).json()["validators"][0]
        assert public["stack_health"] is None

    async def test_v7_rejects_missing_contradictory_and_tampered_identity(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        _install_db(app, session_maker)
        _install_chain(app)

        missing = _heartbeat_payload()
        missing["protocol_version"] = 7
        assert (
            await client.post(
                "/api/v1/validator/heartbeat", headers=_AUTH_HEADER, json=missing
            )
        ).status_code == 422

        contradictory = {**_V7_CAPABILITIES, "source_build_fallback": False}
        payload = _heartbeat_payload(
            protocol_version=7,
            capabilities=_V7_CAPABILITIES,
            stack=_V7_STACK,
        )
        payload["capabilities"] = contradictory
        rejected = await client.post(
            "/api/v1/validator/heartbeat", headers=_AUTH_HEADER, json=payload
        )
        assert rejected.status_code == 422

        tampered = _heartbeat_payload(
            protocol_version=7,
            capabilities=_V7_CAPABILITIES,
            stack=_V7_STACK,
        )
        tampered_stack = dict(_V7_STACK)
        tampered_stack["compose_schema"] = 2
        tampered["stack"] = tampered_stack
        rejected = await client.post(
            "/api/v1/validator/heartbeat", headers=_AUTH_HEADER, json=tampered
        )
        assert rejected.status_code == 401

    async def test_early_stage_past_threshold_flags_stalled_and_warns(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        """A wedged early stage is surfaced on the run, whatever the badge says.

        ``stalled=True`` on the active benchmark is the claim, and it is
        unchanged. The fleet-health badge that used to accompany it is not:
        this validator reports protocol 4, and ``protocol_serves_version`` puts
        the floor for advertising v7 at protocol 12, so it now cannot serve the
        era being scored at all. The public view grades that ``critical`` ahead
        of every host-metric and stall finding, deliberately -- a validator that
        can complete no lease is a worse problem than a slow one, and must not
        read like a warning.

        So "warning" is not reachable for this fixture any more, and asserting
        it would only be asserting that the era is still v2. The stall is still
        proven, on the run itself and in the reasons.
        """
        agent_id = await _seed_agent(session_maker, status=AgentStatus.EVALUATING)
        issued = datetime.now(UTC) - timedelta(minutes=20)
        await _seed_ticket(session_maker, agent_id, issued_at=issued)
        _install_db(app, session_maker)
        _install_chain(app)
        response = await client.post(
            "/api/v1/validator/heartbeat",
            headers=_AUTH_HEADER,
            json=_heartbeat_payload(
                protocol_version=4,
                state="running_benchmark",
                active_agent_id=agent_id,
                benchmark_progress=_progress("building_harness"),
            ),
        )
        assert response.status_code == 200, response.text
        validator = (await client.get("/api/v1/public/validators")).json()[
            "validators"
        ][0]
        assert validator["active_benchmark"]["stage"] == "building_harness"
        assert validator["active_benchmark"]["stalled"] is True
        assert validator["health"] == "critical"
        # The stall is still named, so it is surfaced rather than swallowed by
        # the obsolescence verdict that outranks it.
        assert any("stalled" in reason for reason in validator["health_reasons"]), (
            validator["health_reasons"]
        )

    async def test_operations_snapshot_is_atomic_and_synchronized(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        agent_id = await _seed_agent(session_maker, status=AgentStatus.EVALUATING)
        await _seed_ticket(session_maker, agent_id)
        _install_db(app, session_maker)
        _install_chain(app)
        heartbeat = await client.post(
            "/api/v1/validator/heartbeat",
            headers=_AUTH_HEADER,
            json=_heartbeat_payload(
                protocol_version=2,
                state="running_benchmark",
                active_agent_id=agent_id,
            ),
        )
        assert heartbeat.status_code == 200, heartbeat.text

        response = await client.get("/api/v1/public/operations")
        assert response.status_code == 200
        assert response.headers["Cache-Control"] == (
            "public, max-age=5, stale-while-revalidate=30"
        )
        snapshot = response.json()
        # No rollout row at all, so this is the floor: with nothing durable on
        # record ``persisted_active_bench_version`` answers
        # MIN_SCOREABLE_BENCH_VERSION rather than DEFAULT_BENCH_VERSION, which
        # is frozen at 2 and names an era that can no longer be scored.
        assert snapshot["active_bench_version"] == _BENCH_VERSION
        assert snapshot["desired_bench_version"] == _BENCH_VERSION
        assert snapshot["benchmark_rollout_status"] == "inactive"
        assert snapshot["generated_at"] == snapshot["activity"]["generated_at"]
        assert snapshot["generated_at"] == snapshot["validators"]["generated_at"]
        validator = snapshot["validators"]["validators"][0]
        assert validator["assignment_state"] == "synchronized"
        assert validator["assigned_agent_id"] == str(agent_id)
        assert validator["reported_agent_id"] == str(agent_id)
        assert validator["active_agent_id"] == str(agent_id)
        activity = snapshot["activity"]["entries"][0]
        assert activity["status"] == "evaluating"
        assert activity["active_benchmarks"][0]["agent_id"] == str(agent_id)

        now = datetime.now(UTC)
        async with session_maker() as session, session.begin():
            rollout_id = uuid4()
            session.add(
                BenchmarkRollout(
                    rollout_id=rollout_id,
                    from_version=_BENCH_VERSION,
                    desired_version=_BENCH_VERSION + 1,
                    status="collecting",
                    cohort_size=5,
                    created_at=now,
                )
            )
        rollout_snapshot = (await client.get("/api/v1/public/operations")).json()
        assert rollout_snapshot["active_bench_version"] == _BENCH_VERSION
        assert rollout_snapshot["desired_bench_version"] == _BENCH_VERSION + 1
        assert rollout_snapshot["benchmark_rollout_status"] == "collecting"

    async def test_operations_snapshot_surfaces_different_reported_agent(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        assigned_id = await _seed_agent(session_maker, status=AgentStatus.EVALUATING)
        reported_id = await _seed_agent(
            session_maker, status=AgentStatus.EVALUATING, name="reported-agent"
        )
        now = datetime.now(UTC)
        # Lease older than the hand-off grace: the validator has had ample time to
        # pick this up and is instead reporting a different agent — a real mismatch.
        await _seed_ticket(
            session_maker, assigned_id, issued_at=now - timedelta(minutes=5)
        )
        await _seed_validator_heartbeat(session_maker, protocol_version=2)
        async with session_maker() as session, session.begin():
            heartbeat = await session.get(ValidatorHeartbeat, _VALIDATOR_HOTKEY)
            assert heartbeat is not None
            heartbeat.state = "running_benchmark"
            heartbeat.active_agent_id = reported_id
            heartbeat.reported_at = now
            heartbeat.seen_at = now
        _install_db(app, session_maker)

        snapshot = (await client.get("/api/v1/public/operations")).json()
        validator = snapshot["validators"]["validators"][0]
        assert validator["assignment_state"] == "assignment_mismatch"
        assert validator["assigned_agent_id"] == str(assigned_id)
        assert validator["assigned_agent_name"] == "alpha-agent"
        assert validator["reported_agent_id"] == str(reported_id)
        assert validator["active_agent_id"] is None
        assigned = next(
            entry
            for entry in snapshot["activity"]["entries"]
            if entry["agent_id"] == str(assigned_id)
        )
        assert assigned["status"] == "waiting_validator"
        assert assigned["active_benchmarks"] == []

    async def test_operations_snapshot_surfaces_stale_heartbeat_assignment(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        agent_id = await _seed_agent(session_maker, status=AgentStatus.EVALUATING)
        await _seed_ticket(session_maker, agent_id)
        stale = datetime.now(UTC) - timedelta(minutes=10)
        await _seed_validator_heartbeat(
            session_maker, protocol_version=2, seen_at=stale
        )
        async with session_maker() as session, session.begin():
            heartbeat = await session.get(ValidatorHeartbeat, _VALIDATOR_HOTKEY)
            assert heartbeat is not None
            heartbeat.state = "running_benchmark"
            heartbeat.active_agent_id = agent_id
        _install_db(app, session_maker)

        snapshot = (await client.get("/api/v1/public/operations")).json()
        validator = snapshot["validators"]["validators"][0]
        assert validator["assignment_state"] == "heartbeat_stale"
        assert validator["availability"] == "stale"
        assert validator["assigned_agent_id"] == str(agent_id)
        assert validator["reported_agent_id"] == str(agent_id)
        assert validator["active_agent_id"] is None
        assert snapshot["activity"]["entries"][0]["status"] == "waiting_validator"

    @pytest.mark.e2e
    async def test_v4_progresses_public_lifecycle_and_terminal_score_clears_it(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        """Fake build -> run -> finalize -> submit against one real ticket."""
        agent_id = await _seed_agent(session_maker, status=AgentStatus.EVALUATING)
        await _seed_ticket(session_maker, agent_id)
        _install_db(app, session_maker)
        _install_chain(app)
        timestamp = int(datetime.now(UTC).timestamp())
        stages = [
            _progress("preparing"),
            _progress("building_harness"),
            _progress("starting_harness"),
            _progress("running_benchmark", completed=0, total=114),
            _progress("running_benchmark", completed=51, total=114),
            _progress("finalizing", completed=114, total=114),
            _progress("submitting_result", completed=114, total=114),
        ]

        for offset, progress in enumerate(stages):
            response = await client.post(
                "/api/v1/validator/heartbeat",
                headers=_AUTH_HEADER,
                json=_heartbeat_payload(
                    protocol_version=4,
                    timestamp=timestamp + offset,
                    state="running_benchmark",
                    active_agent_id=agent_id,
                    benchmark_progress=progress,
                ),
            )
            assert response.status_code == 200, response.text
            public = (await client.get("/api/v1/public/validators")).json()
            shown = public["validators"][0]["active_benchmark"]
            assert shown["stage"] == progress["stage"]
            assert shown["agent_id"] == str(agent_id)

            if progress["stage"] == "running_benchmark" and progress["completed"] == 51:
                started_at = datetime.fromisoformat(
                    shown.pop("started_at").replace("Z", "+00:00")
                )
                assert started_at.tzinfo == UTC
                assert shown == {
                    "agent_id": str(agent_id),
                    "agent_name": "alpha-agent",
                    "bench_version": _BENCH_VERSION,
                    "stage": "running_benchmark",
                    "completed_checks": 51,
                    "total_checks": 114,
                    "percent": 44,
                    "stalled": False,
                    # ``slot_id`` joined the public payload in 9e81a3f
                    # (2026-07-22, bounded validator capacity); see
                    # ``api_models/public.py`` where it defaults to
                    # "slot-0". This exhaustive comparison was never
                    # updated and the test has been red on BOTH dialects
                    # since -- invisible because it is ``e2e``-marked and
                    # pytest addopts deselected ``e2e``.
                    "slot_id": "slot-0",
                    "purpose": "canonical_quorum",
                }
            if progress["stage"] in {"finalizing", "submitting_result"}:
                # Only a terminal stage may report a full bar.
                assert shown["percent"] == 100
                assert shown["completed_checks"] == shown["total_checks"] == 114

        pipeline = (
            await client.get(f"/api/v1/public/agent/{agent_id}/pipeline")
        ).json()
        attempt = pipeline["validation_attempts"][0]
        assert attempt["deadline"] is not None
        assert attempt["actively_running"] is True
        assert attempt["benchmark_progress"]["stage"] == "submitting_result"

        scored = await client.post(
            f"/api/v1/validator/agent/{agent_id}/score",
            json=_score_payload(agent_id),
        )
        assert scored.status_code == 200, scored.text
        fleet = (await client.get("/api/v1/public/validators")).json()
        assert fleet["validators"][0]["active_agent_id"] is None
        assert fleet["validators"][0]["active_benchmark"] is None
        activity = (await client.get("/api/v1/public/activity")).json()
        assert activity["entries"][0]["active_benchmarks"] == []

    async def test_v3_rejects_tampering_and_ignores_additive_metrics(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        _install_db(app, session_maker)
        _install_chain(app)
        timestamp = int(datetime.now(UTC).timestamp())
        metrics = {**_SYSTEM_METRICS, "collected_at": timestamp}
        payload = _heartbeat_payload(
            protocol_version=3, timestamp=timestamp, system_metrics=metrics
        )
        payload["system_metrics"]["memory_percent"] = 90  # type: ignore[index]
        tampered = await client.post(
            "/api/v1/validator/heartbeat", headers=_AUTH_HEADER, json=payload
        )
        assert tampered.status_code == 401

        malformed = _heartbeat_payload(
            protocol_version=3, timestamp=timestamp, system_metrics=metrics
        )
        malformed["system_metrics"]["hostname"] = "private"  # type: ignore[index]
        accepted = await client.post(
            "/api/v1/validator/heartbeat", headers=_AUTH_HEADER, json=malformed
        )
        assert accepted.status_code == 200, accepted.text

    async def test_rejects_stale_heartbeat(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        _install_db(app, session_maker)
        _install_chain(app)
        stale = int(datetime.now(UTC).timestamp()) - 301
        response = await client.post(
            "/api/v1/validator/heartbeat",
            headers=_AUTH_HEADER,
            json=_heartbeat_payload(timestamp=stale),
        )
        assert response.status_code == 401
        assert response.json()["error_code"] == ERROR_CODE_VALIDATOR_AUTH

    async def test_rejects_tampered_digest(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        _install_db(app, session_maker)
        _install_chain(app)
        payload = _heartbeat_payload()
        payload["code_digest"] = "cd" * 32
        response = await client.post(
            "/api/v1/validator/heartbeat",
            headers=_AUTH_HEADER,
            json=payload,
        )
        assert response.status_code == 401
        assert response.json()["error_code"] == ERROR_CODE_VALIDATOR_AUTH

    async def test_heartbeat_nonce_accepted_once_and_replay_rejected_with_409(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        _install_db(app, session_maker)
        _install_chain(app)
        nonce = uuid4()
        payload = _heartbeat_payload(nonce=nonce)
        first = await client.post(
            "/api/v1/validator/heartbeat",
            headers=_AUTH_HEADER,
            json=payload,
        )
        assert first.status_code == 200, first.text
        assert first.json()["accepted"] is True

        replay = await client.post(
            "/api/v1/validator/heartbeat",
            headers=_AUTH_HEADER,
            json=payload,
        )
        assert replay.status_code == 409, replay.text
        assert "nonce" in replay.text.lower()

        fresh = await client.post(
            "/api/v1/validator/heartbeat",
            headers=_AUTH_HEADER,
            json=_heartbeat_payload(nonce=uuid4()),
        )
        assert fresh.status_code == 200, fresh.text

    async def test_heartbeat_tampered_nonce_fails_signature_with_401(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        _install_db(app, session_maker)
        _install_chain(app)
        payload = _heartbeat_payload(nonce=uuid4())
        payload["nonce"] = str(uuid4())
        response = await client.post(
            "/api/v1/validator/heartbeat",
            headers=_AUTH_HEADER,
            json=payload,
        )
        assert response.status_code == 401, response.text
        assert response.json()["error_code"] == ERROR_CODE_VALIDATOR_AUTH

    async def test_heartbeat_legacy_without_nonce_respects_require_nonce_setting(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        _install_db(app, session_maker)
        _install_chain(app)

        app.state.config = replace(app.state.config, heartbeat_require_nonce=False)
        legacy_allowed = await client.post(
            "/api/v1/validator/heartbeat",
            headers=_AUTH_HEADER,
            json=_heartbeat_payload(),
        )
        assert legacy_allowed.status_code == 200, legacy_allowed.text

        app.state.config = replace(app.state.config, heartbeat_require_nonce=True)
        legacy_rejected = await client.post(
            "/api/v1/validator/heartbeat",
            headers=_AUTH_HEADER,
            json=_heartbeat_payload(),
        )
        assert legacy_rejected.status_code == 401, legacy_rejected.text
        assert legacy_rejected.json()["error_code"] == ERROR_CODE_VALIDATOR_AUTH

        with_nonce = await client.post(
            "/api/v1/validator/heartbeat",
            headers=_AUTH_HEADER,
            json=_heartbeat_payload(nonce=uuid4()),
        )
        assert with_nonce.status_code == 200, with_nonce.text


@contextlib.contextmanager
def _capture_artifact_audit_logs(
    caplog: pytest.LogCaptureFixture,
) -> Iterator[None]:
    """Capture the concrete audit logger even if another test replaced root handlers."""
    audit_logger = logging.getLogger("ditto.db.queries.artifact_fetch_audit")
    was_disabled = audit_logger.disabled
    audit_logger.disabled = False
    audit_logger.addHandler(caplog.handler)
    try:
        with caplog.at_level(logging.ERROR, logger=audit_logger.name):
            yield
    finally:
        audit_logger.removeHandler(caplog.handler)
        audit_logger.disabled = was_disabled


class TestArtifactFetchAudit:
    """Every served artifact must leave a durable, attributable row."""

    async def test_two_live_leases_at_different_versions_fail_closed(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        """A v13 round lease beside a v14 lease: the request names only the
        agent, so serving either version would mislabel the other run."""
        agent_id = await _seed_agent(session_maker, status=AgentStatus.SCORED)
        await _seed_ticket(
            session_maker,
            agent_id,
            bench_version=13,
            slot_id="slot-0",
            purpose=TicketPurpose.GENERATOR_ROUND,
        )
        await _seed_ticket(
            session_maker,
            agent_id,
            bench_version=14,
            slot_id="slot-1",
            purpose=TicketPurpose.BENCHMARK_CANARY,
        )
        _install_db(app, session_maker)
        _install_chain(app)
        _install_storage(app)

        response = await client.get(
            f"/api/v1/validator/agent/{agent_id}/artifact",
            headers=_artifact_headers(agent_id),
        )

        assert response.status_code == 409, response.text
        assert "more than one live lease" in response.text
        async with session_maker() as s:
            assert (await s.scalars(select(ArtifactFetchAudit))).all() == []


class TestArtifact:
    async def test_require_source_free_flag_refuses_tickets_and_never_serves_source(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        agent_id = await _seed_agent(session_maker, status=AgentStatus.EVALUATING)
        upload_id = uuid4()
        await _seed_ticket(session_maker, agent_id)
        async with session_maker() as s, s.begin():
            agent = await s.get(Agent, agent_id)
            assert agent is not None
            agent.screened_image_sha256 = "12" * 32
            agent.screened_image_size_bytes = 123
            agent.screened_image_id = "sha256:" + "34" * 32
            agent.screened_image_ref = f"ditto-screen/{agent_id}:latest"
            agent.screened_image_upload_id = upload_id
            agent.screened_image_verified_at = datetime.now(UTC)

        # Flag OFF (default): non-source-free validator still receives source URL.
        assert (
            app.state.config.validator_compatibility.require_source_free_screened_images
            is False
        )
        _install_db(app, session_maker)
        _install_chain(app)
        storage = _install_storage(app)
        await _seed_validator_heartbeat(
            session_maker,
            protocol_version=15,
            capabilities={
                "scorer_benchmarks": {
                    "status": "fresh_verified",
                    "source_free_screened_images": False,
                }
            },
        )
        off_response = await client.get(
            f"/api/v1/validator/agent/{agent_id}/artifact",
            headers=_artifact_headers(agent_id),
        )
        assert off_response.status_code == 200
        assert off_response.json()["download_url"] is not None
        assert off_response.json()["screened_image_url"] is not None

        # Enable the flag: artifact route must NEVER serve a source URL even for a
        # validator that does not advertise source_free_screened_images.
        app.state.config = replace(
            app.state.config,
            validator_compatibility=replace(
                app.state.config.validator_compatibility,
                require_source_free_screened_images=True,
            ),
        )
        storage.presigned_get_url.reset_mock()
        on_response = await client.get(
            f"/api/v1/validator/agent/{agent_id}/artifact",
            headers=_artifact_headers(agent_id),
        )
        assert on_response.status_code == 200
        on_body = on_response.json()
        assert on_body["download_url"] is None
        assert on_body["screened_image_url"].startswith("https://")
        image_key = f"{agent_id}/screened-images/{upload_id}.tar"
        assert [
            call.kwargs["key"] for call in storage.presigned_get_url.await_args_list
        ] == [image_key]

        # Ticket issuance refuses a non-source-free validator with HTTP 426.
        job_refused = await client.post(
            "/api/v1/validator/job",
            headers=_AUTH_HEADER,
            json=_job_payload(slot_id="slot-0"),
        )
        assert job_refused.status_code == 426
        assert "source_free_screened_images" in job_refused.json()["message"]

        # Unverified scorer status with source_free_screened_images=True is refused.
        await _seed_validator_heartbeat(
            session_maker,
            protocol_version=15,
            capabilities={
                "scorer_benchmarks": {
                    "status": "unverified",
                    "source_free_screened_images": True,
                }
            },
        )
        unverified_refused = await client.post(
            "/api/v1/validator/job",
            headers=_AUTH_HEADER,
            json=_job_payload(slot_id="slot-0"),
        )
        assert unverified_refused.status_code == 426
        assert "source_free_screened_images" in unverified_refused.json()["message"]

        # Without a screened image, flag ON refuses with 409 and never presigns source.
        async with session_maker() as s, s.begin():
            agent = await s.get(Agent, agent_id)
            assert agent is not None
            agent.screened_image_sha256 = None
            agent.screened_image_size_bytes = None
            agent.screened_image_id = None
            agent.screened_image_ref = None
            agent.screened_image_upload_id = None
            agent.screened_image_verified_at = None
        storage.presigned_get_url.reset_mock()
        no_image = await client.get(
            f"/api/v1/validator/agent/{agent_id}/artifact",
            headers=_artifact_headers(agent_id),
        )
        assert no_image.status_code == 409
        assert "validator source tarballs are disabled" in no_image.json()["message"]
        storage.presigned_get_url.assert_not_awaited()

        # Public fleet view surfaces source_free_screened_images, scorer status,
        # aggregate counts, and critical health + health_reasons when flag is ON.
        fleet_on = await client.get("/api/v1/public/validators")
        assert fleet_on.status_code == 200
        fleet_body = fleet_on.json()
        assert fleet_body["require_source_free_screened_images"] is True
        assert fleet_body["source_free_serving_count"] == 0
        row = fleet_body["validators"][0]
        assert row["source_free_screened_images"] is False
        assert row["health"] == "critical"
        assert any(
            "source-free screened images required" in reason
            for reason in row["health_reasons"]
        )

        # The dashboard operations snapshot applies the exact same source-free gate.
        ops_on = await client.get("/api/v1/public/operations")
        assert ops_on.status_code == 200, ops_on.text
        ops_fleet = ops_on.json()["validators"]
        assert ops_fleet["require_source_free_screened_images"] is True
        assert ops_fleet["source_free_serving_count"] == 0
        ops_row = ops_fleet["validators"][0]
        assert ops_row["source_free_screened_images"] is False
        assert ops_row["health"] == "critical"
        assert any(
            "source-free screened images required" in reason
            for reason in ops_row["health_reasons"]
        )

        # Switching flag back OFF clears the source-free critical health reason.
        app.state.config = replace(
            app.state.config,
            validator_compatibility=replace(
                app.state.config.validator_compatibility,
                require_source_free_screened_images=False,
            ),
        )
        fleet_off = await client.get("/api/v1/public/validators")
        assert fleet_off.status_code == 200
        off_row = fleet_off.json()["validators"][0]
        assert fleet_off.json()["require_source_free_screened_images"] is False
        assert not any(
            "source-free screened images required" in reason
            for reason in off_row["health_reasons"]
        )

        # Verified source-free validator is accepted past the compatibility gate
        # even when flag is ON.
        app.state.config = replace(
            app.state.config,
            validator_compatibility=replace(
                app.state.config.validator_compatibility,
                require_source_free_screened_images=True,
            ),
        )
        await _seed_validator_heartbeat(
            session_maker,
            protocol_version=15,
            capabilities={
                "scorer_benchmarks": {
                    "status": "fresh_verified",
                    "source_free_screened_images": True,
                }
            },
        )
        verified_job = await client.post(
            "/api/v1/validator/job",
            headers=_AUTH_HEADER,
            json=_job_payload(slot_id="slot-0"),
        )
        assert verified_job.status_code != 426

        # Non-validator routes (e.g. admin screening artifact) remain untouched
        # even when require_source_free_screened_images is True.
        admin_token = "test-admin-token-for-source-free-regression"
        app.state.config = replace(app.state.config, admin_api_token=admin_token)
        storage.presigned_get_url.reset_mock()
        admin_artifact = await client.get(
            f"/api/v1/admin/screening-submissions/{agent_id}/artifact",
            headers={
                "Authorization": f"Bearer {admin_token}",
                "X-Admin-Actor": "operator@example.com",
            },
        )
        assert admin_artifact.status_code == 200, admin_artifact.text
        assert admin_artifact.json()["download_url"] is not None

    async def test_public_validator_identity_without_signature_is_rejected(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        agent_id = await _seed_agent(session_maker, status=AgentStatus.EVALUATING)
        await _seed_ticket(session_maker, agent_id)
        _install_db(app, session_maker)
        _install_chain(app)
        _install_storage(app)

        response = await client.get(
            f"/api/v1/validator/agent/{agent_id}/artifact", headers=_AUTH_HEADER
        )

        assert response.status_code == 401

    async def test_replayed_artifact_proof_is_rejected(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        agent_id = await _seed_agent(session_maker, status=AgentStatus.EVALUATING)
        await _seed_ticket(session_maker, agent_id)
        _install_db(app, session_maker)
        _install_chain(app)
        _install_storage(app)
        headers = _artifact_headers(agent_id)

        first = await client.get(
            f"/api/v1/validator/agent/{agent_id}/artifact", headers=headers
        )
        replay = await client.get(
            f"/api/v1/validator/agent/{agent_id}/artifact", headers=headers
        )

        assert first.status_code == 200
        assert replay.status_code == 409


# --- Submit score ----------------------------------------------------------


class TestRequestJob:
    @pytest.fixture(autouse=True)
    async def _current_era(
        self, app: FastAPI, session_maker: async_sessionmaker[AsyncSession]
    ) -> None:
        """Put the fleet on the era these tests lease work in.

        Two things that used to come for free at v2 have to be stated now.
        ``active_bench_version`` answers ``DEFAULT_BENCH_VERSION`` (2) when no
        rollout row exists, and 2 is beneath the ticket floor, so the allocator
        cuts a lease the database refuses -- a 500 with nothing in it about
        benchmarks. And every v7 lease must carry an inference grant, so the
        routing policy has to exist before a job can be issued at all.

        The third precondition -- a heartbeat the fleet counts as v7-capable --
        is deliberately NOT seeded here: several tests in these classes are
        about the absence or the wrong shape of that heartbeat. Tests that want
        a job issued call ``_seed_capable_pool``.
        """
        await _seed_activated_era(session_maker)
        await _install_ticket_inference(app, session_maker)

    async def test_activated_rollout_tail_below_quorum_is_served_from_scored(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        """A frozen member stranded at 2/3 by activation gets its third lease.

        Activation closes on earned authority, so the open cohort lane stops,
        and the ordinary queue leases only ``evaluating``. The member must
        still be finished from a validator that has not scored it -- ahead of
        ordinary work, as the cohort was while the rollout was open.
        """
        rollout_id = await _seed_activated_era(session_maker)
        tail_id = await _seed_agent(
            session_maker,
            status=AgentStatus.SCORED,
            name="tail",
            miner_hotkey="5TailMiner",
            sha256="ab" * 32,
            created_at=datetime.now(UTC) - timedelta(days=3),
        )
        ordinary_id = await _seed_agent(
            session_maker, status=AgentStatus.EVALUATING, name="ordinary"
        )
        now = datetime.now(UTC)
        async with session_maker() as session, session.begin():
            session.add(
                BenchmarkRolloutMember(
                    rollout_id=rollout_id,
                    agent_id=tail_id,
                    position=1,
                    frozen_miner_hotkey="5TailMiner",
                    frozen_composite=0.9,
                )
            )
            for index, hotkey in enumerate(("5PeerOne", "5PeerTwo")):
                session.add(
                    Score(
                        agent_id=tail_id,
                        bench_version=_BENCH_VERSION,
                        validator_hotkey=hotkey,
                        run_id=f"tail-{index}",
                        signature="aa",
                        seed=index,
                        composite=0.8,
                        tool_mean=0.8,
                        memory_mean=0.8,
                        median_ms=100,
                        n=114,
                        details={"bench_version": _BENCH_VERSION},
                        generated_at=now,
                    )
                )
        await _seed_capable_pool(session_maker, keypairs=_KEYPAIRS[:1])
        app.state.session_maker = session_maker
        _install_db(app, session_maker)
        _install_chain(app)

        served = await client.post(
            "/api/v1/validator/job",
            headers=_AUTH_HEADER,
            json=_job_payload(slot_id=_SLOT_ID),
        )
        assert served.status_code == 200, served.text
        assert served.json()["agent_id"] == str(tail_id)
        async with session_maker() as session:
            ticket = await session.get(
                ValidatorTicket, (tail_id, _BENCH_VERSION, _VALIDATOR_HOTKEY)
            )
            assert ticket is not None
            assert ticket.status == TicketStatus.ISSUED
            assert ticket.purpose == TicketPurpose.CANONICAL_QUORUM
            assert (
                await session.get(
                    ValidatorTicket, (ordinary_id, _BENCH_VERSION, _VALIDATOR_HOTKEY)
                )
                is None
            )

    async def test_paused_validator_can_resume_its_live_lease(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        agent_id = await _seed_agent(session_maker, status=AgentStatus.EVALUATING)
        await _seed_ticket(
            session_maker,
            agent_id,
            deadline=datetime.now(UTC) + timedelta(minutes=30),
            slot_id=_SLOT_ID,
        )
        await _seed_capable_pool(session_maker, keypairs=(_KEYPAIR,))
        async with session_maker() as session, session.begin():
            session.add(
                ValidatorSlotSettingsRevision(
                    parent_revision=0,
                    scope="*",
                    settings={
                        "max_concurrent_slots": 2,
                        "disk_percent_ceiling": 90,
                        "memory_percent_ceiling": 90,
                        "cpu_percent_ceiling": 0,
                        "resource_block_percent_ceiling": 95,
                        "paused_validator_hotkeys": [_VALIDATOR_HOTKEY],
                    },
                    checksum="e" * 64,
                    reason="drain after the current lease",
                    actor="backroom:test",
                )
            )
        app.state.validator_slot_settings.invalidate()
        app.state.session_maker = session_maker
        _install_db(app, session_maker)
        _install_chain(app)

        response = await client.post(
            "/api/v1/validator/job",
            headers=_AUTH_HEADER,
            json=_job_payload(slot_id=_SLOT_ID),
        )

        assert response.status_code == 200, response.text
        assert response.json()["agent_id"] == str(agent_id)
        assert response.json()["slot_id"] == _SLOT_ID

    async def test_busy_dispatch_fence_returns_immediately_and_retries_same_nonce(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """A forced allocator interleaving neither waits nor burns the claim."""
        agent_id = await _seed_agent(session_maker, status=AgentStatus.EVALUATING)
        await _seed_capable_pool(session_maker, keypairs=(_KEYPAIR,))
        _install_db(app, session_maker)
        _install_chain(app)
        claim = _job_payload(slot_id=_SLOT_ID)
        nonce = UUID(claim["nonce"])
        fence_entered = asyncio.Event()
        release_contender = asyncio.Event()
        real_try_lock = validator_endpoint.try_lock_rollout_dispatch
        fence_results: list[bool] = []

        async def synchronized_try_lock(session: AsyncSession) -> bool:
            fence_entered.set()
            await release_contender.wait()
            result = await real_try_lock(session)
            fence_results.append(result)
            return result

        monkeypatch.setattr(
            validator_endpoint, "try_lock_rollout_dispatch", synchronized_try_lock
        )
        fence_monitor = DispatchFenceMonitor()
        monkeypatch.setattr(validator_endpoint, "DISPATCH_FENCE", fence_monitor)

        async with session_maker() as holder:
            await holder.begin()
            await holder.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:lock_key, 0))"),
                {"lock_key": ROLLOUT_DISPATCH_LOCK_KEY},
            )
            contender = asyncio.create_task(
                client.post("/api/v1/validator/job", headers=_AUTH_HEADER, json=claim)
            )
            try:
                # Loaded xdist workers can spend the old half-second budget in
                # ASGI/auth setup before reaching the allocator. Synchronize at
                # the real fence, then retain that budget for the actual query
                # and response. The holder stays locked through both stages.
                await asyncio.wait_for(fence_entered.wait(), timeout=5)
                async with asyncio.timeout(0.5):
                    release_contender.set()
                    response = await contender
            finally:
                if not contender.done():
                    contender.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await contender
            assert response.status_code == 204
            # The validator learns the gate clears in milliseconds, not that
            # the queue is empty.
            assert response.headers["X-Ditto-Decline-Reason"] == "allocator_busy"
            assert fence_results == [False]
            # The raw SQL holder is no tracked job poll.
            busy = fence_monitor.snapshot()
            assert busy["recent_busy_declines"] == 1
            assert busy["recent_busy_untracked_holder"] == 1
            assert busy["busy_by_validator"][0]["by_slot"] == {_SLOT_ID: 1}
            async with session_maker() as probe:
                assert await probe.get(ValidatorRequestNonce, nonce) is None
                assert (
                    await probe.scalar(
                        select(func.count())
                        .select_from(ValidatorTicket)
                        .where(ValidatorTicket.agent_id == agent_id)
                    )
                    == 0
                )
            await holder.rollback()

        retry = await client.post(
            "/api/v1/validator/job", headers=_AUTH_HEADER, json=claim
        )
        assert retry.status_code == 200, retry.text
        assert "X-Ditto-Decline-Reason" not in retry.headers
        assert fence_results == [False, True]
        held = fence_monitor.snapshot()
        assert held["holder"] is None
        assert held["recent_holds"] == 1
        assert held["hold_outcomes"] == {"issued": 1}
        assert held["holds_by_validator"][0]["validator_hotkey"] == (_VALIDATOR_HOTKEY)
        assert retry.json()["agent_id"] == str(agent_id)
        async with session_maker() as probe:
            assert await probe.get(ValidatorRequestNonce, nonce) is not None
            assert (
                await probe.scalar(
                    select(func.count())
                    .select_from(ValidatorTicket)
                    .where(
                        ValidatorTicket.agent_id == agent_id,
                        ValidatorTicket.validator_hotkey == _VALIDATOR_HOTKEY,
                    )
                )
                == 1
            )

    async def test_source_backfill_declines_while_the_new_era_has_work(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Previous-generation work is strictly last, fleet-wide.

        Reaching this helper only means the polling validator's own new-era
        lanes came back empty, which happens constantly while the queue is deep.
        Leasing a v6 artifact on that evidence takes a slot away from a v7 queue
        the validator simply could not see.

        Scoped to an OPEN rollout (``active_version`` is still the source era),
        because that is the only shape where the drain gate is the deciding one.
        Once v7 activates the era gate below refuses first, and always.
        """
        now = datetime.now(UTC)
        rollout = MagicMock(
            rollout_id=uuid4(),
            from_version=_BENCH_VERSION,
            desired_version=_BENCH_VERSION + 1,
            cohort_size=10,
        )
        session = AsyncMock()
        session.get_bind = MagicMock(
            return_value=MagicMock(dialect=MagicMock(name="sqlite"))
        )
        # No live lease on this slot, so the helper reaches new admission.
        session.scalar = AsyncMock(return_value=None)
        issue = AsyncMock(return_value=MagicMock())
        outstanding = AsyncMock(return_value=True)
        monkeypatch.setattr(
            "ditto.api_server.endpoints.validator.heartbeat_supports_version",
            MagicMock(return_value=True),
        )
        monkeypatch.setattr(
            "ditto.api_server.endpoints.validator.rollout_cohort_complete",
            AsyncMock(return_value=True),
        )
        monkeypatch.setattr("ditto.api_server.endpoints.validator.issue_ticket", issue)
        monkeypatch.setattr(
            "ditto.api_server.endpoints.validator.desired_era_work_outstanding",
            outstanding,
        )
        monkeypatch.setattr(
            "ditto.api_server.endpoints.validator._desired_era_capable_hotkeys",
            AsyncMock(return_value={"validator-a"}),
        )

        blocked = await _issue_source_backfill_ticket(
            session,
            rollout=rollout,
            heartbeat=MagicMock(),
            validator_hotkey="validator-a",
            now=now,
            active_version=_BENCH_VERSION,
            artifact_mode="screened_only",
            validator_running_benchmark=False,
            slot_id="slot-1",
            carryover_settings=PrevGenCarryoverSettings(enabled=True),
        )

        assert blocked is None
        issue.assert_not_awaited()
        outstanding.assert_awaited()

    async def test_source_backfill_honors_relaxed_open_rollout_policy(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """An explicit interleave policy also opens source-version backfill.

        Carryover and source backfill are the two previous-generation lanes.
        Requiring the full cohort unconditionally here made the shared
        ``require_cohort_complete=False`` operator setting effective for only
        the adopted lane, leaving legitimate source work idle through the
        entire rollout.
        """
        now = datetime.now(UTC)
        rollout = MagicMock(
            rollout_id=uuid4(),
            from_version=_BENCH_VERSION,
            desired_version=_BENCH_VERSION + 1,
            cohort_size=15,
        )
        session = AsyncMock()
        session.get_bind = MagicMock(
            return_value=MagicMock(dialect=MagicMock(name="sqlite"))
        )
        # No live source lease and no active source backfill consume the one-slot
        # floor. The compatible heartbeat list may be empty in this focused
        # helper test; capacity=1 is the intentional minimum.
        session.scalar = AsyncMock(side_effect=(None, 0))
        session.scalars = AsyncMock(
            return_value=MagicMock(all=MagicMock(return_value=[]))
        )
        issued = MagicMock()
        issue = AsyncMock(return_value=issued)
        complete = AsyncMock(return_value=False)
        monkeypatch.setattr(
            "ditto.api_server.endpoints.validator.heartbeat_supports_version",
            MagicMock(return_value=True),
        )
        monkeypatch.setattr(
            "ditto.api_server.endpoints.validator.rollout_cohort_complete", complete
        )
        monkeypatch.setattr("ditto.api_server.endpoints.validator.issue_ticket", issue)

        ticket = await _issue_source_backfill_ticket(
            session,
            rollout=rollout,
            heartbeat=MagicMock(),
            validator_hotkey="validator-a",
            now=now,
            active_version=_BENCH_VERSION,
            artifact_mode="screened_only",
            validator_running_benchmark=False,
            slot_id="slot-1",
            carryover_settings=PrevGenCarryoverSettings(
                enabled=True,
                require_cohort_complete=False,
                require_desired_era_drained=False,
            ),
        )

        assert ticket is issued
        complete.assert_not_awaited()
        issue.assert_awaited_once()

    async def test_source_backfill_will_not_resume_a_retired_era_lease(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Resumption is not exempt from the floor. This was the live v6 hole.

        The inverse of this test used to pass, and the reasoning behind it was
        sound in isolation: refusing to resume a running benchmark strands the
        lease and burns a retry attempt for a submission that did nothing
        wrong. The problem is what "resume" turned into once the era retired.

        The resume lookup sat ABOVE the retired-era gate, and ``request_job``
        resurrects the ACTIVATED v7 rollout to feed this lane -- and that row's
        ``from_version`` is 6. So an unexpired v6 lease re-issued itself on
        every poll, with no rollout open and no flag set, and the score at the
        end of it was validated against ``ticket.bench_version`` rather than
        the active version. v6 was scoreable in production the whole time.

        A lease for an era that can no longer be scored is not work in
        progress. The score it is heading toward will be refused by the ledger
        (410, ``ERROR_CODE_BENCH_VERSION_RETIRED``), so resuming it only holds
        a slot the live era does not get. In-flight leases now drain instead:
        they expire at their own deadline, at most ~90 minutes out, and nothing
        re-leases them.
        """
        now = datetime.now(UTC)
        rollout = MagicMock(
            rollout_id=uuid4(), from_version=6, desired_version=7, cohort_size=10
        )
        session = AsyncMock()
        session.get_bind = MagicMock(
            return_value=MagicMock(dialect=MagicMock(name="sqlite"))
        )
        issued = MagicMock()
        issue = AsyncMock(return_value=issued)
        outstanding = AsyncMock(return_value=True)
        monkeypatch.setattr(
            "ditto.api_server.endpoints.validator.heartbeat_supports_version",
            MagicMock(return_value=True),
        )
        monkeypatch.setattr(
            "ditto.api_server.endpoints.validator.rollout_cohort_complete",
            AsyncMock(return_value=True),
        )
        monkeypatch.setattr("ditto.api_server.endpoints.validator.issue_ticket", issue)
        monkeypatch.setattr(
            "ditto.api_server.endpoints.validator.desired_era_work_outstanding",
            outstanding,
        )

        ticket = await _issue_source_backfill_ticket(
            session,
            rollout=rollout,
            heartbeat=MagicMock(),
            validator_hotkey="validator-a",
            now=now,
            active_version=7,
            artifact_mode="screened_only",
            validator_running_benchmark=True,
            slot_id="slot-1",
            carryover_settings=PrevGenCarryoverSettings(enabled=True),
        )

        assert ticket is None
        issue.assert_not_awaited()
        # Refused on the era, before the resume lookup or the priority question.
        outstanding.assert_not_awaited()

    async def test_fresh_submission_lane_counts_only_live_reservations(
        self, session_maker: async_sessionmaker[AsyncSession]
    ) -> None:
        now = datetime.now(UTC)
        started_at = now - timedelta(minutes=1)
        validator_hotkey = "5ReservedLaneValidator"
        async with session_maker() as session, session.begin():
            for ordinal, deadline in enumerate(
                (now + timedelta(minutes=90), now + timedelta(minutes=90), now)
            ):
                agent_id = uuid4()
                session.add(
                    Agent(
                        agent_id=agent_id,
                        miner_hotkey=f"5ReservedMiner-{ordinal}",
                        name=f"reserved-lane-{ordinal}",
                        sha256=f"{ordinal + 10:064x}",
                        status=AgentStatus.EVALUATING,
                        screening_policy_version=SCREENING_POLICY_VERSION,
                        created_at=started_at,
                    )
                )
                session.add(
                    ValidatorTicket(
                        agent_id=agent_id,
                        bench_version=_BENCH_VERSION,
                        validator_hotkey=validator_hotkey,
                        slot_id=f"slot-{ordinal}",
                        status=TicketStatus.ISSUED,
                        issued_at=started_at,
                        deadline=deadline,
                        attempt_count=1,
                        created_at=started_at,
                    )
                )
            await session.flush()

            assert not await _fresh_submission_lane_due(
                session,
                validator_hotkey=validator_hotkey,
                bench_version=_BENCH_VERSION,
                rollout_started_at=started_at,
                now=now,
                settings=QueuePolicySettings(),
            )

    async def test_concurrent_lane_claims_serialize_before_counting(
        self, session_maker: async_sessionmaker[AsyncSession]
    ) -> None:
        now = datetime.now(UTC)
        started_at = now - timedelta(minutes=1)
        validator_hotkey = "5ConcurrentLaneValidator"
        settings = QueuePolicySettings(lane_cycle_size=2, fresh_submission_slots=(0,))
        async with session_maker() as first:
            if first.get_bind().dialect.name != "postgresql":
                return
            await first.begin()
            assert await _fresh_submission_lane_due(
                first,
                validator_hotkey=validator_hotkey,
                bench_version=_BENCH_VERSION,
                rollout_started_at=started_at,
                now=now,
                settings=settings,
            )

            async def second_claim() -> bool:
                async with session_maker() as second, second.begin():
                    return await _fresh_submission_lane_due(
                        second,
                        validator_hotkey=validator_hotkey,
                        bench_version=_BENCH_VERSION,
                        rollout_started_at=started_at,
                        now=now,
                        settings=settings,
                    )

            waiting = asyncio.create_task(second_claim())
            with pytest.raises(TimeoutError):
                await asyncio.wait_for(asyncio.shield(waiting), timeout=0.1)

            agent_id = uuid4()
            first.add(
                Agent(
                    agent_id=agent_id,
                    miner_hotkey="5ConcurrentLaneMiner",
                    name="concurrent-lane",
                    sha256="ef" * 32,
                    status=AgentStatus.EVALUATING,
                    screening_policy_version=SCREENING_POLICY_VERSION,
                    created_at=started_at,
                )
            )
            first.add(
                ValidatorTicket(
                    agent_id=agent_id,
                    bench_version=_BENCH_VERSION,
                    validator_hotkey=validator_hotkey,
                    status=TicketStatus.ISSUED,
                    issued_at=now,
                    deadline=now + timedelta(minutes=90),
                    attempt_count=1,
                    created_at=now,
                )
            )
            await first.commit()

            assert await asyncio.wait_for(waiting, timeout=5) is False

    @staticmethod
    async def _activate_benchmark(
        session_maker: async_sessionmaker[AsyncSession],
        agent_id: UUID,
        *,
        bench_version: int,
    ) -> None:
        now = datetime.now(UTC)
        # These fixtures activate v3/v4 -- eras that are retired now. In
        # production those rollout rows are real and grandfathered by the
        # NOT VALID floor; a fresh test database has to write them beneath a
        # lifted floor, which the helper restores on exit. The tests themselves
        # then run against a live floor, which is the state that matters.
        async with (
            session_maker() as session,
            retired_era_writes_allowed(session),
            session.begin(),
        ):
            agent = await session.get(Agent, agent_id)
            assert agent is not None
            agent.screening_policy_version = SCREENING_POLICY_VERSION
            agent.screened_image_sha256 = "12" * 32
            agent.screened_image_size_bytes = 123
            agent.screened_image_id = "sha256:" + "34" * 32
            agent.screened_image_ref = f"ditto-screen/{agent_id}:latest"
            agent.screened_image_upload_id = uuid4()
            agent.screened_image_verified_at = now
            # (from_version, desired_version) is UNIQUE, and the autouse
            # ``_current_era`` fixture may already have recorded this exact
            # transition. Attach to that row rather than inserting a duplicate.
            rollout_id = await session.scalar(
                select(BenchmarkRollout.rollout_id).where(
                    BenchmarkRollout.from_version == bench_version - 1,
                    BenchmarkRollout.desired_version == bench_version,
                )
            )
            if rollout_id is None:
                rollout_id = uuid4()
                session.add(
                    BenchmarkRollout(
                        rollout_id=rollout_id,
                        from_version=bench_version - 1,
                        desired_version=bench_version,
                        status="activated",
                        cohort_size=5,
                        created_at=now,
                        activated_at=now,
                    )
                )
            session.add(
                BenchmarkRolloutMember(
                    rollout_id=rollout_id,
                    agent_id=agent_id,
                    position=1,
                    frozen_miner_hotkey=agent.miner_hotkey,
                    frozen_composite=0.0,
                )
            )
            # ``_seed_agent`` already pins a dataset at the active era, so
            # activating that same era would collide on (agent_id,
            # bench_version). Only pin what is missing.
            if (await session.get(BenchmarkDataset, (agent_id, bench_version))) is None:
                session.add(
                    BenchmarkDataset(
                        agent_id=agent_id,
                        bench_version=bench_version,
                        seed=8675309,
                        sha256="cd" * 32,
                        run_size="full",
                    )
                )

    @staticmethod
    def _enable_compatibility_gate(app: FastAPI) -> None:
        app.state.config = replace(
            app.state.config,
            validator_compatibility=ValidatorCompatibilityConfig(
                minimum_software_version="0.7.0",
                minimum_protocol_version=4,
                heartbeat_max_age_seconds=300,
            ),
        )

    async def test_backroom_reads_the_validators_job_poll_outcomes(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        tally = validator_request_outcomes.RequestOutcomeTally()
        monkeypatch.setattr(validator_request_outcomes, "REQUEST_OUTCOMES", tally)
        await _seed_agent(session_maker, status=AgentStatus.EVALUATING)
        _install_db(app, session_maker)
        _install_chain(app)
        self._enable_compatibility_gate(app)
        admin_token = "test-admin-token-at-least-32-characters"
        app.state.config = replace(app.state.config, admin_api_token=admin_token)

        refused = await client.post(
            "/api/v1/validator/job", headers=_AUTH_HEADER, json=_job_payload()
        )
        forged = await client.post(
            "/api/v1/validator/job",
            headers={"X-Validator-Hotkey": "5Forged"},
            json=_job_payload(),
        )
        read = await client.get(
            "/api/v1/admin/validator-request-outcomes",
            headers={"Authorization": f"Bearer {admin_token}"},
        )

        assert refused.status_code == 428
        assert forged.status_code == 401
        body = read.json()
        assert body["unauthenticated"] == {"job:ValidatorAuthError": 1}
        [row] = body["validators"]
        assert (row["validator_hotkey"], row["lane"]) == (_VALIDATOR_HOTKEY, "job")
        assert row["last_outcome"] == "http_428"
        [outcome] = row["outcomes"]
        assert (outcome["total"], outcome["recent_15m"]) == (1, 1)
        assert "heartbeat required" in outcome["last_detail"]

    @pytest.mark.parametrize(
        ("software_version", "protocol_version", "expected_detail"),
        [
            ("0.6.9", 4, "software '0.6.9' is below required 0.7.0"),
            ("0.7.0", 3, "protocol 3 is below required 4"),
        ],
    )
    async def test_requires_supported_validator_release(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
        software_version: str,
        protocol_version: int,
        expected_detail: str,
    ) -> None:
        await _seed_agent(session_maker, status=AgentStatus.EVALUATING)
        await _seed_validator_heartbeat(
            session_maker,
            software_version=software_version,
            protocol_version=protocol_version,
        )
        _install_db(app, session_maker)
        _install_chain(app)
        self._enable_compatibility_gate(app)

        response = await client.post(
            "/api/v1/validator/job", headers=_AUTH_HEADER, json=_job_payload()
        )

        assert response.status_code == 426
        assert expected_detail in response.json()["message"]
        assert "update ditto-subnet" in response.json()["message"]

    async def test_supported_validator_receives_work(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        agent_id = await _seed_agent(session_maker, status=AgentStatus.EVALUATING)
        # A bare heartbeat used to be enough to be handed work. The point here is
        # that a validator clearing the compatibility gate gets a job, so the
        # heartbeat has to clear the v7 capability bar too -- otherwise the 204
        # would come from capability, not from the gate under test.
        await _seed_capable_pool(session_maker, keypairs=(_KEYPAIR,))
        _install_db(app, session_maker)
        _install_chain(app)
        self._enable_compatibility_gate(app)
        refresh = AsyncMock(return_value=0)
        monkeypatch.setattr(
            "ditto.api_server.endpoints.validator.refresh_rolling_qualification",
            refresh,
        )

        response = await client.post(
            "/api/v1/validator/job",
            headers=_AUTH_HEADER,
            json=_job_payload(slot_id=_SLOT_ID),
        )

        assert response.status_code == 200, response.text
        assert response.json()["agent_id"] == str(agent_id)
        refresh.assert_not_awaited()

    async def test_v9_rollout_job_mints_grant_without_legacy_calibration(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The operator-ready route must also be usable by the ticket path.

        Rollout start stopped requiring the retired 60-sample provider
        calibration for v8/v9, but grant creation retained that old gate. The
        rollout therefore opened successfully while every slot received 503
        and its lease transaction rolled back. Exercise the production shape:
        an exact v9 aggregate route with operational discovery state and no
        calibration evidence must mint a real grant and return the job.
        """
        from ditto.api_server.inference_routing import (
            AGGREGATE_PROVIDER,
            aggregate_profile_revision,
            benchmark_model,
        )

        await _seed_activated_era(session_maker, version=8)
        agent_id = await _seed_agent(
            session_maker,
            status=AgentStatus.SCORED,
            dataset_version=9,
        )
        now = datetime.now(UTC)
        fresh_agent_id = await _seed_agent(
            session_maker,
            status=AgentStatus.EVALUATING,
            name="fresh-during-rollout",
            created_at=now + timedelta(seconds=1),
            miner_hotkey="5FreshDuringRollout",
            sha256="ef" * 32,
            dataset_version=9,
        )
        rollout_id = uuid4()
        profile = aggregate_profile_revision(benchmark_model(9), bench_version=9)
        async with session_maker() as session, session.begin():
            session.add(
                BenchmarkRollout(
                    rollout_id=rollout_id,
                    from_version=8,
                    desired_version=9,
                    status="collecting",
                    cohort_size=5,
                    rescore_cohort_target=5,
                    priority_cohort_target=5,
                    created_at=now,
                )
            )
            session.add(
                BenchmarkRolloutMember(
                    rollout_id=rollout_id,
                    agent_id=agent_id,
                    position=1,
                    frozen_miner_hotkey=_MINER_HOTKEY,
                    frozen_composite=0.9,
                )
            )
            session.add(
                InferenceProviderRoute(
                    model=benchmark_model(9),
                    provider=AGGREGATE_PROVIDER,
                    profile_revision=profile,
                    status="discovered",
                    calibration_status="shadow",
                    calibration_manifest_sha256=None,
                    calibration_tool_accuracy=None,
                    calibration_composite=None,
                    calibration_sample_count=0,
                    ewma_error_rate=0,
                    ewma_timeout_rate=0,
                    sample_count=0,
                    selected_ticket_count=0,
                    exploration_ticket_count=0,
                    discovered_at=now,
                    updated_at=now,
                )
            )

        capabilities = _scorer_capable_capabilities(now=now, versions=(9,))
        scorer = capabilities["scorer_benchmarks"]
        assert isinstance(scorer, dict)
        scorer.pop("v7_calibration")
        await _seed_validator_heartbeat(
            session_maker,
            protocol_version=18,
            capabilities=capabilities,
            stack=_V7_STACK,
            benchmark_capacity={
                "configured_slots": 2,
                "healthy_slots": ["slot-0", "slot-1"],
                "admission": "accepting",
                "active": [],
            },
        )
        _install_db(app, session_maker)
        _install_chain(app)
        activate_retest = AsyncMock(wraps=validator_endpoint.activate_next_score_retest)
        monkeypatch.setattr(
            "ditto.api_server.endpoints.validator.activate_next_score_retest",
            activate_retest,
        )
        app.state.config = replace(
            app.state.config,
            inference_proxy=replace(
                app.state.config.inference_proxy,
                enabled=True,
                openrouter_api_key="test-only",
                allowed_models=(benchmark_model(9),),
                routing_mode="aggregate_throughput",
            ),
        )

        response = await client.post(
            "/api/v1/validator/job",
            headers=_AUTH_HEADER,
            json=_job_payload(slot_id=_SLOT_ID),
        )

        assert response.status_code == 200, response.text
        assert response.json()["agent_id"] == str(agent_id)
        assert response.json()["agent_id"] != str(fresh_agent_id)
        assert response.json()["bench_version"] == 9
        assert response.json()["inference"]["profile_revision"] == profile
        activate_retest.assert_awaited_once()
        assert activate_retest.await_args is not None
        call_kwargs = activate_retest.await_args.kwargs
        assert call_kwargs["required_basis"] == "v9_contract_mismatch"
        assert call_kwargs["allow_parallel_ordinary"] is True
        assert call_kwargs["allow_parallel_contract_retests"] is True

        # This validator now already holds every frozen member it can advance.
        # A sibling slot must not park: it falls through to the ordinary v9
        # lane and keeps fleet capacity full.
        fallback = await client.post(
            "/api/v1/validator/job",
            headers=_AUTH_HEADER,
            json=_job_payload(slot_id="slot-1"),
        )
        assert fallback.status_code == 200, fallback.text
        assert fallback.json()["agent_id"] == str(fresh_agent_id)
        assert fallback.json()["bench_version"] == 9
        async with session_maker() as session:
            grant = await session.scalar(
                select(InferenceGrant).where(
                    InferenceGrant.agent_id == agent_id,
                    InferenceGrant.bench_version == 9,
                )
            )
            assert grant is not None
            assert grant.route_profile == profile
            assert (
                await session.scalar(
                    select(func.count())
                    .select_from(ValidatorTicket)
                    .where(ValidatorTicket.agent_id == fresh_agent_id)
                )
                == 1
            )

    # Parametrized over the RETIRED era, not the active one.
    #
    # It used to range over active_version [3, 4] to show the behaviour held
    # across post-legacy benchmarks. That axis no longer exists: shipped
    # contracts stop at v7 and the floor is 7, so exactly one era is both
    # leasable and writable. The narrowing is inherent to there being one live
    # era, not a weakening -- and moving the parameter to the retired side keeps
    # two cases exercising both halves of the boundary, which is what the test
    # was really about.
    @pytest.mark.parametrize(
        ("slot_reported_active", "expected_status"),
        [
            (False, TicketStatus.EXPIRED),
            (True, TicketStatus.ISSUED),
        ],
    )
    async def test_v7_screened_only_does_not_resume_source_only_live_ticket(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
        slot_reported_active: bool,
        expected_status: TicketStatus,
    ) -> None:
        """A screened-only validator releases an idle source-only lease.

        The claim is unchanged -- an idle slot gives the lease back, a working
        slot keeps it -- but at v7 the fixture can no longer say "idle" the way
        it used to, so the parameter had to move.

        This test used to parametrize the heartbeat's whole-validator ``state``,
        which is the only occupancy signal a pre-v10 reporter has. A validator
        cannot advertise v7 at all below protocol 12 (``protocol_serves_version``
        is an explicit ``version >= 7 and protocol_version < 12``), and at
        protocol >= 10 ``request_job`` stops reading ``state`` entirely: slot
        occupancy comes from the per-slot capacity blob, and ``lease_liveness``
        follows it there. So a protocol-7 heartbeat now fails the capability gate
        before ``issue_ticket`` -- and with it the release path -- is ever
        reached, and the lease would sit untouched in BOTH parameters: the
        ``running_benchmark`` case would still have passed, for entirely the
        wrong reason.

        Parametrizing ``capacity.active`` instead asks the same question of the
        signal that now answers it.
        """
        # Source-only is a property of the SUBMISSION: no verified screened
        # image, so a screened-only validator cannot serve it. ``_seed_agent``
        # provides one by default now, which would make this lease resumable and
        # invert the test.
        agent_id = await _seed_agent(
            session_maker, status=AgentStatus.EVALUATING, screened_image=False
        )
        now = datetime.now(UTC)
        # Scorer-capable AND screened-only. Both halves are load-bearing: the
        # release lives inside ``issue_ticket``, which a validator that cannot
        # serve the canonical era never reaches.
        capabilities = {
            **_scorer_capable_capabilities(now=now, versions=(_BENCH_VERSION,)),
            "require_screened_image": True,
            "source_build_fallback": False,
        }
        await _seed_validator_heartbeat(
            session_maker,
            protocol_version=13,
            capabilities=capabilities,
            stack=_V7_STACK,
            state=("running_benchmark" if slot_reported_active else "polling"),
            benchmark_capacity={
                **_ACCEPTING_CAPACITY,
                "active": (
                    [
                        {
                            "slot_id": _SLOT_ID,
                            "agent_id": str(agent_id),
                            "bench_version": _BENCH_VERSION,
                            "progress": None,
                        }
                    ]
                    if slot_reported_active
                    else []
                ),
            },
        )
        async with session_maker() as session, session.begin():
            session.add(
                ValidatorTicket(
                    agent_id=agent_id,
                    bench_version=_BENCH_VERSION,
                    validator_hotkey=_VALIDATOR_HOTKEY,
                    slot_id=_SLOT_ID,
                    status=TicketStatus.ISSUED,
                    # Reported once already, so a heartbeat now reporting no
                    # work is evidence of idleness rather than a run still
                    # starting up and not yet advertising its slot.
                    issued_at=now - timedelta(minutes=10),
                    deadline=now + timedelta(minutes=90),
                    attempt_count=1,
                    manual_retry_grants=0,
                    first_reported_at=now - timedelta(minutes=9),
                )
            )
        _install_db(app, session_maker)
        _install_chain(app)

        response = await client.post(
            "/api/v1/validator/job",
            headers=_AUTH_HEADER,
            json=_job_payload(slot_id=_SLOT_ID),
        )

        assert response.status_code == 204
        async with session_maker() as session:
            ticket = await session.get(
                ValidatorTicket, (agent_id, _BENCH_VERSION, _VALIDATOR_HOTKEY)
            )
            assert ticket is not None
            assert ticket.status == expected_status

    async def test_stale_heartbeat_cannot_claim_work(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        await _seed_agent(session_maker, status=AgentStatus.EVALUATING)
        await _seed_validator_heartbeat(
            session_maker, seen_at=datetime.now(UTC) - timedelta(minutes=6)
        )
        _install_db(app, session_maker)
        _install_chain(app)
        self._enable_compatibility_gate(app)

        response = await client.post(
            "/api/v1/validator/job", headers=_AUTH_HEADER, json=_job_payload()
        )

        assert response.status_code == 428
        assert "heartbeat is stale" in response.json()["message"]

    async def test_new_ticket_takes_the_operator_scoring_ttl_revision(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        """#1156: a Backroom revision, not a constant, sets the next lease."""
        agent_id = await _seed_agent(session_maker, status=AgentStatus.EVALUATING)
        await _seed_capable_pool(session_maker)
        await _write_scoring_ttl(app, session_maker, minutes=120)
        _install_db(app, session_maker)
        _install_chain(app)
        before = datetime.now(UTC)
        resp = await client.post(
            "/api/v1/validator/job",
            headers=_AUTH_HEADER,
            json=_job_payload(slot_id=_SLOT_ID),
        )
        after = datetime.now(UTC)
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["agent_id"] == str(agent_id)
        deadline = datetime.fromisoformat(body["deadline"].replace("Z", "+00:00"))
        assert before + timedelta(minutes=120) <= deadline
        assert deadline <= after + timedelta(minutes=120)

    async def test_no_work_returns_204(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        _install_db(app, session_maker)
        _install_chain(app)
        resp = await client.post(
            "/api/v1/validator/job", headers=_AUTH_HEADER, json=_job_payload()
        )
        assert resp.status_code == 204

    async def test_unpermitted_validator_returns_401(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        await _seed_agent(session_maker, status=AgentStatus.EVALUATING)
        _install_db(app, session_maker)
        _install_chain(app, permitted=False)
        resp = await client.post(
            "/api/v1/validator/job", headers=_AUTH_HEADER, json=_job_payload()
        )
        assert resp.status_code == 401

    async def test_cannot_claim_by_naming_another_permitted_hotkey(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        await _seed_agent(session_maker, status=AgentStatus.EVALUATING)
        _install_db(app, session_maker)
        _install_chain(app)
        forged = _job_payload(_KEYPAIRS[1])
        forged["validator_hotkey"] = _VALIDATOR_HOTKEY
        resp = await client.post(
            "/api/v1/validator/job", headers=_AUTH_HEADER, json=forged
        )
        assert resp.status_code == 401

    async def test_replayed_job_claim_is_rejected(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        await _seed_agent(session_maker, status=AgentStatus.EVALUATING)
        # The first claim has to genuinely succeed for the second to be a REPLAY
        # rather than a second miss, so the pool is seeded v7-capable.
        await _seed_capable_pool(session_maker, keypairs=(_KEYPAIR,))
        _install_db(app, session_maker)
        _install_chain(app)
        claim = _job_payload(slot_id=_SLOT_ID)
        first = await client.post(
            "/api/v1/validator/job", headers=_AUTH_HEADER, json=claim
        )
        replay = await client.post(
            "/api/v1/validator/job", headers=_AUTH_HEADER, json=claim
        )
        assert first.status_code == 200, first.text
        assert replay.status_code == 409

    async def test_stale_job_claim_is_rejected(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        await _seed_agent(session_maker, status=AgentStatus.EVALUATING)
        _install_db(app, session_maker)
        _install_chain(app)
        stale = _job_payload(requested_at=datetime.now(UTC) - timedelta(minutes=3))
        resp = await client.post(
            "/api/v1/validator/job", headers=_AUTH_HEADER, json=stale
        )
        assert resp.status_code == 409


class TestFailJob:
    @pytest.fixture(autouse=True)
    async def _current_era(
        self, app: FastAPI, session_maker: async_sessionmaker[AsyncSession]
    ) -> None:
        """Put the fleet on the era these tests lease work in.

        Two things that used to come for free at v2 have to be stated now.
        ``active_bench_version`` answers ``DEFAULT_BENCH_VERSION`` (2) when no
        rollout row exists, and 2 is beneath the ticket floor, so the allocator
        cuts a lease the database refuses -- a 500 with nothing in it about
        benchmarks. And every v7 lease must carry an inference grant, so the
        routing policy has to exist before a job can be issued at all.

        The third precondition -- a heartbeat the fleet counts as v7-capable --
        is deliberately NOT seeded here: several tests in these classes are
        about the absence or the wrong shape of that heartbeat. Tests that want
        a job issued call ``_seed_capable_pool``.
        """
        await _seed_activated_era(session_maker)
        await _install_ticket_inference(app, session_maker)

    async def test_scoring_error_exhausts_same_validator_without_a_grant(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        # A deterministic scoring_error fails the lease and spends this
        # validator's one-attempt base budget. Reissuing it automatically would
        # pay for the same broken run twice.
        agent_id = await _seed_agent(session_maker, status=AgentStatus.EVALUATING)
        await _seed_ticket(session_maker, agent_id)
        # Exercise the real allocator path with a validator eligible for v7.
        await _seed_capable_pool(session_maker, keypairs=(_KEYPAIR,))
        _install_db(app, session_maker)
        _install_chain(app)

        failed = await client.post(
            "/api/v1/validator/job/fail",
            headers=_AUTH_HEADER,
            json=_job_fail_payload(agent_id, reason="scoring_error"),
        )
        assert failed.status_code == 200, failed.text

        reissued = await client.post(
            "/api/v1/validator/job",
            headers=_AUTH_HEADER,
            json=_job_payload(slot_id=_SLOT_ID),
        )
        assert reissued.status_code == 204, reissued.text

    async def test_continual_retest_scoring_error_cools_the_validator_pair(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        agent_id = await _seed_agent(session_maker, status=AgentStatus.SCORED)
        await _seed_ticket(
            session_maker,
            agent_id,
            purpose=TicketPurpose.CONTINUAL_RETEST,
            seed=12345,
            dataset_sha256="cd" * 32,
        )
        _install_db(app, session_maker)
        _install_chain(app)

        failed = await client.post(
            "/api/v1/validator/job/fail",
            headers=_AUTH_HEADER,
            json=_job_fail_payload(agent_id, reason="scoring_error"),
        )
        assert failed.status_code == 200, failed.text

        async with session_maker() as s:
            ticket = await s.get(
                ValidatorTicket, (agent_id, _BENCH_VERSION, _VALIDATOR_HOTKEY)
            )
            assert ticket is not None
            assert ticket.failure_reason == "scoring_error"
            assert ticket.retry_after is not None
            retry_after = ticket.retry_after
            if retry_after.tzinfo is None:
                retry_after = retry_after.replace(tzinfo=UTC)
            assert retry_after - datetime.now(UTC) > timedelta(hours=5)

        # The continual allocator honors the same ticket cooldown. This exact
        # validator/agent pair cannot spin, while another validator can still
        # contribute the shared confirmation seed.
        async with session_maker() as s, s.begin():
            ticket = await issue_confirmation_ticket(
                s,
                agent_id=agent_id,
                validator_hotkey=_VALIDATOR_HOTKEY,
                now=datetime.now(UTC),
                ttl=timedelta(minutes=90),
                bench_version=_BENCH_VERSION,
                seed=12345,
                dataset_sha256="cd" * 32,
            )
            assert ticket is None
            peer_ticket = await issue_confirmation_ticket(
                s,
                agent_id=agent_id,
                validator_hotkey=_KEYPAIRS[1].ss58_address,
                now=datetime.now(UTC),
                ttl=timedelta(minutes=90),
                bench_version=_BENCH_VERSION,
                seed=12345,
                dataset_sha256="cd" * 32,
            )
            assert peer_ticket is not None

    async def test_failed_run_records_its_harness_memory_with_the_stored_reason(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        """SN-500: a failed hand-back's memory is kept with the stored verdict."""
        agent_id = await _seed_agent(session_maker, status=AgentStatus.EVALUATING)
        await _seed_ticket(session_maker, agent_id)
        _install_db(app, session_maker)
        _install_chain(app)
        payload = _job_fail_payload(
            agent_id, reason="infrastructure", failure_detail="host_memory_pressure"
        )
        payload["harness_memory"] = _HARNESS_MEMORY

        failed = await client.post(
            "/api/v1/validator/job/fail", headers=_AUTH_HEADER, json=payload
        )
        assert failed.status_code == 200, failed.text

        async with session_maker() as s:
            rows = (await s.scalars(select(HarnessMemoryObservation))).all()
            assert len(rows) == 1
            row = rows[0]
            assert row.agent_id == agent_id
            assert row.outcome == "failed"
            assert row.failure_reason == "infrastructure"
            assert row.failure_detail == "host_memory_pressure"
            assert (row.peak_bytes, row.p50_bytes, row.p95_bytes) == (
                1900 << 20,
                600 << 20,
                1700 << 20,
            )
            assert row.limit_bytes == 2048 << 20

    async def test_scored_run_records_its_harness_memory_for_the_pipeline_only(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        agent_id = await _seed_agent(session_maker, status=AgentStatus.EVALUATING)
        await _seed_ticket(session_maker, agent_id)
        _install_db(app, session_maker)
        _install_chain(app)
        body = _score_payload(agent_id)
        # Unsigned telemetry beside the signed report.
        body["harness_memory"] = _HARNESS_MEMORY

        scored = await client.post(
            f"/api/v1/validator/agent/{agent_id}/score", json=body
        )
        assert scored.status_code == 200, scored.text

        async with session_maker() as s:
            row = (await s.scalars(select(HarnessMemoryObservation))).one()
            assert row.outcome == "scored"
            assert row.failure_reason is None
            assert row.p95_bytes == 1700 << 20
        # SN-500: the agent's own pipeline publishes it (decision 1); the
        # scores read, which carries only the signed score, does not.
        pipeline = await client.get(f"/api/v1/public/agent/{agent_id}/pipeline")
        memory = pipeline.json()["harness_memory"]
        assert memory["p95_bytes_max"] == 1700 << 20
        assert memory["recent_runs"][0]["outcome"] == "scored"
        scores = await client.get(f"/api/v1/public/agent/{agent_id}/scores")
        assert "harness_memory" not in scores.text
        assert "p95_bytes" not in scores.text

    async def test_a_report_without_harness_memory_records_nothing(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        agent_id = await _seed_agent(session_maker, status=AgentStatus.EVALUATING)
        await _seed_ticket(session_maker, agent_id)
        _install_db(app, session_maker)
        _install_chain(app)
        failed = await client.post(
            "/api/v1/validator/job/fail",
            headers=_AUTH_HEADER,
            json=_job_fail_payload(agent_id, reason="scoring_error"),
        )
        assert failed.status_code == 200, failed.text
        async with session_maker() as s:
            assert (await s.scalars(select(HarnessMemoryObservation))).all() == []

    async def test_header_mismatch_is_rejected(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        agent_id = await _seed_agent(session_maker, status=AgentStatus.EVALUATING)
        await _seed_ticket(session_maker, agent_id)
        _install_db(app, session_maker)
        _install_chain(app)

        resp = await client.post(
            "/api/v1/validator/job/fail",
            headers={"X-Validator-Hotkey": _DAVE.ss58_address},
            json=_job_fail_payload(agent_id),
        )
        assert resp.status_code == 401
        assert resp.json()["error_code"] == ERROR_CODE_VALIDATOR_AUTH

    async def test_tampered_signature_is_rejected(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        agent_id = await _seed_agent(session_maker, status=AgentStatus.EVALUATING)
        await _seed_ticket(session_maker, agent_id)
        _install_db(app, session_maker)
        _install_chain(app)

        forged = _job_fail_payload(agent_id)
        # Move the signed lease deadline without re-signing: the signature binds
        # (agent_id, ticket_deadline, nonce, requested_at), so it must not verify.
        forged["ticket_deadline"] = (_TICKET_DEADLINE + timedelta(hours=1)).isoformat()
        resp = await client.post(
            "/api/v1/validator/job/fail", headers=_AUTH_HEADER, json=forged
        )
        assert resp.status_code == 401

    async def test_replayed_nonce_is_rejected(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        agent_id = await _seed_agent(session_maker, status=AgentStatus.EVALUATING)
        await _seed_ticket(session_maker, agent_id)
        _install_db(app, session_maker)
        _install_chain(app)

        claim = _job_fail_payload(agent_id)
        first = await client.post(
            "/api/v1/validator/job/fail", headers=_AUTH_HEADER, json=claim
        )
        replay = await client.post(
            "/api/v1/validator/job/fail", headers=_AUTH_HEADER, json=claim
        )
        assert first.status_code == 200, first.text
        assert replay.status_code == 409

    async def test_stale_request_is_rejected(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        agent_id = await _seed_agent(session_maker, status=AgentStatus.EVALUATING)
        await _seed_ticket(session_maker, agent_id)
        _install_db(app, session_maker)
        _install_chain(app)

        stale = _job_fail_payload(
            agent_id, requested_at=datetime.now(UTC) - timedelta(minutes=3)
        )
        resp = await client.post(
            "/api/v1/validator/job/fail", headers=_AUTH_HEADER, json=stale
        )
        assert resp.status_code == 409

    async def _seed_failed_sibling_tickets(
        self,
        maker: async_sessionmaker[AsyncSession],
        agent_id: UUID,
        details: list[str],
    ) -> None:
        """Expired, budget-spent canonical tickets on other validators."""
        now = datetime.now(UTC)
        async with maker() as s, s.begin():
            for index, detail in enumerate(details):
                s.add(
                    ValidatorTicket(
                        agent_id=agent_id,
                        validator_hotkey=f"5Sibling{index:040d}",
                        status=TicketStatus.EXPIRED,
                        issued_at=now - timedelta(hours=2, minutes=index),
                        deadline=now - timedelta(hours=1, minutes=index),
                        bench_version=_BENCH_VERSION,
                        attempt_count=1,
                        manual_retry_grants=0,
                        infra_retry_grants=0,
                        failure_reason="scoring_error",
                        failure_detail=detail,
                        failed_at=now - timedelta(hours=1, minutes=index),
                        retry_after=now - timedelta(hours=1, minutes=index),
                    )
                )

    async def _withdrawals(
        self, maker: async_sessionmaker[AsyncSession], agent_id: UUID
    ) -> list[ValidatorQueueWithdrawal]:
        async with maker() as s:
            return list(
                (
                    await s.scalars(
                        select(ValidatorQueueWithdrawal).where(
                            ValidatorQueueWithdrawal.agent_id == agent_id
                        )
                    )
                ).all()
            )

    async def test_sweep_recovers_after_close_out_hook_fails(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from ditto.api_server.terminal_failure_sweep import TerminalFailureSweeper

        agent_id = await _seed_agent(session_maker, status=AgentStatus.EVALUATING)
        await self._seed_failed_sibling_tickets(
            session_maker, agent_id, ["inference_allowance_exhausted"] * 2
        )
        await _seed_ticket(session_maker, agent_id)
        _install_db(app, session_maker)
        _install_chain(app)
        broken_hook = AsyncMock(side_effect=RuntimeError("transient close-out failure"))
        monkeypatch.setattr(
            "ditto.api_server.endpoints.validator.withdraw_terminal_artifact_failure",
            broken_hook,
        )
        response = await client.post(
            "/api/v1/validator/job/fail",
            headers=_AUTH_HEADER,
            json=_job_fail_payload(
                agent_id,
                reason="scoring_error",
                failure_detail="inference_allowance_exhausted",
            ),
        )
        assert response.status_code == 200, response.text
        broken_hook.assert_awaited_once()
        assert await self._withdrawals(session_maker, agent_id) == []
        async with session_maker() as session:
            tickets = list(
                (
                    await session.scalars(
                        select(ValidatorTicket).where(
                            ValidatorTicket.agent_id == agent_id
                        )
                    )
                ).all()
            )
            assert len(tickets) == 3
            assert all(ticket.status == TicketStatus.EXPIRED for ticket in tickets)
            assert all(
                ticket.failure_detail == "inference_allowance_exhausted"
                for ticket in tickets
            )
        sweeper = TerminalFailureSweeper(session_maker=session_maker)
        assert await sweeper.sweep() == 1
        [withdrawal] = await self._withdrawals(session_maker, agent_id)
        assert withdrawal.terminal_failure_code == "inference_allowance_exhausted"
        assert await sweeper.sweep() == 0


class TestSubmitScore:
    @staticmethod
    async def _activate_confirmation_epoch(
        session_maker: async_sessionmaker[AsyncSession], *, bench_version: int
    ) -> None:
        """Make ``bench_version`` live.

        Confirmation reconciliation converges the LIVE benchmark's cohort, so a
        score for a superseded epoch deliberately creates no work. These
        fixtures score at v9, so v9 has to be the activated benchmark.
        """
        async with session_maker() as session, session.begin():
            session.add(
                BenchmarkRollout(
                    rollout_id=uuid4(),
                    from_version=bench_version - 1,
                    desired_version=bench_version,
                    status="activated",
                    cohort_size=5,
                    activated_at=datetime.now(UTC) - timedelta(days=2),
                )
            )

    async def test_v9_reconciliation_failure_cannot_roll_back_canonical_quorum(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        overrides = _v9_score_overrides()
        agent_id = await _seed_agent(
            session_maker,
            status=AgentStatus.EVALUATING,
            sha256="a" * 64,
            dataset_version=9,
        )
        await self._activate_confirmation_epoch(session_maker, bench_version=9)
        _install_db(app, session_maker)
        _install_chain(app)
        reconcile = AsyncMock(side_effect=RuntimeError("auxiliary projection failed"))
        monkeypatch.setattr(
            validator_endpoint,
            "reconcile_confirmation_candidates",
            reconcile,
        )

        response: httpx.Response | None = None
        for keypair in _KEYPAIRS:
            await _seed_ticket(
                session_maker, agent_id, keypair=keypair, bench_version=9
            )
            response = await client.post(
                f"/api/v1/validator/agent/{agent_id}/score",
                json=_score_payload(
                    agent_id,
                    run_id="run-v9-vector",
                    keypair=keypair,
                    **overrides,
                ),
            )
        assert response is not None
        assert response.status_code == 200, response.text
        reconcile.assert_awaited_once()

        async with session_maker() as session:
            agent = await session.get(Agent, agent_id)
            score_count = await session.scalar(
                select(func.count())
                .select_from(Score)
                .where(Score.agent_id == agent_id)
            )
            scored_ticket_count = await session.scalar(
                select(func.count())
                .select_from(ValidatorTicket)
                .where(
                    ValidatorTicket.agent_id == agent_id,
                    ValidatorTicket.status == TicketStatus.SCORED,
                )
            )
        assert agent is not None and agent.status == AgentStatus.SCORED
        assert score_count == 3
        assert scored_ticket_count == 3

    async def test_v14_go_packet_round_trips_through_signed_score_ingestion(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        vector_path = (
            Path(__file__).resolve().parents[6]
            / "services/dittobench-api/testdata/v14_base_contract_vector.json"
        )
        vector = json.loads(vector_path.read_text())
        evidence = vector["details"]
        overrides = {
            "bench_version": 14,
            "base_evidence_sha256": vector["base_evidence_sha256"],
            "composite": evidence["effective_composite_micros"] / 1_000_000,
            "composite_stderr": evidence["effective_stderr_micros"] / 1_000_000,
            "n": evidence["score_gates"]["model_use"]["administered_cases"],
            "details": {
                "dataset_sha256": evidence["dataset_sha256"],
                "transcript_sha256": evidence["transcript_sha256"],
                "v9_base": evidence,
            },
        }
        assert overrides["composite"] == 0.875
        agent_id = await _seed_agent(
            session_maker,
            status=AgentStatus.EVALUATING,
            sha256="a" * 64,
            dataset_version=14,
        )
        await _seed_ticket(session_maker, agent_id, bench_version=14)
        _install_db(app, session_maker)
        _install_chain(app)
        payload = _score_payload(agent_id, run_id="run-v14-vector", **overrides)
        response = await client.post(
            f"/api/v1/validator/agent/{agent_id}/score", json=payload
        )
        assert response.status_code == 200, response.text
        async with session_maker() as session:
            score = await session.get(Score, (agent_id, 14, _VALIDATOR_HOTKEY))
            assert score is not None and score.details is not None
            assert (
                score.details["base_evidence_sha256"] == vector["base_evidence_sha256"]
            )
        # The exact packet and ticket version are signature-bound.
        payload["report"]["bench_version"] = 13
        response = await client.post(
            f"/api/v1/validator/agent/{agent_id}/score", json=payload
        )
        assert response.status_code in (401, 409, 422), response.text

    @pytest.mark.parametrize(
        ("path", "value"),
        [
            (("run_id",), "different-run"),
            (("details", "dataset_sha256"), "0" * 64),
            (("details", "transcript_sha256"), "1" * 64),
            (("composite",), 0.7),
        ],
    )
    async def test_authoritative_v9_submit_rejects_root_identity_tampering(
        self,
        path: tuple[str, ...],
        value: object,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        agent_id = await _seed_agent(
            session_maker,
            status=AgentStatus.EVALUATING,
            sha256="a" * 64,
            dataset_version=9,
        )
        await _seed_ticket(session_maker, agent_id, bench_version=9)
        _install_db(app, session_maker)
        _install_chain(app)
        payload = _score_payload(
            agent_id, run_id="run-v9-vector", **_v9_score_overrides()
        )
        target = payload["report"]
        for key in path[:-1]:
            target = target[key]
        target[path[-1]] = value

        response = await client.post(
            f"/api/v1/validator/agent/{agent_id}/score", json=payload
        )
        assert response.status_code == 422

    async def test_validator_ticket_binds_seed_and_dataset_digest(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        agent_id = await _seed_agent(session_maker, status=AgentStatus.EVALUATING)
        _install_db(app, session_maker)
        _install_chain(app)
        pinned_seed = 8675309
        pinned_digest = "ab" * 32
        await _seed_ticket(
            session_maker,
            agent_id,
            seed=pinned_seed,
            dataset_sha256=pinned_digest,
        )

        missing_digest = await client.post(
            f"/api/v1/validator/agent/{agent_id}/score",
            json=_score_payload(agent_id, seed=pinned_seed),
        )
        assert missing_digest.status_code == 409
        assert "dataset digest" in missing_digest.text

        wrong_digest = await client.post(
            f"/api/v1/validator/agent/{agent_id}/score",
            json=_score_payload(
                agent_id,
                seed=pinned_seed,
                details={"dataset_sha256": "cd" * 32},
            ),
        )
        assert wrong_digest.status_code == 409
        assert "dataset digest" in wrong_digest.text

        wrong_seed = await client.post(
            f"/api/v1/validator/agent/{agent_id}/score",
            json=_score_payload(
                agent_id,
                seed=pinned_seed + 1,
                details={"dataset_sha256": pinned_digest},
            ),
        )
        assert wrong_seed.status_code == 409
        assert "score seed" in wrong_seed.text

        accepted = await client.post(
            f"/api/v1/validator/agent/{agent_id}/score",
            json=_score_payload(
                agent_id,
                seed=pinned_seed,
                details={"dataset_sha256": pinned_digest},
            ),
        )
        assert accepted.status_code == 200, accepted.text

    async def test_post_legacy_ticket_requires_explicit_bench_version_binding(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        """A post-v2 lease is only satisfiable by a report that binds it.

        The binding is enforced twice: the ticket lookup pins a version-less
        report to LEGACY_BENCH_VERSION (so it can never find a post-v2 lease),
        and the endpoint re-checks the bound version against the lease it found.

        This used to range over ticket_version [3, 4] to show the rule was not
        keyed to whichever version happened to be the canary. That axis is gone,
        and unlike the retired-ticket test next door it cannot simply move to
        the retired side: the accepting case has to WRITE a score, and only v7
        is writable. One era is all there is, which is the same inherent
        narrowing, not a weaker test.

        The version-less case also changed answer. It used to 409 ("no open
        scoring ticket") because it looked for a v2 lease and found none. It now
        410s before the lookup happens: pinning to LEGACY_BENCH_VERSION means
        pinning to a RETIRED era, and that is terminal rather than a conflict.
        Asserting the new code here is what stops a future reader reading the
        410 as a regression.
        """
        ticket_version = _BENCH_VERSION
        agent_id = await _seed_agent(session_maker, status=AgentStatus.EVALUATING)
        _install_db(app, session_maker)
        _install_chain(app)
        await _seed_ticket(session_maker, agent_id, bench_version=ticket_version)

        # A version-less (legacy-shaped) report still cannot consume a post-v2
        # lease. It is pinned to LEGACY_BENCH_VERSION, and that era is retired,
        # so the refusal is now terminal (410) rather than a conflict (409).
        unbound = await client.post(
            f"/api/v1/validator/agent/{agent_id}/score",
            json=_score_payload(agent_id, bench_version=None),
        )
        assert unbound.status_code == 410
        assert unbound.json()["error_code"] == ERROR_CODE_BENCH_VERSION_RETIRED

        # Binding the WRONG post-v2 version is refused too.
        mismatched = await client.post(
            f"/api/v1/validator/agent/{agent_id}/score",
            json=_score_payload(agent_id, bench_version=ticket_version + 1),
        )
        assert mismatched.status_code == 409

        # Binding the lease's own version is accepted.
        bound = await client.post(
            f"/api/v1/validator/agent/{agent_id}/score",
            json=_score_payload(agent_id, bench_version=ticket_version),
        )
        assert bound.status_code == 200, bound.text
        async with session_maker() as session:
            stored = await session.get(
                Score, (agent_id, ticket_version, _VALIDATOR_HOTKEY)
            )
            assert stored is not None

    async def test_finalized_score_retest_hot_swaps_without_leaving_finalized_state(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        from ditto.db.queries.audit import (
            EVENT_FINALIZED,
            EVENT_SCORE,
            EVENT_SCORE_INVALIDATED,
            EVENT_SCORE_RETEST_REQUESTED,
            list_audit_entries,
        )

        agent_id = await _seed_agent(session_maker, status=AgentStatus.EVALUATING)
        _install_db(app, session_maker)
        _install_chain(app)
        await _score_to_quorum(
            client, agent_id, maker=session_maker, run_id="original", composite=0.82
        )
        token = "test-admin-token-at-least-32-characters"
        app.state.config = replace(app.state.config, admin_api_token=token)
        headers = {
            "Authorization": f"Bearer {token}",
            "X-Admin-Actor": "operator",
        }
        inspect = await client.get(
            f"/api/v1/admin/validation-retries/{agent_id}/validators/{_VALIDATOR_HOTKEY}",
            headers=headers,
        )
        assert inspect.status_code == 200, inspect.text
        request_id = uuid4()
        requested = await client.post(
            f"/api/v1/admin/validation-retries/{agent_id}/validators/{_VALIDATOR_HOTKEY}/replace-score",
            headers=headers,
            json={
                "request_id": str(request_id),
                "expected_snapshot": inspect.json()["snapshot"],
                "expected_run_id": "original_0",
                "reason": (
                    "Outlying validator result requires an exact same-validator re-test"
                ),
            },
        )
        assert requested.status_code == 200, requested.text
        async with session_maker() as session:
            preserved = await session.get(
                Score, (agent_id, _BENCH_VERSION, _VALIDATOR_HOTKEY)
            )
            agent = await session.get(Agent, agent_id)
        assert preserved is not None and preserved.run_id == "original_0"
        assert agent is not None and agent.status == AgentStatus.SCORED

        deadline = datetime.fromisoformat(
            requested.json()["replacement_deadline"].replace("Z", "+00:00")
        )
        replacement = await client.post(
            f"/api/v1/validator/agent/{agent_id}/score",
            json=_score_payload(
                agent_id,
                keypair=_KEYPAIRS[0],
                run_id="replacement_0",
                composite=0.91,
                ticket_deadline=deadline,
            ),
        )
        assert replacement.status_code == 200, replacement.text
        assert replacement.json()["status"] == AgentStatus.SCORED
        async with session_maker() as session:
            swapped = await session.get(
                Score, (agent_id, _BENCH_VERSION, _VALIDATOR_HOTKEY)
            )
            scores = list(
                (
                    await session.scalars(
                        select(Score).where(Score.agent_id == agent_id)
                    )
                ).all()
            )
            entries = await list_audit_entries(session, limit=1000)
        assert swapped is not None and swapped.run_id == "replacement_0"
        assert swapped.composite == pytest.approx(0.91)
        assert len(scores) == 3
        lifecycle = [
            entry.event
            for entry in entries
            if entry.agent_id == agent_id
            and entry.event
            in {
                EVENT_SCORE_RETEST_REQUESTED,
                EVENT_SCORE_INVALIDATED,
                EVENT_SCORE,
                EVENT_FINALIZED,
            }
        ]
        assert lifecycle[-4:] == [
            EVENT_SCORE_RETEST_REQUESTED,
            EVENT_SCORE_INVALIDATED,
            EVENT_SCORE,
            EVENT_FINALIZED,
        ]

    async def test_one_ticket_one_score_no_rescore(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        # One ticket, one score: a validator's first score is accepted and
        # consumes its ticket; a second score without a fresh ticket is rejected
        # (409), so a validator cannot re-roll for a better number.
        agent_id = await _seed_agent(session_maker, status=AgentStatus.EVALUATING)
        _install_db(app, session_maker)
        _install_chain(app)

        await _seed_ticket(session_maker, agent_id)
        r1 = await client.post(
            f"/api/v1/validator/agent/{agent_id}/score",
            json=_score_payload(agent_id, run_id="run_a", composite=0.5),
        )
        assert r1.status_code == 200
        # Transport retries of the exact signed request return the original
        # acceptance instead of turning a committed score into a false failure.
        exact_retry = await client.post(
            f"/api/v1/validator/agent/{agent_id}/score",
            json=_score_payload(agent_id, run_id="run_a", composite=0.5),
        )
        assert exact_retry.status_code == 200
        assert exact_retry.json()["accepted"] is True
        # Ticket spent: the re-score has no open ticket.
        r2 = await client.post(
            f"/api/v1/validator/agent/{agent_id}/score",
            json=_score_payload(agent_id, run_id="run_b", composite=0.9),
        )
        assert r2.status_code == 409

        async with session_maker() as s:
            from ditto.db.queries.scores import list_scores_for_agent

            scores = await list_scores_for_agent(s, agent_id=agent_id)
            assert len(scores) == 1
            assert scores[0].run_id == "run_a"  # the first (only) score stands
            assert scores[0].composite == pytest.approx(0.5)

    async def test_bad_signature_returns_401(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        agent_id = await _seed_agent(session_maker, status=AgentStatus.EVALUATING)
        _install_db(app, session_maker)
        _install_chain(app)

        payload = _score_payload(agent_id)
        payload["signature"] = "ab" * 64  # well-formed but wrong
        response = await client.post(
            f"/api/v1/validator/agent/{agent_id}/score", json=payload
        )
        assert response.status_code == 401
        assert response.json()["error_code"] == ERROR_CODE_VALIDATOR_AUTH

    async def test_unpermitted_validator_returns_401(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        agent_id = await _seed_agent(session_maker, status=AgentStatus.EVALUATING)
        _install_db(app, session_maker)
        _install_chain(app, permitted=False)
        response = await client.post(
            f"/api/v1/validator/agent/{agent_id}/score",
            json=_score_payload(agent_id),
        )
        assert response.status_code == 401
        assert response.json()["error_code"] == ERROR_CODE_VALIDATOR_AUTH

    async def test_non_scoreable_status_returns_409(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        agent_id = await _seed_agent(session_maker, status=AgentStatus.UPLOADED)
        _install_db(app, session_maker)
        _install_chain(app)
        response = await client.post(
            f"/api/v1/validator/agent/{agent_id}/score",
            json=_score_payload(agent_id),
        )
        assert response.status_code == 409
        assert response.json()["error_code"] == ERROR_CODE_AGENT_NOT_EVALUATABLE

    async def test_payout_receipt_is_verified_and_stored(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        """#2661: a receipt binding this agent's miner, n and netuid is stored."""
        agent_id = await _seed_agent(session_maker, status=AgentStatus.EVALUATING)
        _install_db(app, session_maker)
        _install_chain(app)
        await _seed_ticket(session_maker, agent_id)
        receipt = _payout_signature(agent_id, netuid=app.state.config.chain.netuid)

        response = await client.post(
            f"/api/v1/validator/agent/{agent_id}/score",
            json={**_score_payload(agent_id), "payout_signature": receipt},
        )

        assert response.status_code == 200, response.text
        async with session_maker() as s:
            score = await s.get(Score, (agent_id, _BENCH_VERSION, _VALIDATOR_HOTKEY))
            assert score is not None
            assert score.payout_signature == receipt

    async def test_score_without_payout_receipt_is_still_accepted(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        """A validator before protocol 37 sends no receipt and is not refused."""
        agent_id = await _seed_agent(session_maker, status=AgentStatus.EVALUATING)
        _install_db(app, session_maker)
        _install_chain(app)
        await _seed_ticket(session_maker, agent_id)

        response = await client.post(
            f"/api/v1/validator/agent/{agent_id}/score",
            json=_score_payload(agent_id),
        )

        assert response.status_code == 200, response.text
        async with session_maker() as s:
            score = await s.get(Score, (agent_id, _BENCH_VERSION, _VALIDATOR_HOTKEY))
            assert score is not None
            assert score.payout_signature is None

    @pytest.mark.parametrize(
        "mismatch",
        [
            {"miner_hotkey": "5FHneW46xGXgs5mUiveU4sbTyGBzmstUspZC92UhjJM694ty"},
            {"n": 29},
            {"netuid": 1},
            {"run_id": "run_other"},
            {"ticket_deadline": _TICKET_DEADLINE + timedelta(seconds=1)},
            {"keypair": _KEYPAIRS[1]},
        ],
        ids=["miner_hotkey", "n", "netuid", "run_id", "lease", "signer"],
    )
    async def test_payout_receipt_mismatch_is_refused_without_a_write(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
        mismatch: dict[str, Any],
    ) -> None:
        """A receipt that binds another miner, n, subnet, run, lease or signer
        is a 401, like a bad score signature, and leaves the ticket open."""
        agent_id = await _seed_agent(session_maker, status=AgentStatus.EVALUATING)
        _install_db(app, session_maker)
        _install_chain(app)
        await _seed_ticket(session_maker, agent_id)
        fields: dict[str, Any] = {"netuid": app.state.config.chain.netuid}
        fields |= mismatch
        run_id = fields.pop("run_id", "run_test_1")
        receipt = _payout_signature(agent_id, run_id, **fields)

        response = await client.post(
            f"/api/v1/validator/agent/{agent_id}/score",
            json={**_score_payload(agent_id), "payout_signature": receipt},
        )

        assert response.status_code == 401, response.text
        assert "payout receipt did not verify" in response.json()["message"]
        async with session_maker() as s:
            assert (
                await s.get(Score, (agent_id, _BENCH_VERSION, _VALIDATOR_HOTKEY))
                is None
            )
            ticket = await s.get(
                ValidatorTicket, (agent_id, _BENCH_VERSION, _VALIDATOR_HOTKEY)
            )
            assert ticket is not None
            assert ticket.status != TicketStatus.SCORED

    async def test_exact_retry_fills_a_missing_payout_receipt(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        """The exact-retry guard compares the result, not the receipt bytes.

        A valid receipt attests only fields the retry comparison already pins,
        so a retry that adds one is the same result. A row first stored without
        a receipt (a pre-protocol-37 submit retried after the upgrade) takes
        it, so the payout floor will not later refuse an attested score. A
        later retry without one leaves it, and a receipt that does not verify
        is still refused on a retry, writing nothing.
        """
        agent_id = await _seed_agent(session_maker, status=AgentStatus.EVALUATING)
        _install_db(app, session_maker)
        _install_chain(app)
        await _seed_ticket(session_maker, agent_id)
        netuid = app.state.config.chain.netuid
        url = f"/api/v1/validator/agent/{agent_id}/score"
        payload = _score_payload(agent_id)
        receipt = _payout_signature(agent_id, netuid=netuid)

        first = await client.post(url, json=payload)
        assert first.status_code == 200, first.text

        added = await client.post(url, json={**payload, "payout_signature": receipt})
        assert added.status_code == 200, added.text
        bare = await client.post(url, json=payload)
        assert bare.status_code == 200, bare.text
        forged = await client.post(
            url,
            json={
                **payload,
                "payout_signature": _payout_signature(agent_id, netuid=netuid, n=31),
            },
        )
        assert forged.status_code == 401, forged.text
        async with session_maker() as s:
            score = await s.get(Score, (agent_id, _BENCH_VERSION, _VALIDATOR_HOTKEY))
            assert score is not None
            assert score.payout_signature == receipt

    async def test_exact_retry_keeps_the_first_stored_payout_receipt(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        agent_id = await _seed_agent(session_maker, status=AgentStatus.EVALUATING)
        _install_db(app, session_maker)
        _install_chain(app)
        await _seed_ticket(session_maker, agent_id)
        netuid = app.state.config.chain.netuid
        url = f"/api/v1/validator/agent/{agent_id}/score"
        payload = _score_payload(agent_id)
        stored = _payout_signature(agent_id, netuid=netuid)
        resigned = _payout_signature(agent_id, netuid=netuid)
        assert resigned != stored

        first = await client.post(url, json={**payload, "payout_signature": stored})
        assert first.status_code == 200, first.text
        for retry_body in (payload, {**payload, "payout_signature": resigned}):
            retry = await client.post(url, json=retry_body)
            assert retry.status_code == 200, retry.text
        async with session_maker() as s:
            score = await s.get(Score, (agent_id, _BENCH_VERSION, _VALIDATOR_HOTKEY))
            assert score is not None
            assert score.payout_signature == stored


_MINER_B = "5FHneW46xGXgs5mUiveU4sbTyGBzmstUspZC92UhjJM694ty"


class TestAntiCopyGate:
    """The score-write path holds a suspected copy in ath_pending_review."""

    async def _score(
        self,
        client: httpx.AsyncClient,
        agent_id: UUID,
        *,
        maker: async_sessionmaker[AsyncSession],
        run_id: str,
        composite: float,
    ) -> httpx.Response:
        # Score to the k=3 quorum so the agent finalizes and the gate runs on
        # the median (= composite, since all three validators post the same).
        return await _score_to_quorum(
            client, agent_id, maker=maker, run_id=run_id, composite=composite
        )

    async def test_lexical_descendant_of_rejected_artifact_stays_scored(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        """Only exact identity may reopen a rejected row as an ATH copy hold."""
        _install_db(app, session_maker)
        _install_chain(app)
        rejected = await _seed_agent(
            session_maker,
            status=AgentStatus.EVALUATING,
            sha256="d1" * 32,
            content_fingerprint={
                "v": 2,
                "k": 256,
                "card": 200,
                "m": [f"h{i}" for i in range(200)],
            },
        )
        await self._score(
            client,
            rejected,
            maker=session_maker,
            run_id="run_lexical_rej",
            composite=0.80,
        )
        async with session_maker() as s, s.begin():
            banned = await s.get(Agent, rejected)
            assert banned is not None
            banned.status = AgentStatus.BANNED

        descendant = await _seed_agent(
            session_maker,
            status=AgentStatus.EVALUATING,
            sha256="d2" * 32,
            content_fingerprint={
                "v": 2,
                "k": 256,
                "card": 200,
                "m": [f"h{i}" for i in range(199)] + ["replacement"],
            },
        )
        response = await self._score(
            client,
            descendant,
            maker=session_maker,
            run_id="run_lexical_descendant",
            composite=0.80,
        )
        assert response.status_code == 200
        assert response.json()["status"] == AgentStatus.SCORED
        async with session_maker() as s:
            agent = await s.get(Agent, descendant)
            review = await s.scalar(
                select(AthReview).where(AthReview.agent_id == descendant)
            )
            assert agent is not None
            assert agent.status == AgentStatus.SCORED
            assert review is None

    async def test_copy_of_an_agent_whose_scores_expired_is_held(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The dueling season window ranks agents; it must not hide their source.

        Three agents reached ``scored`` in November without a copy check because
        every matching agent had left that window hours before.
        """
        _install_db(app, session_maker)
        _install_chain(app)
        incumbent = await _seed_agent(
            session_maker, status=AgentStatus.EVALUATING, sha256="cd" * 32
        )
        await self._score(
            client, incumbent, maker=session_maker, run_id="run_inc_ex", composite=0.80
        )
        copy = await _seed_agent(
            session_maker,
            status=AgentStatus.EVALUATING,
            miner_hotkey=_MINER_B,
            sha256="cd" * 32,
        )
        monkeypatch.setattr(
            "ditto.db.queries.scores._score_season_scope",
            AsyncMock(return_value=false()),
        )
        resp = await self._score(
            client, copy, maker=session_maker, run_id="run_copy_ex", composite=0.80
        )
        assert resp.json()["status"] == AgentStatus.ATH_PENDING_REVIEW
        async with session_maker() as s:
            held = await s.get(Agent, copy)
            assert held is not None
            assert held.duplicate_of == incumbent

    async def test_exact_copy_is_still_held_with_source_review_bypassed(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        """A stored ``deferred_source_review.mode="bypass"`` keeps copy holds armed.

        The retired block named the SOURCE-INTEGRITY branch and nothing else.
        Copy holds come from the duplicate-signal decision at score
        finalization, which never read that policy, so a revision that still
        carries the setting an operator was most likely to read as "screening
        off" must leave the anti-copy gate armed.
        """
        _install_db(app, session_maker)
        _install_chain(app)
        await _install_retired_bypass_revision(app, session_maker)
        incumbent = await _seed_agent(
            session_maker, status=AgentStatus.EVALUATING, sha256="cd" * 32
        )
        await self._score(
            client, incumbent, maker=session_maker, run_id="run_inc_np", composite=0.80
        )
        copy = await _seed_agent(
            session_maker,
            status=AgentStatus.EVALUATING,
            miner_hotkey=_MINER_B,
            sha256="cd" * 32,
        )
        resp = await self._score(
            client, copy, maker=session_maker, run_id="run_copy_np", composite=0.80
        )

        assert resp.status_code == 200
        assert resp.json()["status"] == AgentStatus.ATH_PENDING_REVIEW
        async with session_maker() as s:
            held = await s.get(Agent, copy)
            review = await s.scalar(select(AthReview).where(AthReview.agent_id == copy))
            assert held is not None
            assert review is not None
            assert held.status == AgentStatus.ATH_PENDING_REVIEW
            assert held.duplicate_of == incumbent
            assert review.status == "pending"
            assert review.original_duplicate_of == incumbent
            assert (
                review.algorithm_provenance["opened_at_source"]
                == "agent_finalized_audit"
            )
            # SN-499: the hold records whether its reference was public at
            # upload, so the operator queue can rank forks of a release first.
            release = review.algorithm_provenance["reference_public_release"]
            assert release == {
                "reference_agent_id": str(incumbent),
                "published_at": None,
                "public_before_upload": False,
            }

    async def test_rescore_of_held_agent_stays_held_no_409(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        _install_db(app, session_maker)
        _install_chain(app)
        incumbent = await _seed_agent(
            session_maker, status=AgentStatus.EVALUATING, sha256="cc" * 32
        )
        await self._score(
            client, incumbent, maker=session_maker, run_id="run_inc", composite=0.80
        )
        copy = await _seed_agent(
            session_maker,
            status=AgentStatus.EVALUATING,
            miner_hotkey=_MINER_B,
            sha256="cc" * 32,
        )
        await self._score(
            client, copy, maker=session_maker, run_id="run_copy", composite=0.80
        )
        # Re-scoring a held agent must not 409 and must not un-hold it.
        resp = await self._score(
            client, copy, maker=session_maker, run_id="run_copy2", composite=0.81
        )
        assert resp.status_code == 200
        assert resp.json()["status"] == AgentStatus.ATH_PENDING_REVIEW

    @pytest.mark.parametrize("later_disclosure", ["public", "never"])
    async def test_copy_of_a_subnet_published_artifact_is_not_held(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
        later_disclosure: str,
    ) -> None:
        """The white-bolt / red-dragon shape, end to end through the score path.

        Identical setup to ``test_exact_copy_is_held`` with one fact added: the
        incumbent reigned, its weights were confirmed on-chain, and the embargo
        lapsed before the second submission was uploaded -- so the subnet itself
        had already published that source. The submission scores normally, and
        the match is recorded on the audit chain rather than on the agent.
        """
        _install_db(app, session_maker)
        _install_chain(app)
        incumbent = await _seed_agent(
            session_maker, status=AgentStatus.EVALUATING, sha256="cc" * 32
        )
        await self._score(
            client, incumbent, maker=session_maker, run_id="run_inc", composite=0.80
        )
        confirmed_at = datetime.now(UTC) - timedelta(hours=200)
        async with session_maker() as s, s.begin():
            await record_first_crowned(
                s, agent_id=incumbent, now=confirmed_at - timedelta(hours=1)
            )
            await record_weight_confirmed(s, agent_id=incumbent, now=confirmed_at)
            for score in await s.scalars(
                select(Score).where(Score.agent_id == incumbent)
            ):
                score.created_at = confirmed_at - timedelta(hours=2)
            await record_collected_proof(
                s, agent_id=incumbent, confirmed_at=confirmed_at
            )
            # Released under 48 hours, then the policy tightened before the
            # second upload (the 2026-12-23 stopgap). The source stays public.
            await set_release_policy_history(
                s,
                (confirmed_at, "public", 48),
                (datetime.now(UTC) - timedelta(hours=1), later_disclosure, 8760),
            )
        # Uploaded after the 48-hour window elapsed: the source was public.
        derived = await _seed_agent(
            session_maker,
            status=AgentStatus.EVALUATING,
            miner_hotkey=_MINER_B,
            sha256="cc" * 32,
        )

        resp = await self._score(
            client, derived, maker=session_maker, run_id="run_derived", composite=0.80
        )

        assert resp.status_code == 200
        assert resp.json()["status"] == AgentStatus.SCORED
        async with session_maker() as s:
            cleared = await s.get(Agent, derived)
            review = await s.scalar(
                select(AthReview).where(AthReview.agent_id == derived)
            )
            assert cleared is not None
            assert cleared.status == AgentStatus.SCORED
            # Not branded: `duplicate_of` and `review_reason` are the hold record.
            assert cleared.duplicate_of is None
            assert cleared.review_reason is None
            assert review is None
            entry = await s.scalar(
                select(ScoreAuditEntry).where(
                    ScoreAuditEntry.agent_id == derived,
                    ScoreAuditEntry.event == EVENT_COPY_NO_OPPORTUNITY,
                )
            )
            assert entry is not None
            assert entry.payload["kind"] == "public_release"
            assert entry.payload["signal"] == "exact_byte"
            assert entry.payload["source_agent_id"] == str(incumbent)
            assert entry.payload["disclosure"] == later_disclosure


class TestPublicMirror:
    """The finalize hook mirrors the run record to the public bucket."""

    @pytest.fixture(autouse=True)
    async def _current_era(
        self, app: FastAPI, session_maker: async_sessionmaker[AsyncSession]
    ) -> None:
        """Put the fleet on the era these tests lease work in.

        Two things that used to come for free at v2 have to be stated now.
        ``active_bench_version`` answers ``DEFAULT_BENCH_VERSION`` (2) when no
        rollout row exists, and 2 is beneath the ticket floor, so the allocator
        cuts a lease the database refuses -- a 500 with nothing in it about
        benchmarks. And every v7 lease must carry an inference grant, so the
        routing policy has to exist before a job can be issued at all.

        The third precondition -- a heartbeat the fleet counts as v7-capable --
        is deliberately NOT seeded here: several tests in these classes are
        about the absence or the wrong shape of that heartbeat. Tests that want
        a job issued call ``_seed_capable_pool``.
        """
        await _seed_activated_era(session_maker)
        await _install_ticket_inference(app, session_maker)

    async def test_migrated_scored_agent_publishes_new_version_at_quorum(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        _install_db(app, session_maker)
        _install_chain(app)
        storage = _install_storage(app)
        storage.public_bucket = "ditto-public"
        storage.put_object = AsyncMock()
        # The v7 dataset pin this test used to add by hand now comes from
        # ``_seed_agent``, which pins one for the fixture era.
        agent_id = await _seed_agent(session_maker, status=AgentStatus.SCORED)

        for index, keypair in enumerate(_KEYPAIRS):
            await _seed_ticket(
                session_maker, agent_id, keypair=keypair, bench_version=7
            )
            response = await client.post(
                f"/api/v1/validator/agent/{agent_id}/score",
                json=_score_payload(
                    agent_id,
                    keypair=keypair,
                    run_id=f"run_v7_{index}",
                    bench_version=7,
                    n=206,
                    details={"bench_version": 7},
                ),
            )
            assert response.status_code == 200, response.text

        assert storage.put_object.await_count == 2
        assert [
            awaited.kwargs["key"] for awaited in storage.put_object.await_args_list
        ] == [f"scored/{agent_id}/v7.json", f"scored/{agent_id}.json"]
        record = json.loads(storage.put_object.await_args.kwargs["body"])
        assert record["bench_version"] == 7
        assert record["dataset_sha256"] == "cd" * 32
        assert len(record["scores"]) == 3

    async def test_versioned_publish_failure_does_not_block_current_alias(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        _install_db(app, session_maker)
        _install_chain(app)
        storage = _install_storage(app)
        storage.public_bucket = "ditto-public"
        storage.put_object = AsyncMock(side_effect=(RuntimeError("versioned"), None))
        agent_id = await _seed_agent(session_maker, status=AgentStatus.EVALUATING)

        await _score_to_quorum(
            client, agent_id, maker=session_maker, run_id="run_alias", composite=0.5
        )

        assert storage.put_object.await_count == 2
        assert storage.put_object.await_args_list[-1].kwargs["key"] == (
            f"scored/{agent_id}.json"
        )


class TestTranscriptPublication:
    """Offline-reproducibility hardening (v3 review finding 3): the transcript
    digest is bound into the score signature, and the transcript upload path
    only ever stores bytes that hash to a digest a signed score declared."""

    _TRANSCRIPT = b'{"run_id":"run_t_0","cases":[{"case_id":"a","response":{}}]}'
    _digest = hashlib.sha256(_TRANSCRIPT).hexdigest()

    @staticmethod
    async def _enable_mirror(maker: async_sessionmaker[AsyncSession]) -> None:
        async with maker() as session, session.begin():
            current = await session.scalar(
                select(TranscriptMirrorSettingsRevision)
                .order_by(TranscriptMirrorSettingsRevision.revision.desc())
                .limit(1)
            )
            assert current is not None
            session.add(
                TranscriptMirrorSettingsRevision(
                    parent_revision=current.revision,
                    enabled=True,
                    reason="Enable the public transcript mirror for this test",
                    actor="test",
                )
            )

    @staticmethod
    def _record_objects(storage: MagicMock) -> dict[tuple[str | None, str], bytes]:
        objects: dict[tuple[str | None, str], bytes] = {}

        async def exists(*, key: str, bucket: str | None = None) -> bool:
            return (bucket, key) in objects

        async def put(
            *, key: str, body: bytes, content_type: str, bucket: str | None = None
        ) -> None:
            assert content_type == "application/json"
            objects[bucket, key] = body

        async def get(*, key: str, max_bytes: int) -> bytes:
            body = objects[None, key]
            assert len(body) <= max_bytes
            return body

        storage.object_exists = AsyncMock(side_effect=exists)
        storage.put_object = AsyncMock(side_effect=put)
        storage.get_object = AsyncMock(side_effect=get)
        return objects

    async def test_enabled_mirror_copies_upload_before_quorum(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        _install_db(app, session_maker)
        _install_chain(app)
        storage = _install_storage(app)
        storage.public_bucket = "ditto-public"
        objects = self._record_objects(storage)
        await self._enable_mirror(session_maker)
        agent_id = await _seed_agent(session_maker, status=AgentStatus.EVALUATING)
        await self._record_score_with_transcript(client, session_maker, agent_id)

        key = f"transcripts/{self._digest}.json"
        response = await client.put(
            f"/api/v1/validator/agent/{agent_id}/transcript/run_t_0",
            content=self._TRANSCRIPT,
            headers=_transcript_headers(agent_id, "run_t_0", self._TRANSCRIPT),
        )
        assert response.status_code == 200, response.text
        assert objects[None, key] == self._TRANSCRIPT
        assert ("ditto-public", key) not in objects

        for index, keypair in enumerate(_KEYPAIRS[1:], start=1):
            await _seed_ticket(session_maker, agent_id, keypair=keypair)
            response = await client.post(
                f"/api/v1/validator/agent/{agent_id}/score",
                json=_score_payload(
                    agent_id,
                    run_id=f"run_t_{index}",
                    keypair=keypair,
                    details={"transcript_sha256": self._digest},
                ),
            )
            assert response.status_code == 200, response.text
        assert objects["ditto-public", key] == self._TRANSCRIPT

    async def test_enabled_mirror_copies_upload_after_quorum(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        _install_db(app, session_maker)
        _install_chain(app)
        storage = _install_storage(app)
        storage.public_bucket = "ditto-public"
        objects = self._record_objects(storage)
        await self._enable_mirror(session_maker)
        agent_id = await _seed_agent(session_maker, status=AgentStatus.EVALUATING)
        await _score_to_quorum(
            client,
            agent_id,
            maker=session_maker,
            run_id="run_t",
            details={"transcript_sha256": self._digest},
        )

        key = f"transcripts/{self._digest}.json"
        assert ("ditto-public", key) not in objects
        for _ in range(2):
            response = await client.put(
                f"/api/v1/validator/agent/{agent_id}/transcript/run_t_0",
                content=self._TRANSCRIPT,
                headers=_transcript_headers(agent_id, "run_t_0", self._TRANSCRIPT),
            )
            assert response.status_code == 200, response.text
        assert objects[None, key] == self._TRANSCRIPT
        assert objects["ditto-public", key] == self._TRANSCRIPT
        assert (
            sum(
                call.kwargs.get("bucket") == "ditto-public"
                and call.kwargs.get("key") == key
                for call in storage.put_object.await_args_list
            )
            == 1
        )

    @pytest.mark.parametrize("bench_version", [13, 14])
    async def test_quorum_mirror_never_exposes_v13_transcript(
        self, bench_version: int
    ) -> None:
        storage = MagicMock()
        storage.public_bucket = "ditto-public"
        storage.object_exists = AsyncMock()
        storage.put_object = AsyncMock()
        session = AsyncMock(spec=AsyncSession)

        await validator_endpoint._mirror_quorum_transcripts(
            storage,
            session,
            [
                Score(
                    bench_version=bench_version,
                    details={"transcript_sha256": self._digest},
                )
            ],
        )

        session.scalar.assert_not_awaited()
        storage.object_exists.assert_not_awaited()

        await validator_endpoint._publish_finalized_run(
            storage,
            session=session,
            agent=MagicMock(),
            scores=[
                Score(
                    bench_version=bench_version,
                    details={"transcript_sha256": self._digest},
                )
            ],
            median=0.5,
            mirror_transcripts=True,
        )
        storage.put_object.assert_not_awaited()

    async def test_enabled_mirror_keeps_held_agent_transcript_private(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        """An agent held for review publishes no transcript, even at quorum."""
        _install_db(app, session_maker)
        _install_chain(app)
        storage = _install_storage(app)
        storage.public_bucket = "ditto-public"
        objects = self._record_objects(storage)
        await self._enable_mirror(session_maker)
        agent_id = await _seed_agent(session_maker, status=AgentStatus.EVALUATING)
        await _score_to_quorum(
            client,
            agent_id,
            maker=session_maker,
            run_id="run_t",
            details={"transcript_sha256": self._digest},
        )
        async with session_maker() as session, session.begin():
            agent = await session.get(Agent, agent_id)
            assert agent is not None
            agent.status = AgentStatus.ATH_PENDING_REVIEW

        response = await client.put(
            f"/api/v1/validator/agent/{agent_id}/transcript/run_t_0",
            content=self._TRANSCRIPT,
            headers=_transcript_headers(agent_id, "run_t_0", self._TRANSCRIPT),
        )
        assert response.status_code == 200, response.text
        key = f"transcripts/{self._digest}.json"
        assert objects[None, key] == self._TRANSCRIPT
        assert ("ditto-public", key) not in objects

    async def test_finalized_run_skips_transcripts_for_held_agent(self) -> None:
        storage = MagicMock()
        storage.public_bucket = "ditto-public"
        storage.object_exists = AsyncMock(return_value=True)
        storage.get_object = AsyncMock(return_value=self._TRANSCRIPT)
        storage.put_object = AsyncMock()
        session = AsyncMock(spec=AsyncSession)
        session.scalar.return_value = None

        await validator_endpoint._publish_finalized_run(
            storage,
            session=session,
            agent=MagicMock(status=AgentStatus.ATH_PENDING_REVIEW),
            scores=[
                Score(bench_version=7, details={"transcript_sha256": self._digest})
            ],
            median=0.5,
            mirror_transcripts=True,
        )
        storage.get_object.assert_not_awaited()
        assert all(
            not str(call.kwargs.get("key", "")).startswith("transcripts/")
            for call in storage.put_object.await_args_list
        )

    async def _record_score_with_transcript(
        self,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
        agent_id: UUID,
    ) -> None:
        await _seed_ticket(session_maker, agent_id)
        response = await client.post(
            f"/api/v1/validator/agent/{agent_id}/score",
            json=_score_payload(
                agent_id,
                run_id="run_t_0",
                details={"transcript_sha256": self._digest},
            ),
        )
        assert response.status_code == 200, response.text

    async def test_submit_transcript_stores_without_public_mirror(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        _install_db(app, session_maker)
        _install_chain(app)
        storage = _install_storage(app)
        storage.public_bucket = None
        storage.put_object = AsyncMock()
        storage.object_exists = AsyncMock(return_value=False)
        agent_id = await _seed_agent(session_maker, status=AgentStatus.EVALUATING)
        await self._record_score_with_transcript(client, session_maker, agent_id)

        response = await client.put(
            f"/api/v1/validator/agent/{agent_id}/transcript/run_t_0",
            content=self._TRANSCRIPT,
            headers=_transcript_headers(agent_id, "run_t_0", self._TRANSCRIPT),
        )

        assert response.status_code == 200
        assert response.json()["stored"] is True
        storage.put_object.assert_awaited_once_with(
            key=f"transcripts/{self._digest}.json",
            body=self._TRANSCRIPT,
            content_type="application/json",
        )

    @staticmethod
    def _signed_transcript_headers(
        *,
        agent_id: UUID,
        run_id: str,
        body: bytes,
        keypair: bittensor.Keypair = _KEYPAIR,
        nonce: UUID | None = None,
        requested_at: datetime | None = None,
        sha256_override: str | None = None,
        signature_override: str | None = None,
    ) -> dict[str, str]:
        actual_nonce = nonce or uuid4()
        actual_requested = requested_at or datetime.now(UTC)
        digest = hashlib.sha256(body).hexdigest()
        signed_bytes = validator_endpoint._transcript_signing_message(
            validator_hotkey=keypair.ss58_address,
            agent_id=agent_id,
            run_id=run_id,
            transcript_sha256=digest,
            nonce=actual_nonce,
            requested_at=actual_requested,
        )
        signature = (
            signature_override
            if signature_override is not None
            else keypair.sign(signed_bytes).hex()
        )
        return {
            "X-Validator-Hotkey": keypair.ss58_address,
            "X-Validator-Transcript-Sha256": (
                sha256_override if sha256_override is not None else digest
            ),
            "X-Validator-Transcript-Nonce": str(actual_nonce),
            "X-Validator-Transcript-Requested-At": actual_requested.isoformat(),
            "X-Validator-Transcript-Signature": signature,
        }

    async def test_submit_transcript_verifies_signed_headers_and_rejects_replay(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        _install_db(app, session_maker)
        _install_chain(app)
        storage = _install_storage(app)
        storage.public_bucket = None
        objects = self._record_objects(storage)
        agent_id = await _seed_agent(session_maker, status=AgentStatus.EVALUATING)
        await self._record_score_with_transcript(client, session_maker, agent_id)

        stored_before = VALIDATOR_TRANSCRIPT_UPLOADS.labels(
            outcome="stored"
        )._value.get()
        replay_before = VALIDATOR_TRANSCRIPT_UPLOADS.labels(
            outcome="replay_nonce"
        )._value.get()
        already_before = VALIDATOR_TRANSCRIPT_UPLOADS.labels(
            outcome="already_stored"
        )._value.get()

        headers = self._signed_transcript_headers(
            agent_id=agent_id, run_id="run_t_0", body=self._TRANSCRIPT
        )
        first = await client.put(
            f"/api/v1/validator/agent/{agent_id}/transcript/run_t_0",
            content=self._TRANSCRIPT,
            headers=headers,
        )
        assert first.status_code == 200, first.text
        assert objects[None, f"transcripts/{self._digest}.json"] == self._TRANSCRIPT
        assert (
            VALIDATOR_TRANSCRIPT_UPLOADS.labels(outcome="stored")._value.get()
            == stored_before + 1
        )

        # Exact replay with the same nonce is rejected with 409.
        replay = await client.put(
            f"/api/v1/validator/agent/{agent_id}/transcript/run_t_0",
            content=self._TRANSCRIPT,
            headers=headers,
        )
        assert replay.status_code == 409, replay.text
        assert (
            VALIDATOR_TRANSCRIPT_UPLOADS.labels(outcome="replay_nonce")._value.get()
            == replay_before + 1
        )

        # Fresh nonce on the same transcript succeeds and counts already_stored.
        fresh_headers = self._signed_transcript_headers(
            agent_id=agent_id, run_id="run_t_0", body=self._TRANSCRIPT
        )
        second = await client.put(
            f"/api/v1/validator/agent/{agent_id}/transcript/run_t_0",
            content=self._TRANSCRIPT,
            headers=fresh_headers,
        )
        assert second.status_code == 200, second.text
        assert (
            VALIDATOR_TRANSCRIPT_UPLOADS.labels(outcome="already_stored")._value.get()
            == already_before + 1
        )

    async def test_submit_transcript_rejects_partial_or_invalid_proof_headers(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        _install_db(app, session_maker)
        _install_chain(app)
        storage = _install_storage(app)
        storage.public_bucket = None
        agent_id = await _seed_agent(session_maker, status=AgentStatus.EVALUATING)
        await self._record_score_with_transcript(client, session_maker, agent_id)

        # Partial headers fail closed with 401.
        partial = await client.put(
            f"/api/v1/validator/agent/{agent_id}/transcript/run_t_0",
            content=self._TRANSCRIPT,
            headers={
                "X-Validator-Hotkey": _VALIDATOR_HOTKEY,
                "X-Validator-Transcript-Sha256": self._digest,
            },
        )
        assert partial.status_code == 401, partial.text

        # Mismatched Sha256 header fails with 401.
        wrong_sha = await client.put(
            f"/api/v1/validator/agent/{agent_id}/transcript/run_t_0",
            content=self._TRANSCRIPT,
            headers=self._signed_transcript_headers(
                agent_id=agent_id,
                run_id="run_t_0",
                body=self._TRANSCRIPT,
                sha256_override="0" * 64,
            ),
        )
        assert wrong_sha.status_code == 401, wrong_sha.text

        # Bad sr25519 signature fails with 401.
        bad_sig = await client.put(
            f"/api/v1/validator/agent/{agent_id}/transcript/run_t_0",
            content=self._TRANSCRIPT,
            headers=self._signed_transcript_headers(
                agent_id=agent_id,
                run_id="run_t_0",
                body=self._TRANSCRIPT,
                signature_override="00" * 64,
            ),
        )
        assert bad_sig.status_code == 401, bad_sig.text

        # Naive (timezone-less) timestamp fails with 401.
        naive_headers = self._signed_transcript_headers(
            agent_id=agent_id, run_id="run_t_0", body=self._TRANSCRIPT
        )
        naive_headers["X-Validator-Transcript-Requested-At"] = (
            datetime.now(UTC).replace(tzinfo=None).isoformat()
        )
        naive_resp = await client.put(
            f"/api/v1/validator/agent/{agent_id}/transcript/run_t_0",
            content=self._TRANSCRIPT,
            headers=naive_headers,
        )
        assert naive_resp.status_code == 401, naive_resp.text

        # Stale timestamp (older than freshness window) fails with 409.
        stale_resp = await client.put(
            f"/api/v1/validator/agent/{agent_id}/transcript/run_t_0",
            content=self._TRANSCRIPT,
            headers=self._signed_transcript_headers(
                agent_id=agent_id,
                run_id="run_t_0",
                body=self._TRANSCRIPT,
                requested_at=datetime.now(UTC) - timedelta(minutes=10),
            ),
        )
        assert stale_resp.status_code == 409, stale_resp.text

    @pytest.mark.parametrize(
        ("payload_bytes", "score_dataset_sha", "expected_status"),
        [
            (b"not-valid-json{", None, 400),
            (b'["not", "an", "object"]', None, 400),
            (b'{"run_id":"wrong_run","cases":[]}', None, 400),
            (b'{"run_id":"run_t_0","seed":999999,"cases":[]}', None, 400),
            (b'{"run_id":"run_t_0","bench_version":999,"cases":[]}', None, 400),
            (
                b'{"run_id":"run_t_0","dataset_sha256":"'
                + b"ff" * 32
                + b'","cases":[]}',
                "aa" * 32,
                400,
            ),
            (
                b'{"run_id":"run_t_0","dataset_sha256":"'
                + b"aa" * 32
                + b'","cases":[]}',
                None,
                400,
            ),
            (b'{"run_id":"run_t_0","cases":"not-a-list"}', None, 400),
            (
                b'{"run_id":"run_t_0","seed":8675309,"bench_version":7,'
                b'"dataset_sha256":"' + b"AA" * 32 + b'","cases":[]}',
                "aa" * 32,
                200,
            ),
        ],
    )
    async def test_submit_transcript_validates_json_and_score_binding(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
        payload_bytes: bytes,
        score_dataset_sha: str | None,
        expected_status: int,
    ) -> None:
        _install_db(app, session_maker)
        _install_chain(app)
        storage = _install_storage(app)
        storage.public_bucket = None
        storage.put_object = AsyncMock()
        storage.object_exists = AsyncMock(return_value=False)
        agent_id = await _seed_agent(session_maker, status=AgentStatus.EVALUATING)
        digest = hashlib.sha256(payload_bytes).hexdigest()
        details: dict[str, object] = {"transcript_sha256": digest}
        if score_dataset_sha is not None:
            details["dataset_sha256"] = score_dataset_sha
        await _seed_ticket(session_maker, agent_id)
        score_resp = await client.post(
            f"/api/v1/validator/agent/{agent_id}/score",
            json=_score_payload(agent_id, run_id="run_t_0", details=details),
        )
        assert score_resp.status_code == 200, score_resp.text

        response = await client.put(
            f"/api/v1/validator/agent/{agent_id}/transcript/run_t_0",
            content=payload_bytes,
            headers=self._signed_transcript_headers(
                agent_id=agent_id, run_id="run_t_0", body=payload_bytes
            ),
        )
        assert response.status_code == expected_status, response.text
        if expected_status == 200:
            storage.put_object.assert_awaited_once()
        else:
            storage.put_object.assert_not_awaited()


class TestQuorumSpreadTelemetry:
    """Within-quorum spread telemetry at finalization is strictly observational."""

    def test_record_quorum_spread_telemetry_tight_vs_extreme(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        agent_id = uuid4()
        extreme_before = VALIDATOR_QUORUM_EXTREME_SPREAD._value.get()
        hist_count_before = VALIDATOR_QUORUM_SPREAD._sum.get()

        tight_scores = [
            Score(validator_hotkey=f"v{i}", composite=comp)
            for i, comp in enumerate((0.80, 0.82, 0.84))
        ]
        with caplog.at_level(
            logging.WARNING, logger="ditto.api_server.endpoints.validator"
        ):
            tight_spread = validator_endpoint._record_quorum_spread_telemetry(
                agent_id, 13, tight_scores
            )
        assert tight_spread == pytest.approx(0.04)
        assert VALIDATOR_QUORUM_EXTREME_SPREAD._value.get() == extreme_before
        assert VALIDATOR_QUORUM_SPREAD._sum.get() == pytest.approx(
            hist_count_before + 0.04
        )
        assert not caplog.records

        wide_scores = [
            Score(validator_hotkey="v_high", composite=0.90),
            Score(validator_hotkey="v_mid", composite=0.55),
            Score(validator_hotkey="v_low", composite=0.20),
        ]
        with caplog.at_level(
            logging.WARNING, logger="ditto.api_server.endpoints.validator"
        ):
            wide_spread = validator_endpoint._record_quorum_spread_telemetry(
                agent_id, 13, wide_scores
            )
        assert wide_spread == pytest.approx(0.70)
        assert VALIDATOR_QUORUM_EXTREME_SPREAD._value.get() == extreme_before + 1
        assert any(
            "quorum extreme composite spread" in rec.message
            and str(agent_id) in rec.message
            and "bench_version=13" in rec.message
            for rec in caplog.records
        )

    async def test_finalization_emits_spread_telemetry_without_altering_median(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        _install_db(app, session_maker)
        _install_chain(app)
        _install_storage(app)
        agent_id = await _seed_agent(session_maker, status=AgentStatus.EVALUATING)
        extreme_before = VALIDATOR_QUORUM_EXTREME_SPREAD._value.get()

        composites = (0.20, 0.55, 0.90)
        with caplog.at_level(
            logging.WARNING, logger="ditto.api_server.endpoints.validator"
        ):
            for index, (kp, composite) in enumerate(
                zip(_KEYPAIRS, composites, strict=True)
            ):
                await _seed_ticket(session_maker, agent_id, keypair=kp)
                resp = await client.post(
                    f"/api/v1/validator/agent/{agent_id}/score",
                    json=_score_payload(
                        agent_id,
                        run_id=f"run_spread_{index}",
                        keypair=kp,
                        composite=composite,
                    ),
                )
                assert resp.status_code == 200, resp.text

        assert VALIDATOR_QUORUM_EXTREME_SPREAD._value.get() == extreme_before + 1
        assert any(str(agent_id) in rec.message for rec in caplog.records)

        # Outcome is strictly unchanged: agent finalized as SCORED with median 0.55.
        async with session_maker() as session:
            agent = await session.get(Agent, agent_id)
            assert agent is not None
            assert agent.status == AgentStatus.SCORED
            audit_rows = (
                await session.scalars(
                    select(ScoreAuditEntry).where(
                        ScoreAuditEntry.agent_id == agent_id,
                        ScoreAuditEntry.event == EVENT_FINALIZED,
                    )
                )
            ).all()
            assert len(audit_rows) == 1
            assert audit_rows[0].payload["median_composite"] == pytest.approx(0.55)
            assert audit_rows[0].payload["status"] == AgentStatus.SCORED.value

    async def test_finalization_at_single_score_under_popi_enforce_stage1_quorum_1(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        from ditto.api_models.popi import (
            PopiSettingsUpdate,
            PopiSettingsValues,
            popi_settings_confirmation,
        )
        from ditto.api_server import popi as popi_lane

        _install_db(app, session_maker)
        _install_chain(app)
        _install_storage(app)
        agent_id = await _seed_agent(session_maker, status=AgentStatus.EVALUATING)

        async with session_maker() as session, session.begin():
            await popi_lane.apply_settings(
                session,
                PopiSettingsUpdate(
                    expected_version=0,
                    settings=PopiSettingsValues(mode="enforce", agent_stage1_quorum=1),
                    reason="Single-pass Stage-1 quorum under PoPI enforce",
                    actor="ops@test",
                    confirmation=popi_settings_confirmation("enforce"),
                ),
            )

        kp = _KEYPAIRS[0]
        await _seed_ticket(session_maker, agent_id, keypair=kp)
        resp = await client.post(
            f"/api/v1/validator/agent/{agent_id}/score",
            json=_score_payload(
                agent_id,
                run_id="run_popi_single_pass",
                keypair=kp,
                composite=0.81,
            ),
        )
        assert resp.status_code == 200, resp.text

        async with session_maker() as session:
            agent = await session.get(Agent, agent_id)
            assert agent is not None
            assert agent.status == AgentStatus.SCORED
            audit_rows = (
                await session.scalars(
                    select(ScoreAuditEntry).where(
                        ScoreAuditEntry.agent_id == agent_id,
                        ScoreAuditEntry.event == EVENT_FINALIZED,
                    )
                )
            ).all()
            assert len(audit_rows) == 1
            assert audit_rows[0].payload["quorum"] == 1
            assert audit_rows[0].payload["score_count"] == 1
            assert audit_rows[0].payload["median_composite"] == pytest.approx(0.81)


class TestQuorumRaisedAfterFinalization:
    """An agent finalized at 1/3 under PoPI enforce, after the quorum returns to 3.

    ``scored`` is never leased, so without a reopen it could not collect the
    two scores the raised quorum asks for.
    """

    @pytest.fixture(autouse=True)
    async def _current_era(
        self, app: FastAPI, session_maker: async_sessionmaker[AsyncSession]
    ) -> None:
        await _seed_activated_era(session_maker)
        _install_db(app, session_maker)
        _install_chain(app)
        _install_storage(app)

    async def _set_mode(
        self, maker: async_sessionmaker[AsyncSession], mode: PopiMode
    ) -> None:
        from ditto.api_models.popi import (
            PopiSettingsUpdate,
            PopiSettingsValues,
            popi_settings_confirmation,
        )
        from ditto.api_server import popi as popi_lane

        async with maker() as session, session.begin():
            _, row = await popi_lane.load_settings(session)
            await popi_lane.apply_settings(
                session,
                PopiSettingsUpdate(
                    expected_version=row.version if row is not None else 0,
                    settings=PopiSettingsValues(mode=mode, agent_stage1_quorum=1),
                    reason=f"Switch PoPI to {mode}",
                    actor="ops@test",
                    confirmation=popi_settings_confirmation(mode),
                ),
            )

    async def _lease_and_score(
        self,
        client: httpx.AsyncClient,
        maker: async_sessionmaker[AsyncSession],
        agent_id: UUID,
        *,
        keypair: bittensor.Keypair,
        composite: float,
    ) -> str:
        """One real allocator lease, then its score; returns the agent status."""
        async with maker() as session, session.begin():
            ticket = await issue_ticket(
                session,
                validator_hotkey=keypair.ss58_address,
                now=datetime.now(UTC),
                ttl=timedelta(hours=1),
                bench_version=_BENCH_VERSION,
            )
            assert ticket is not None
            assert ticket.agent_id == agent_id
            deadline = ticket.deadline
        resp = await client.post(
            f"/api/v1/validator/agent/{agent_id}/score",
            json=_score_payload(
                agent_id,
                run_id=f"run_{keypair.ss58_address[:8]}",
                keypair=keypair,
                composite=composite,
                n=114,
                ticket_deadline=deadline,
            ),
        )
        assert resp.status_code == 200, resp.text
        return resp.json()["status"]

    async def _events(
        self, maker: async_sessionmaker[AsyncSession], agent_id: UUID
    ) -> list[tuple[str, int, int]]:
        async with maker() as session:
            rows = await session.scalars(
                select(ScoreAuditEntry)
                .where(
                    ScoreAuditEntry.agent_id == agent_id,
                    ScoreAuditEntry.event != "score",
                )
                .order_by(ScoreAuditEntry.seq)
            )
            return [
                (row.event, row.payload["quorum"], row.payload["score_count"])
                for row in rows
            ]

    async def _pending(self, maker: async_sessionmaker[AsyncSession]) -> list[str]:
        from ditto.api_server.popi_council_loop import build_pending_candidates_page

        async with maker() as session:
            page = await build_pending_candidates_page(session, track="agent")
        return [item.submission_id for item in page.items]

    async def _ranked(self, maker: async_sessionmaker[AsyncSession]) -> list[UUID]:
        from ditto.db.queries.scores import list_eligible_ledger

        async with maker() as session:
            rows = await list_eligible_ledger(session, bench_version=_BENCH_VERSION)
        return [row.agent_id for row in rows]

    async def _status(
        self, maker: async_sessionmaker[AsyncSession], agent_id: UUID
    ) -> AgentStatus:
        async with maker() as session:
            agent = await session.get(Agent, agent_id)
            assert agent is not None
            return agent.status

    @pytest.mark.parametrize("already_stranded", [False, True])
    @pytest.mark.parametrize("mode", ["hybrid", "shadow", "off"])
    async def test_agent_collects_the_missing_scores_and_finalizes_at_three(
        self,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
        already_stranded: bool,
        mode: PopiMode,
    ) -> None:
        from ditto.db.queries import quorum_reopen

        await self._set_mode(session_maker, "enforce")
        agent_id = await _seed_agent(session_maker, status=AgentStatus.EVALUATING)
        status = await self._lease_and_score(
            client, session_maker, agent_id, keypair=_KEYPAIRS[0], composite=0.90
        )
        assert status == AgentStatus.SCORED
        assert await self._pending(session_maker) == [str(agent_id)]

        if already_stranded:
            # The production rows: the mode changed before the settings write
            # reopened anything, and only the periodic sweep can recover them.
            with monkeypatch.context() as patched:
                patched.setattr(
                    quorum_reopen, "reopen_below_quorum_agents", AsyncMock()
                )
                await self._set_mode(session_maker, mode)
            assert await self._status(session_maker, agent_id) == AgentStatus.SCORED
            assert await quorum_reopen.sweep_below_quorum_agents(session_maker) == 1
        else:
            await self._set_mode(session_maker, mode)
        assert await self._status(session_maker, agent_id) == AgentStatus.EVALUATING
        assert await quorum_reopen.sweep_below_quorum_agents(session_maker) == 0
        assert await self._pending(session_maker) == []
        assert await self._ranked(session_maker) == []

        # The validator that already scored is not leased the agent again.
        async with session_maker() as session, session.begin():
            assert (
                await issue_ticket(
                    session,
                    validator_hotkey=_KEYPAIRS[0].ss58_address,
                    now=datetime.now(UTC),
                    ttl=timedelta(hours=1),
                    bench_version=_BENCH_VERSION,
                )
                is None
            )

        status = await self._lease_and_score(
            client, session_maker, agent_id, keypair=_KEYPAIRS[1], composite=0.80
        )
        assert status == AgentStatus.EVALUATING
        assert await self._pending(session_maker) == []
        status = await self._lease_and_score(
            client, session_maker, agent_id, keypair=_KEYPAIRS[2], composite=0.84
        )
        assert status == AgentStatus.SCORED

        assert await self._events(session_maker, agent_id) == [
            ("agent_finalized", 1, 1),
            ("agent_quorum_reopened", 3, 1),
            ("agent_finalized", 3, 3),
        ]
        record = (await client.get(f"/api/v1/public/agent/{agent_id}/scores")).json()
        assert record["score_count"] == 3
        assert record["median_composite"] == pytest.approx(0.84)
        assert await self._ranked(session_maker) == [agent_id]
        assert await self._pending(session_maker) == [str(agent_id)]
        assert await quorum_reopen.sweep_below_quorum_agents(session_maker) == 0

    async def _cleared_copy(
        self,
        client: httpx.AsyncClient,
        maker: async_sessionmaker[AsyncSession],
        *,
        reviewed_reference: UUID | None,
    ) -> tuple[UUID, UUID]:
        """A copy whose review was cleared at 1/1, then reopened at quorum 3."""
        incumbent = await _seed_agent(
            maker,
            status=AgentStatus.EVALUATING,
            sha256="cd" * 32,
            created_at=datetime.now(UTC) - timedelta(minutes=30),
        )
        await _score_to_quorum(client, incumbent, maker=maker, run_id="run_incumbent")
        await self._set_mode(maker, "enforce")
        copy = await _seed_agent(
            maker,
            status=AgentStatus.EVALUATING,
            miner_hotkey=_MINER_B,
            sha256="cd" * 32,
        )
        status = await self._lease_and_score(
            client, maker, copy, keypair=_KEYPAIRS[0], composite=0.82
        )
        assert status == AgentStatus.ATH_PENDING_REVIEW
        await self._set_mode(maker, "hybrid")
        assert await self._status(maker, copy) == AgentStatus.ATH_PENDING_REVIEW
        async with maker() as session, session.begin():
            agent = await session.get(Agent, copy)
            review = await session.scalar(
                select(AthReview).where(AthReview.agent_id == copy)
            )
            assert agent is not None and review is not None
            assert review.original_duplicate_of == incumbent
            review.original_duplicate_of = reviewed_reference or incumbent
            review.status = "resolved"
            review.resolution = "clear"
            review.resolution_reason = "Independent work"
            review.resolved_by = "ops@test"
            review.resolved_at = datetime.now(UTC)
            agent.status = AgentStatus.SCORED
        return incumbent, copy

    async def test_operator_clear_against_the_same_reference_stands(
        self,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        from ditto.db.queries.quorum_reopen import sweep_below_quorum_agents

        _, copy = await self._cleared_copy(
            client, session_maker, reviewed_reference=None
        )
        assert await sweep_below_quorum_agents(session_maker) == 1
        for keypair in _KEYPAIRS[1:]:
            status = await self._lease_and_score(
                client, session_maker, copy, keypair=keypair, composite=0.82
            )
        assert status == AgentStatus.SCORED

    async def test_unruled_copy_signal_reopens_the_one_review(
        self,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        """A clear that never ruled on this reference does not excuse the match."""
        from ditto.db.queries.quorum_reopen import sweep_below_quorum_agents

        other = await _seed_agent(
            session_maker, status=AgentStatus.REJECTED, sha256="ef" * 32
        )
        incumbent, copy = await self._cleared_copy(
            client, session_maker, reviewed_reference=other
        )
        assert await sweep_below_quorum_agents(session_maker) == 1
        for keypair in _KEYPAIRS[1:]:
            status = await self._lease_and_score(
                client, session_maker, copy, keypair=keypair, composite=0.82
            )
        assert status == AgentStatus.ATH_PENDING_REVIEW
        async with session_maker() as session:
            reviews = list(
                await session.scalars(
                    select(AthReview).where(AthReview.agent_id == copy)
                )
            )
            assert [review.status for review in reviews] == ["pending"]
            action = await session.scalar(
                select(AthReviewAction).where(
                    AthReviewAction.review_id == reviews[0].review_id
                )
            )
            assert action is not None
            assert action.action == "reopen"
            assert action.evidence["duplicate_of"] == str(incumbent)


class TestMultiValidatorConsensus:
    @pytest.fixture(autouse=True)
    async def _current_era(
        self, app: FastAPI, session_maker: async_sessionmaker[AsyncSession]
    ) -> None:
        """Put the fleet on the era these tests lease work in.

        Same reason as the identical fixture on ``TestFailJob``: with no
        rollout row the platform reports the floor, and every v7 lease has to
        carry an inference grant, so the routing policy must exist before a job
        can be issued at all. At v2 both came for free.
        """
        await _seed_activated_era(session_maker)
        await _install_ticket_inference(app, session_maker)

    """The k=3 consensus semantics the decentralized design promises: the
    canonical score is the MEDIAN of the (differing) independent validator
    composites, the full per-validator record is exposed publicly, and an
    expired ticket re-opens the slot so a shut-out validator can pick the agent
    up. These exercise consensus correctness end to end, complementing the
    all-equal-composite quorum tests above."""

    async def test_finalizes_on_median_of_differing_scores(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        # Three independent validators disagree. The platform must finalize on the
        # MEDIAN (0.82), never the mean (0.7067) or any single validator's number.
        composites = {_KEYPAIRS[0]: 0.40, _KEYPAIRS[1]: 0.82, _KEYPAIRS[2]: 0.90}
        agent_id = await _seed_agent(session_maker, status=AgentStatus.EVALUATING)
        _install_db(app, session_maker)
        _install_chain(app)

        last: httpx.Response | None = None
        for i, (kp, comp) in enumerate(composites.items()):
            await _seed_ticket(session_maker, agent_id, keypair=kp)
            last = await client.post(
                f"/api/v1/validator/agent/{agent_id}/score",
                json=_score_payload(
                    agent_id, run_id=f"run_med_{i}", keypair=kp, composite=comp
                ),
            )
            assert last.status_code == 200, last.text
        assert last is not None
        assert last.json()["status"] == AgentStatus.SCORED

        # Public transparency record (the diagram's "which validators / all 3
        # scores + median"): all three validators, their exact composites +
        # signatures, and the median the platform finalized on.
        record = await client.get(f"/api/v1/public/agent/{agent_id}/scores")
        assert record.status_code == 200, record.text
        body = record.json()
        assert body["score_count"] == 3
        assert body["quorum"] == 3
        assert body["median_composite"] == pytest.approx(0.82)
        by_hotkey = {s["validator_hotkey"]: s["composite"] for s in body["scores"]}
        assert by_hotkey == {
            kp.ss58_address: pytest.approx(comp) for kp, comp in composites.items()
        }
        assert all(s["signature"] for s in body["scores"])
        assert all(
            datetime.fromisoformat(s["ticket_deadline"].replace("Z", "+00:00"))
            == _TICKET_DEADLINE
            for s in body["scores"]
        )


def test_dev_bypass_permit_refused_on_mainnet(monkeypatch) -> None:
    """The dev permit-bypass flag is honored off mainnet but refused on finney,
    so a stray env var can never open the validator surface on production."""
    from ditto.api_server.endpoints.validator import _dev_bypass_permit

    # Unset: never bypass, regardless of network.
    monkeypatch.delenv("DITTO_DEV_ALLOW_UNPERMITTED_VALIDATOR", raising=False)
    assert _dev_bypass_permit("finney") is False
    assert _dev_bypass_permit("ws://localhost:9944") is False

    # Set: honored on a dev/local network...
    monkeypatch.setenv("DITTO_DEV_ALLOW_UNPERMITTED_VALIDATOR", "true")
    assert _dev_bypass_permit("ws://localhost:9944") is True
    assert _dev_bypass_permit("test") is True
    # ...but refused on mainnet even when explicitly set.
    assert _dev_bypass_permit("finney") is False
    assert _dev_bypass_permit("Finney") is False
    assert _dev_bypass_permit("mainnet") is False


async def test_idle_qualification_refresh_is_single_flight_and_throttled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from ditto.api_server.endpoints import validator

    refresh = AsyncMock(return_value=0)
    monkeypatch.setattr(validator, "refresh_rolling_qualification", refresh)
    monkeypatch.setattr(validator, "_qualification_refresh_due", 0.0)
    monkeypatch.setattr(validator.time, "monotonic", lambda: 100.0)
    session = AsyncMock()
    generator = AsyncMock()
    now = datetime.now(UTC)

    await validator._refresh_qualification_if_due(session, generator=generator, now=now)
    await validator._refresh_qualification_if_due(session, generator=generator, now=now)

    refresh.assert_awaited_once_with(session, generator=generator, now=now)


def test_infra_retry_backoff_doubles_and_caps() -> None:
    from ditto.db.queries.retry_budget import (
        INFRA_RETRY_BACKOFF_BASE,
        INFRA_RETRY_BACKOFF_CAP,
        infra_retry_backoff,
    )

    # First infra failure gets the base cooldown; each subsequent one doubles
    # until the cap, so a sustained outage backs off but never past the ceiling.
    assert infra_retry_backoff(1) == INFRA_RETRY_BACKOFF_BASE
    assert infra_retry_backoff(2) == INFRA_RETRY_BACKOFF_BASE * 2
    assert infra_retry_backoff(3) == INFRA_RETRY_BACKOFF_BASE * 4
    assert infra_retry_backoff(99) == INFRA_RETRY_BACKOFF_CAP
    # Monotonic non-decreasing and never above the cap.
    prev = timedelta(0)
    for grants in range(1, 20):
        current = infra_retry_backoff(grants)
        assert current >= prev
        assert current <= INFRA_RETRY_BACKOFF_CAP
        prev = current


def _install_chain_with_finalized_hash(
    app: FastAPI,
    *,
    block_number: int,
    finalized_hash: str | Exception,
) -> MagicMock:
    """Like :func:`_install_chain_with_block`, plus one answer for the
    confirmation seed anchor's ``get_finalized_block_hash`` read: a hash once
    the anchor height is finalized, or the chain error the wait sees before."""
    from ditto.chain.models import BlockInfo

    neurons = [
        NeuronInfo(
            hotkey=keypair.ss58_address,
            coldkey="5GReceiverColdkeyPlaceholderXXXXXXXXXXXXXXXXXXX",
            uid=uid,
            stake=1000.0,
            validator_permit=True,
        )
        for uid, keypair in enumerate(_KEYPAIRS, start=1)
    ]
    chain = MagicMock()
    chain.get_recent_neurons = AsyncMock(return_value=neurons)
    chain.get_latest_block = AsyncMock(
        return_value=BlockInfo(number=block_number, hash="00" * 32, timestamp=0)
    )
    if isinstance(finalized_hash, Exception):
        chain.get_finalized_block_hash = AsyncMock(side_effect=finalized_hash)
    else:
        chain.get_finalized_block_hash = AsyncMock(return_value=finalized_hash)

    async def _chain() -> MagicMock:
        return chain

    app.dependency_overrides[get_chain_client] = _chain
    return chain


def _install_chain_with_block(
    app: FastAPI,
    *,
    block_number: int,
    extra_keypairs: tuple[bittensor.Keypair, ...] = (),
) -> None:
    from ditto.chain.models import BlockInfo

    neurons = [
        NeuronInfo(
            hotkey=keypair.ss58_address,
            coldkey="5GReceiverColdkeyPlaceholderXXXXXXXXXXXXXXXXXXX",
            uid=uid,
            stake=1000.0,
            validator_permit=True,
        )
        for uid, keypair in enumerate((*_KEYPAIRS, *extra_keypairs), start=1)
    ]

    async def _chain() -> MagicMock:
        chain = MagicMock()
        chain.get_recent_neurons = AsyncMock(return_value=neurons)
        chain.get_latest_block = AsyncMock(
            return_value=BlockInfo(number=block_number, hash="00" * 32, timestamp=0)
        )
        return chain

    app.dependency_overrides[get_chain_client] = _chain


async def _seed_top5_emission_set(
    maker: async_sessionmaker[AsyncSession],
    *,
    bench_version: int = _BENCH_VERSION,
    composites: list[float] | None = None,
    composite_stderr: float = 0.03,
    seed_heartbeats: bool = True,
) -> list[UUID]:
    """Seed a scored emission set on ``bench_version`` AND make it the era.

    The activation row is not decoration. Every reader of this ledger -- the
    confirmation lane, the KOTH fold, the public projection -- keys on
    ``active_bench_version``, which with no rollout row at all still answers
    ``DEFAULT_BENCH_VERSION`` (2). While these scores lived at v2 that happened
    to line up; now that the floor forces them to v7 it does not, and without
    the activation the whole set would be an island nothing reads.

    The activation goes through ``_seed_activated_era`` rather than being
    inserted here. ``(from_version, desired_version)`` is UNIQUE, so a second
    writer of the same transition is a duplicate-key error, not a second era --
    and every test class that leases work already installs that exact row from
    an autouse fixture. Sharing the one idempotent writer lets the two compose.
    """
    composites = composites or [0.90, 0.88, 0.86, 0.84, 0.82, 0.80]
    agent_ids = [
        await _seed_agent(
            maker,
            status=AgentStatus.SCORED,
            name=f"top5-{rank}",
            miner_hotkey=f"5TopMiner{rank}",
            sha256=f"{rank:02d}" * 32,
            created_at=datetime.now(UTC) - timedelta(days=10 - rank),
        )
        for rank in range(len(composites))
    ]
    activated_at = datetime.now(UTC) - timedelta(hours=2)
    await _seed_activated_era(maker, version=bench_version, activated_at=activated_at)
    async with maker() as session, session.begin():
        for agent_id, composite in zip(agent_ids, composites, strict=True):
            for index, keypair in enumerate(_KEYPAIRS):
                session.add(
                    Score(
                        agent_id=agent_id,
                        bench_version=bench_version,
                        validator_hotkey=keypair.ss58_address,
                        run_id=f"top5-{agent_id}-{index}",
                        signature=None,
                        seed=index,
                        composite=composite,
                        tool_mean=composite,
                        memory_mean=composite,
                        median_ms=100,
                        n=114,
                        details={
                            "bench_version": bench_version,
                            "composite_stderr": composite_stderr,
                        },
                        generated_at=datetime.now(UTC),
                    )
                )
    if seed_heartbeats:
        # Capability-bearing, not bare. Above v6 the confirmation lane refuses
        # (428) any validator whose heartbeat cannot show ticket inference and
        # a v7 calibration, so a heartbeat with no capabilities at all -- which
        # is all these fixtures used to need -- now reads as incapable.
        capabilities = _scorer_capable_capabilities(
            now=datetime.now(UTC), versions=(bench_version,)
        )
        for keypair in _KEYPAIRS:
            await _seed_validator_heartbeat(
                maker,
                keypair=keypair,
                protocol_version=13,
                capabilities=capabilities,
                stack=_V7_STACK,
            )
    return agent_ids


async def _seed_ranked_pool(
    maker: async_sessionmaker[AsyncSession], *, size: int
) -> list[UUID]:
    """Seed ``size`` ranked agents so the cohort can extend past the top five."""
    return await _seed_top5_emission_set(
        maker,
        composites=[round(0.90 - rank / 100, 2) for rank in range(size)],
    )


async def _seed_confirmation_wave(
    maker: async_sessionmaker[AsyncSession],
    agent_ids: Sequence[UUID],
    *,
    seed: int,
    bench_version: int = _BENCH_VERSION,
    composite: float = 0.90,
) -> None:
    """Record one already-scored wave seed for ``agent_ids``.

    ``composite`` defaults to the champion's own score on purpose: a completed
    wave feeds ``effective_composite``, so a low value here would re-rank the
    pool and quietly change which agents the test is even talking about.
    """
    async with maker() as session, session.begin():
        for index, agent_id in enumerate(agent_ids):
            session.add(
                ConfirmationScore(
                    agent_id=agent_id,
                    validator_hotkey=_VALIDATOR_HOTKEY,
                    bench_version=bench_version,
                    seed=seed,
                    composite=composite,
                    run_id=f"wave-{seed}-{index}",
                    signature=None,
                )
            )


async def _set_retest_cohort_size(
    maker: async_sessionmaker[AsyncSession], size: int, **band: object
) -> None:
    settings: dict[str, object] = {
        "aggregate_mode": "fleet_ready",
        "idle_retests_enabled": False,
        "retest_cohort_size": size,
    }
    settings.update(band)
    async with maker() as session, session.begin():
        session.add(
            ContinualRetestSettingsRevision(
                parent_revision=0,
                scope="*",
                settings=settings,
                checksum="b" * 64,
                reason="retest deeper than the emission set",
                actor="operator@example.com",
            )
        )


def _top5_job_payload(
    champion: UUID,
    member: UUID,
    *,
    keypair: bittensor.Keypair = _KEYPAIR,
) -> dict[str, str]:
    nonce = uuid4()
    requested_at = datetime.now(UTC)
    requested = requested_at.isoformat(timespec="microseconds")
    validator_hotkey = keypair.ss58_address
    message = (
        "validator-top5-confirmation-job:v1:"
        f"{validator_hotkey}:{champion}:{member}:{nonce}:{requested}"
    ).encode()
    return {
        "validator_hotkey": validator_hotkey,
        "champion_agent_id": str(champion),
        "member_agent_id": str(member),
        "nonce": str(nonce),
        "requested_at": requested_at.isoformat(),
        "signature": keypair.sign(message).hex(),
    }


def _auto_top5_job_payload(
    slot_id: str,
    *,
    keypair: bittensor.Keypair = _KEYPAIR,
) -> dict[str, str]:
    nonce = uuid4()
    requested_at = datetime.now(UTC)
    requested = requested_at.isoformat(timespec="microseconds")
    validator_hotkey = keypair.ss58_address
    message = (
        "validator-top5-confirmation-job:v2:"
        f"{validator_hotkey}:{slot_id}:{nonce}:{requested}"
    ).encode()
    return {
        "validator_hotkey": validator_hotkey,
        "slot_id": slot_id,
        "nonce": str(nonce),
        "requested_at": requested_at.isoformat(),
        "signature": keypair.sign(message).hex(),
    }


def _top5_auth_header(keypair: bittensor.Keypair) -> dict[str, str]:
    return {"X-Validator-Hotkey": keypair.ss58_address}


def _top5_score_payload(
    agent_id: UUID,
    *,
    deadline: datetime,
    seeds: list[int],
    composites: list[float],
) -> dict[str, object]:
    report: dict[str, object] = {
        "run_id": "top5-confirmation-run",
        "bench_version": _BENCH_VERSION,
        "seed": seeds[0],
        "composite": statistics.median(composites),
        "tool_mean": statistics.median(composites),
        "memory_mean": statistics.median(composites),
        "median_ms": 100,
        "n": 114,
        "confirmation_seeds": seeds,
        "confirmation_composites": composites,
        "generated_at": datetime.now(UTC).isoformat(),
        "per_case": [],
    }
    lease = deadline.astimezone(UTC).isoformat(timespec="microseconds")
    pairs = json.dumps(list(zip(seeds, composites, strict=True)), separators=(",", ":"))
    message = (
        "validator-top5-confirmation-score:v1:"
        f"{_VALIDATOR_HOTKEY}:{agent_id}:{lease}:top5-confirmation-run:"
        f"{_BENCH_VERSION}:{pairs}"
    ).encode()
    return {
        "validator_hotkey": _VALIDATOR_HOTKEY,
        "ticket_deadline": deadline.isoformat(),
        "signature": _KEYPAIR.sign(message).hex(),
        "report": report,
    }


class TestTop5ConfirmationLane:
    @pytest.fixture(autouse=True)
    async def _v7_lane(
        self, app: FastAPI, session_maker: async_sessionmaker[AsyncSession]
    ) -> None:
        """Everything the lane needs once the era it retests is v7.

        The emission sets below used to sit on v2, where a confirmation claim
        needed no dataset generator and no inference grant at all. Neither is
        optional now: ``top5-confirmation-job`` pins a dataset per seed and
        refuses (503) any lease it cannot attach a grant to. Wiring both here
        keeps every test in the class about what it was about -- claims,
        cohorts, bands, waves -- instead of about v7 plumbing.
        """
        _install_dataset_generator(app)
        await _install_ticket_inference(app, session_maker)

    async def test_binding_version_withholds_fresh_seeds_until_the_anchor_pins(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Bench v13+ lane: first claim opens the reign's anchor and issues
        nothing until ``B_ready + Δ`` is finalized; then every fresh seed is
        the block-bound family and the lease carries its binding."""
        from ditto.api_server import crn as crn_mod
        from ditto.api_server.crn import (
            CRN_ANCHOR_BLOCK_DELTA,
            champion_anchored_seeds,
        )
        from ditto.chain import ExtrinsicNotFoundError
        from ditto.db.models import ConfirmationSeedAnchor

        # The fixture era is v7; the floor is read at call time, so lower it
        # to the era instead of standing up a v13 fixture stack.
        monkeypatch.setattr(
            crn_mod, "CRN_BLOCK_BINDING_MIN_BENCH_VERSION", _BENCH_VERSION
        )
        members = await _seed_top5_emission_set(session_maker)
        champion = members[0]
        _install_db(app, session_maker)
        _install_chain_with_finalized_hash(
            app,
            block_number=100,
            finalized_hash=ExtrinsicNotFoundError("block 110 is not finalized"),
        )

        waiting = await client.post(
            "/api/v1/validator/top5-confirmation-job",
            headers=_AUTH_HEADER,
            json=_auto_top5_job_payload("slot-0"),
        )
        assert waiting.status_code == 204, waiting.text
        async with session_maker() as session:
            anchors = (await session.scalars(select(ConfirmationSeedAnchor))).all()
            tickets = (await session.scalars(select(ValidatorTicket))).all()
        assert [
            (a.champion_agent_id, a.bench_version, a.ready_block, a.anchor_block)
            for a in anchors
        ] == [(champion, _BENCH_VERSION, 100, 100 + CRN_ANCHOR_BLOCK_DELTA)]
        assert anchors[0].anchor_block_hash is None
        assert tickets == []

        block_hash = "0x" + "ab" * 32
        _install_chain_with_finalized_hash(
            app, block_number=130, finalized_hash=block_hash
        )
        issued = await client.post(
            "/api/v1/validator/top5-confirmation-job",
            headers=_AUTH_HEADER,
            json=_auto_top5_job_payload("slot-0"),
        )
        assert issued.status_code == 200, issued.text
        body = issued.json()
        assert body["agent_id"] == str(champion)
        bound_family = champion_anchored_seeds(
            champion, version=_BENCH_VERSION, max_seeds=15, block_hash=block_hash
        )
        assert body["confirmation_datasets"] == [
            {
                "seed": bound_family[0],
                "dataset_sha256": hashlib.sha256(
                    f"{_BENCH_VERSION}:{bound_family[0]}".encode()
                ).hexdigest(),
                "run_size": "full",
                "anchor_agent_id": str(champion),
                "seed_index": 0,
                "seed_block": 100 + CRN_ANCHOR_BLOCK_DELTA,
                "seed_block_hash": block_hash,
            }
        ]
        # The unbound legacy family is what a miner could precompute from the
        # public board; it is not what was issued.
        assert (
            bound_family[0]
            != champion_anchored_seeds(champion, version=_BENCH_VERSION, max_seeds=1)[0]
        )
        async with session_maker() as session:
            anchor = await session.get(
                ConfirmationSeedAnchor, (champion, _BENCH_VERSION, UUID(int=0))
            )
            assert anchor is not None
            # The anchor did not move with the newer head observed at claim time.
            assert (anchor.ready_block, anchor.anchor_block) == (
                100,
                100 + CRN_ANCHOR_BLOCK_DELTA,
            )
            assert anchor.anchor_block_hash == block_hash
            ticket = await session.scalar(
                select(ValidatorTicket).where(
                    ValidatorTicket.agent_id == champion,
                    ValidatorTicket.validator_hotkey == _VALIDATOR_HOTKEY,
                )
            )
        assert ticket is not None
        assert ticket.seed == bound_family[0]
        assert ticket.seed_block == 100 + CRN_ANCHOR_BLOCK_DELTA
        assert ticket.seed_block_hash == block_hash

    async def test_paused_validator_gets_no_new_continual_retest(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        champion, *_ = await _seed_top5_emission_set(session_maker)
        async with session_maker() as session, session.begin():
            session.add(
                ValidatorSlotSettingsRevision(
                    parent_revision=0,
                    scope="*",
                    settings={
                        "max_concurrent_slots": 2,
                        "disk_percent_ceiling": 90,
                        "memory_percent_ceiling": 90,
                        "cpu_percent_ceiling": 0,
                        "resource_block_percent_ceiling": 95,
                        "paused_validator_hotkeys": [_VALIDATOR_HOTKEY],
                    },
                    checksum="9" * 64,
                    reason="drain continual retests for this validator",
                    actor="backroom:test",
                )
            )
        app.state.session_maker = session_maker
        app.state.validator_slot_settings.invalidate()
        _install_db(app, session_maker)
        _install_chain_with_block(app, block_number=1)

        response = await client.post(
            "/api/v1/validator/top5-confirmation-job",
            headers=_AUTH_HEADER,
            json=_top5_job_payload(champion, champion),
        )

        assert response.status_code == 204, response.text
        async with session_maker() as session:
            assert (
                await session.scalar(
                    select(func.count())
                    .select_from(ValidatorTicket)
                    .where(
                        ValidatorTicket.validator_hotkey == _VALIDATOR_HOTKEY,
                        ValidatorTicket.purpose == TicketPurpose.CONTINUAL_RETEST,
                    )
                )
                == 0
            )

    async def test_distributes_concurrent_claims_across_least_covered_members(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        agent_ids = await _seed_top5_emission_set(session_maker)
        champion, second, third = agent_ids[:3]
        _install_db(app, session_maker)
        _install_chain_with_block(app, block_number=1)

        first = await client.post(
            "/api/v1/validator/top5-confirmation-job",
            headers=_top5_auth_header(_KEYPAIRS[0]),
            json=_top5_job_payload(champion, champion, keypair=_KEYPAIRS[0]),
        )
        assert first.status_code == 200, first.text

        repeated_champion = await client.post(
            "/api/v1/validator/top5-confirmation-job",
            headers=_top5_auth_header(_KEYPAIRS[1]),
            json=_top5_job_payload(champion, champion, keypair=_KEYPAIRS[1]),
        )
        assert repeated_champion.status_code == 409
        assert "less confirmation coverage" in repeated_champion.json()["message"]

        second_claim = await client.post(
            "/api/v1/validator/top5-confirmation-job",
            headers=_top5_auth_header(_KEYPAIRS[1]),
            json=_top5_job_payload(champion, second, keypair=_KEYPAIRS[1]),
        )
        assert second_claim.status_code == 200, second_claim.text

        repeated_second = await client.post(
            "/api/v1/validator/top5-confirmation-job",
            headers=_top5_auth_header(_KEYPAIRS[2]),
            json=_top5_job_payload(champion, second, keypair=_KEYPAIRS[2]),
        )
        assert repeated_second.status_code == 409
        assert "less confirmation coverage" in repeated_second.json()["message"]

        third_claim = await client.post(
            "/api/v1/validator/top5-confirmation-job",
            headers=_top5_auth_header(_KEYPAIRS[2]),
            json=_top5_job_payload(champion, third, keypair=_KEYPAIRS[2]),
        )
        assert third_claim.status_code == 200, third_claim.text

    async def test_confirmation_retry_cooldown_defers_then_releases_member(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        champion, *_ = await _seed_top5_emission_set(session_maker)
        now = datetime.now(UTC)
        async with session_maker() as session, session.begin():
            session.add(
                ValidatorTicket(
                    agent_id=champion,
                    bench_version=_BENCH_VERSION,
                    validator_hotkey=_VALIDATOR_HOTKEY,
                    status=TicketStatus.EXPIRED,
                    purpose=TicketPurpose.CONTINUAL_RETEST,
                    purpose_revision=1,
                    issued_at=now - timedelta(hours=1),
                    deadline=now - timedelta(minutes=30),
                    retry_after=now + timedelta(minutes=30),
                )
            )
        _install_db(app, session_maker)
        _install_chain_with_block(app, block_number=1)

        deferred = await client.post(
            "/api/v1/validator/top5-confirmation-job",
            headers=_AUTH_HEADER,
            json=_top5_job_payload(champion, champion),
        )
        assert deferred.status_code == 409

        async with session_maker() as session, session.begin():
            ticket = await session.get(
                ValidatorTicket,
                (champion, _BENCH_VERSION, _VALIDATOR_HOTKEY),
            )
            assert ticket is not None
            ticket.retry_after = datetime.now(UTC) - timedelta(seconds=1)

        released = await client.post(
            "/api/v1/validator/top5-confirmation-job",
            headers=_AUTH_HEADER,
            json=_top5_job_payload(champion, champion),
        )
        assert released.status_code == 200, released.text

    async def _arm_idle_retest_lane(
        self,
        app: FastAPI,
        session_maker: async_sessionmaker[AsyncSession],
        champion: UUID,
        *,
        capacity: dict[str, object] | None,
    ) -> None:
        """Open every retest gate and publish ``capacity`` for the validator."""
        async with session_maker() as session, session.begin():
            champion_row = await session.get(Agent, champion)
            assert champion_row is not None
            champion_row.dataset_seed_block = 1
            session.add(
                ContinualRetestSettingsRevision(
                    parent_revision=0,
                    scope="*",
                    settings={
                        "aggregate_mode": "fleet_ready",
                        "idle_retests_enabled": True,
                    },
                    checksum="b" * 64,
                    reason="idle retests claim spare slots",
                    actor="operator@example.com",
                )
            )
            heartbeat = await session.get(ValidatorHeartbeat, _VALIDATOR_HOTKEY)
            assert heartbeat is not None
            heartbeat.benchmark_capacity = capacity
        _install_db(app, session_maker)
        app.state.session_maker = session_maker
        app.state.continual_retest_settings.invalidate()
        _install_chain_with_block(app, block_number=361)
        app.state.config = replace(app.state.config, top5_backoff_base=2)

    async def test_one_validator_fills_two_slots_with_distinct_members(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        """A lease for member A must not veto member B on a free slot."""
        agent_ids = await _seed_top5_emission_set(session_maker)
        champion, first_member, second_member = agent_ids[:3]
        await self._arm_idle_retest_lane(
            app,
            session_maker,
            champion,
            capacity={
                "configured_slots": 4,
                "healthy_slots": ["slot-0", "slot-1", "slot-2", "slot-3"],
                "admission": "accepting",
                "active": [],
            },
        )

        first = await client.post(
            "/api/v1/validator/top5-confirmation-job",
            headers=_AUTH_HEADER,
            json=_top5_job_payload(champion, first_member),
        )
        second = await client.post(
            "/api/v1/validator/top5-confirmation-job",
            headers=_AUTH_HEADER,
            json=_top5_job_payload(champion, second_member),
        )

        assert first.status_code == 200, first.text
        assert second.status_code == 200, second.text
        assert {first.json()["slot_id"], second.json()["slot_id"]} == {
            "slot-0",
            "slot-1",
        }

    @pytest.mark.parametrize(
        "purpose",
        [
            TicketPurpose.CANONICAL_QUORUM,
        ],
    )
    async def test_rejects_nonconfirmation_ticket_purpose(
        self,
        purpose: TicketPurpose,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        from ditto.api_server.crn import champion_anchored_seeds

        agent_ids = await _seed_top5_emission_set(session_maker)
        champion, member = agent_ids[0], agent_ids[1]
        deadline = datetime.now(UTC) + timedelta(minutes=30)
        await _seed_ticket(
            session_maker,
            member,
            deadline=deadline,
            purpose=purpose,
        )
        _install_db(app, session_maker)
        _install_chain_with_block(app, block_number=0)
        seeds = list(
            champion_anchored_seeds(champion, version=_BENCH_VERSION, max_seeds=16)[:2]
        )

        response = await client.post(
            f"/api/v1/validator/agent/{member}/top5-confirmation-score",
            json=_top5_score_payload(
                member,
                deadline=deadline,
                seeds=seeds,
                composites=[0.81, 0.83],
            ),
        )

        assert response.status_code == 409
        assert "not authorized for continual retesting" in response.text

    async def test_accepts_grandfathered_inflight_confirmation_lease(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        from ditto.api_server.crn import champion_anchored_seeds

        agent_ids = await _seed_top5_emission_set(session_maker)
        # This lease was valid when issued, but the member has since fallen out
        # of the current five. Deployment must not strand already-running old
        # multi-seed work; its live signed ticket remains the authorization.
        champion, member = agent_ids[0], agent_ids[5]
        deadline = datetime.now(UTC) + timedelta(minutes=30)
        await _seed_ticket(
            session_maker,
            member,
            deadline=deadline,
            purpose=TicketPurpose.LEGACY_UNCLASSIFIED,
            purpose_revision=0,
            legacy_completion_allowed=True,
        )
        _install_db(app, session_maker)
        _install_chain_with_block(app, block_number=0)
        seeds = list(
            champion_anchored_seeds(champion, version=_BENCH_VERSION, max_seeds=16)[:2]
        )

        response = await client.post(
            f"/api/v1/validator/agent/{member}/top5-confirmation-score",
            json=_top5_score_payload(
                member,
                deadline=deadline,
                seeds=seeds,
                composites=[0.81, 0.83],
            ),
        )

        assert response.status_code == 200, response.text
        async with session_maker() as session:
            ticket = await session.get(
                ValidatorTicket, (member, _BENCH_VERSION, _VALIDATOR_HOTKEY)
            )
        assert ticket is not None
        assert ticket.purpose == TicketPurpose.CONTINUAL_RETEST
        assert ticket.purpose_revision == 1
        assert ticket.legacy_completion_allowed is False

    async def test_refuses_a_payout_receipt_it_would_not_store(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        """#2661: a payout receipt belongs to the canonical /score submission.

        This route neither verifies nor stores one, so a confirmation carrying
        one is refused before any write instead of silently dropping it; the
        same confirmation without it is accepted.
        """
        from ditto.api_server.crn import champion_anchored_seeds

        agent_ids = await _seed_top5_emission_set(session_maker)
        champion, member = agent_ids[0], agent_ids[5]
        deadline = datetime.now(UTC) + timedelta(minutes=30)
        await _seed_ticket(
            session_maker,
            member,
            deadline=deadline,
            purpose=TicketPurpose.LEGACY_UNCLASSIFIED,
            purpose_revision=0,
            legacy_completion_allowed=True,
        )
        _install_db(app, session_maker)
        _install_chain_with_block(app, block_number=0)
        seeds = list(
            champion_anchored_seeds(champion, version=_BENCH_VERSION, max_seeds=16)[:2]
        )
        url = f"/api/v1/validator/agent/{member}/top5-confirmation-score"
        payload = _top5_score_payload(
            member, deadline=deadline, seeds=seeds, composites=[0.81, 0.83]
        )

        refused = await client.post(
            url, json={**payload, "payout_signature": "ab" * 64}
        )
        assert refused.status_code == 422, refused.text
        assert "payout receipt" in refused.text
        async with session_maker() as session:
            ticket = await session.get(
                ValidatorTicket, (member, _BENCH_VERSION, _VALIDATOR_HOTKEY)
            )
        assert ticket is not None
        assert ticket.purpose == TicketPurpose.LEGACY_UNCLASSIFIED

        accepted = await client.post(url, json=payload)
        assert accepted.status_code == 200, accepted.text

    async def test_widened_cohort_admits_ranked_agents_below_the_emission_set(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        """Top-10 is one operator revision, not a redeploy."""
        from ditto.api_server.crn import champion_anchored_seeds

        agent_ids = await _seed_ranked_pool(session_maker, size=10)
        champion, sixth = agent_ids[0], agent_ids[5]
        wave_seed = champion_anchored_seeds(
            champion, version=_BENCH_VERSION, max_seeds=16
        )[0]
        # Every emission-set member but the champion already holds this seed;
        # the champion is leased below. Nothing in the top five is left waiting,
        # so the extended cohort is what the spare slot is for.
        await _seed_confirmation_wave(session_maker, agent_ids[1:5], seed=wave_seed)
        await _set_retest_cohort_size(session_maker, 10)
        _install_db(app, session_maker)
        app.state.session_maker = session_maker
        app.state.continual_retest_settings.invalidate()
        _install_chain_with_block(app, block_number=1)

        champion_claim = await client.post(
            "/api/v1/validator/top5-confirmation-job",
            headers=_top5_auth_header(_KEYPAIRS[0]),
            json=_top5_job_payload(champion, champion, keypair=_KEYPAIRS[0]),
        )
        assert champion_claim.status_code == 200, champion_claim.text

        extended = await client.post(
            "/api/v1/validator/top5-confirmation-job",
            headers=_top5_auth_header(_KEYPAIRS[1]),
            json=_top5_job_payload(champion, sixth, keypair=_KEYPAIRS[1]),
        )

        assert extended.status_code == 200, extended.text
        async with session_maker() as session:
            ticket = await session.get(
                ValidatorTicket, (sixth, _BENCH_VERSION, _KEYPAIRS[1].ss58_address)
            )
        assert ticket is not None
        assert ticket.purpose == TicketPurpose.CONTINUAL_RETEST

    @pytest.mark.parametrize("bench_version", [14])
    async def test_stronger_same_owner_generation_can_catch_up_outside_raw_top_five(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
        bench_version: int,
    ) -> None:
        """A retested incumbent must not strand its better canonical successor.

        The incumbent is outside the canonical top five but inside the official
        top five after shared-seed scoring. Its newer generation is also outside
        the canonical top five, so neither existing cohort admission path sees
        it. It can earn the same evidence without taking a second owner slot.
        """
        from ditto.api_server.continual_retest_settings import settings_from_row
        from ditto.api_server.crn import champion_anchored_seeds
        from ditto.api_server.endpoints.validator import _current_retest_cohort
        from ditto.db.queries.continual_retest_settings import (
            latest_continual_retest_settings_revision,
        )

        pool = await _seed_top5_emission_set(
            session_maker,
            bench_version=bench_version,
            composites=[0.90, 0.88, 0.86, 0.84, 0.82, 0.48],
        )
        if bench_version >= 13:
            # The fixture's v7 calibration requires v7 in the advertised
            # support list even when the active scoring era is v13.
            for keypair in _KEYPAIRS:
                capabilities = _scorer_capable_capabilities(
                    now=datetime.now(UTC),
                    versions=(7, 13, 14) if bench_version == 14 else (7, bench_version),
                )
                scorer = capabilities["scorer_benchmarks"]
                assert isinstance(scorer, dict)
                scorer["deterministic_v13_datasets"] = True
                if bench_version == 14:
                    keys = ["BENCH_VERSION"]
                    material = (
                        "scored-runtime-env-v1\n14\n"
                        + str(scorer["source_revision"])
                        + "\n"
                        + "\n".join(keys)
                    )
                    scorer["v14_scored_runtime_env"] = {
                        "bench_version": 14,
                        "scope": "scorer-injected-env-only",
                        "source_revision": scorer["source_revision"],
                        "injected_keys": keys,
                        "sha256": hashlib.sha256(material.encode()).hexdigest(),
                    }
                await _seed_validator_heartbeat(
                    session_maker,
                    keypair=keypair,
                    protocol_version=13,
                    capabilities=capabilities,
                    stack=_V7_STACK,
                )
        champion, *_, incumbent = pool
        seeds = champion_anchored_seeds(champion, version=bench_version, max_seeds=16)[
            :15
        ]
        async with session_maker() as session, session.begin():
            incumbent_row = await session.get(Agent, incumbent)
            assert incumbent_row is not None
            owner_hotkey = incumbent_row.miner_hotkey
            for agent_id in pool:
                for seed in seeds:
                    session.add(
                        ConfirmationScore(
                            agent_id=agent_id,
                            validator_hotkey=_VALIDATOR_HOTKEY,
                            bench_version=bench_version,
                            seed=seed,
                            composite=0.99 if agent_id == incumbent else 0.20,
                            run_id=f"owner-catchup-{agent_id}-{seed}",
                            signature=None,
                        )
                    )
        challenger = await _seed_agent(
            session_maker,
            status=AgentStatus.SCORED,
            name="same-owner-v11",
            miner_hotkey=owner_hotkey,
            sha256="ab" * 32,
            created_at=datetime.now(UTC),
        )
        weaker_sibling = await _seed_agent(
            session_maker,
            status=AgentStatus.SCORED,
            name="same-owner-v12-lower-canonical",
            miner_hotkey=owner_hotkey,
            sha256="ac" * 32,
            created_at=datetime.now(UTC) + timedelta(seconds=1),
        )
        async with session_maker() as session, session.begin():
            for candidate, composite in ((challenger, 0.54), (weaker_sibling, 0.52)):
                for index, keypair in enumerate(_KEYPAIRS):
                    session.add(
                        Score(
                            agent_id=candidate,
                            bench_version=bench_version,
                            validator_hotkey=keypair.ss58_address,
                            run_id=f"challenger-{candidate}-{index}",
                            signature=None,
                            seed=index,
                            composite=composite,
                            tool_mean=composite,
                            memory_mean=composite,
                            median_ms=100,
                            n=114,
                            details={"bench_version": bench_version},
                            generated_at=datetime.now(UTC),
                        )
                    )
        await _set_retest_cohort_size(session_maker, 5, idle_retests_enabled=False)
        _install_db(app, session_maker)
        app.state.session_maker = session_maker
        app.state.continual_retest_settings.invalidate()
        _install_chain_with_block(app, block_number=1)

        async with session_maker() as session:
            settings = settings_from_row(
                await latest_continual_retest_settings_revision(session)
            )
            emission, wave_members, cohort, challengers = await _current_retest_cohort(
                session, canonical_version=bench_version, settings=settings
            )
        assert incumbent in {entry.agent_id for entry in emission}
        assert challenger not in {entry.agent_id for entry in emission}
        assert challenger not in {entry.agent_id for entry in wave_members}
        assert challenger in {entry.agent_id for entry in cohort}
        assert weaker_sibling not in {entry.agent_id for entry in cohort}
        assert challengers == {challenger}
        assert len(emission) == 5

        async with session_maker() as session:
            heartbeat = await session.get(ValidatorHeartbeat, _VALIDATOR_HOTKEY)
            assert heartbeat is not None
            assert heartbeat.protocol_version >= 13
            assert heartbeat.capabilities is not None
            assert heartbeat.capabilities.get("ticket_inference") is True

        response = await client.post(
            "/api/v1/validator/top5-confirmation-job",
            headers=_AUTH_HEADER,
            json=_top5_job_payload(champion, challenger),
        )
        assert response.status_code == 200, response.text
        assert response.json()["agent_id"] == str(challenger)
        first_seed = response.json()["confirmation_datasets"][0]["seed"]
        assert first_seed in seeds

        # The validator cannot spend another slot while its lease is live.
        # Ordinary v2 polling on a different validator still finds this
        # challenger without an explicit member request.
        repeated = await client.post(
            "/api/v1/validator/top5-confirmation-job",
            headers=_AUTH_HEADER,
            json=_top5_job_payload(champion, challenger),
        )
        assert repeated.status_code == 409, repeated.text
        assert "no idle slot" in repeated.json()["message"]

        auto = await client.post(
            "/api/v1/validator/top5-confirmation-job",
            headers=_top5_auth_header(_KEYPAIRS[1]),
            json=_auto_top5_job_payload("slot-0", keypair=_KEYPAIRS[1]),
        )
        assert auto.status_code == 200, auto.text
        assert auto.json()["agent_id"] == str(challenger)
        assert auto.json()["confirmation_datasets"][0]["seed"] in seeds
        assert auto.json()["confirmation_datasets"][0]["seed"] != first_seed

        # Once the same anchored seeds are present, the official comparison may
        # choose the successor. Admission itself did not promote it early.
        async with session_maker() as session, session.begin():
            for seed in seeds:
                session.add(
                    ConfirmationScore(
                        agent_id=challenger,
                        validator_hotkey=_VALIDATOR_HOTKEY,
                        bench_version=bench_version,
                        seed=seed,
                        composite=0.99,
                        run_id=f"challenger-catchup-{seed}",
                        signature=None,
                    )
                )
        async with session_maker() as session:
            (
                emission_after,
                wave_after,
                _cohort_after,
                _challengers_after,
            ) = await _current_retest_cohort(
                session, canonical_version=bench_version, settings=settings
            )
        assert challenger in {entry.agent_id for entry in emission_after}
        assert incumbent not in {entry.agent_id for entry in emission_after}
        assert {entry.agent_id for entry in wave_after} == {
            entry.agent_id for entry in wave_members
        }
        assert len(emission_after) == 5


def _scorer_capable_capabilities(
    *,
    now: datetime,
    versions: Sequence[int] = (_BENCH_VERSION, _BENCH_VERSION + 1),
) -> dict[str, object]:
    """Capabilities that satisfy ``heartbeat_supports_version`` for ``versions``.

    This used to advertise ``[2, 3]`` and nothing else, because below v7 the
    version list was the whole story. It is not any more:
    ``verified_scorer_for_version`` additionally demands ticket inference, the
    signed score quorum and a v7 calibration manifest before it will call a
    scorer capable of v7 or later. Renumbering the list alone would have
    produced a fixture that reads as capable and is silently refused, which
    shows up as an unexplained 409 rather than as a capability problem.
    """
    return {
        **_V7_CAPABILITIES,
        "ticket_inference": True,
        "signed_score_quorum": True,
        # v13+ work also requires the Platform-issued sandbox memory cap.
        "sandbox_memory_limit": True,
        "scorer_benchmarks": {
            "status": "fresh_verified",
            "supported_bench_versions": list(versions),
            "observed_at": int(now.timestamp()),
            "software_version": "1.2.2",
            "source_revision": "2" * 40,
            "v7_calibration": {
                "manifest_sha256": _V7_CALIBRATION_MANIFEST,
                "supported_routes": [
                    {
                        "provider": "openrouter",
                        "profile_revision": _V7_ROUTE_PROFILE,
                        "model": "openai/gpt-oss-20b",
                    }
                ],
            },
        },
    }


async def _seed_top5_rollout_standdown_fixture(
    maker: async_sessionmaker[AsyncSession],
    *,
    rollout_status: str | None = "collecting",
    desired_version_capable: bool = True,
    settings: dict[str, object] | None = None,
) -> tuple[UUID, UUID]:
    """A due top-five cohort plus an optional rollout off the current era.

    The open shapes are a rollout from the canonical version to the next one,
    which is what the stand-down is about. ``"activated"`` is different in kind
    and no longer needs a row of its own: the activation that put the fleet on
    the canonical version is already on record from ``_seed_top5_emission_set``,
    and it is the only activated transition the ledger can hold, since
    ``benchmark_rollouts_transition_idx`` is unique on (from, desired).
    """
    agent_ids = await _seed_top5_emission_set(maker, seed_heartbeats=False)
    now = datetime.now(UTC)
    capabilities = (
        _scorer_capable_capabilities(now=now)
        if desired_version_capable
        # A validator that cannot serve the desired version can never take
        # cohort work, so the rollout is not competing with it at all. It must
        # still be able to serve the CANONICAL version, or the lane refuses it
        # on capability (428) before the stand-down question is reached -- a
        # distinction that did not exist while the canonical era was v2.
        else _scorer_capable_capabilities(now=now, versions=(_BENCH_VERSION,))
    )
    for keypair in _KEYPAIRS:
        await _seed_validator_heartbeat(
            maker,
            keypair=keypair,
            protocol_version=13,
            capabilities=capabilities,
            stack=_V7_STACK,
        )
    async with maker() as session, session.begin():
        champion_row = await session.get(Agent, agent_ids[0])
        assert champion_row is not None
        champion_row.dataset_seed_block = 1
        # "activated" is already on record (see the docstring), so only the
        # open shapes add a row.
        if rollout_status is not None and rollout_status != "activated":
            session.add(
                BenchmarkRollout(
                    rollout_id=uuid4(),
                    from_version=_BENCH_VERSION,
                    desired_version=_BENCH_VERSION + 1,
                    status=rollout_status,
                    cohort_size=5,
                    created_at=now - timedelta(hours=1),
                    activated_at=(now if rollout_status == "activated" else None),
                )
            )
        if settings is not None:
            session.add(
                ContinualRetestSettingsRevision(
                    parent_revision=0,
                    scope="*",
                    settings=settings,
                    checksum="b" * 64,
                    reason="operator override for rollout stand-down policy",
                    actor="operator@example.com",
                )
            )
    return agent_ids[0], agent_ids[1]


class TestTop5RolloutStanddown:
    """Continual retests yield scarce validator slots to an open rollout."""

    @pytest.fixture(autouse=True)
    async def _v7_lane(
        self, app: FastAPI, session_maker: async_sessionmaker[AsyncSession]
    ) -> None:
        """Everything the lane needs once the era it retests is v7.

        The emission sets below used to sit on v2, where a confirmation claim
        needed no dataset generator and no inference grant at all. Neither is
        optional now: ``top5-confirmation-job`` pins a dataset per seed and
        refuses (503) any lease it cannot attach a grant to. Wiring both here
        keeps every test in the class about what it was about -- claims,
        cohorts, bands, waves -- instead of about v7 plumbing.
        """
        _install_dataset_generator(app)
        await _install_ticket_inference(app, session_maker)

    @staticmethod
    def _install(app: FastAPI, session_maker: async_sessionmaker[AsyncSession]) -> None:
        _install_db(app, session_maker)
        app.state.session_maker = session_maker
        app.state.continual_retest_settings.invalidate()
        _install_chain_with_block(app, block_number=0)

    async def test_validator_that_cannot_serve_the_rollout_keeps_retesting(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        """Yield only the capacity the rollout can actually consume."""
        champion, member = await _seed_top5_rollout_standdown_fixture(
            session_maker, desired_version_capable=False
        )
        self._install(app, session_maker)

        response = await client.post(
            "/api/v1/validator/top5-confirmation-job",
            headers=_AUTH_HEADER,
            json=_top5_job_payload(champion, member),
        )

        assert response.status_code == 200, response.text
        assert response.json()["agent_id"] == str(member)

    async def test_in_flight_wave_still_reports_during_a_rollout(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        """The stand-down gates issuance only; leased waves finish intact."""
        from ditto.api_server.crn import champion_anchored_seeds

        champion, member = await _seed_top5_rollout_standdown_fixture(
            session_maker, rollout_status=None
        )
        self._install(app, session_maker)
        leased = await client.post(
            "/api/v1/validator/top5-confirmation-job",
            headers=_AUTH_HEADER,
            json=_top5_job_payload(champion, member),
        )
        assert leased.status_code == 200, leased.text
        deadline = datetime.fromisoformat(leased.json()["deadline"])
        # The lease pins its own seed above v2, and the report has to name that
        # one; taking it from the job response keeps this test about the
        # stand-down rather than about seed derivation.
        seeds = [pin["seed"] for pin in leased.json()["confirmation_datasets"]]
        assert seeds == list(
            champion_anchored_seeds(champion, version=_BENCH_VERSION, max_seeds=16)[:1]
        )
        async with session_maker() as session, session.begin():
            session.add(
                BenchmarkRollout(
                    rollout_id=uuid4(),
                    from_version=_BENCH_VERSION,
                    desired_version=_BENCH_VERSION + 1,
                    status="collecting",
                    cohort_size=5,
                    created_at=datetime.now(UTC),
                )
            )

        reported = await client.post(
            f"/api/v1/validator/agent/{member}/top5-confirmation-score",
            json=_top5_score_payload(
                member,
                deadline=deadline,
                seeds=seeds,
                composites=[0.81],
            ),
        )

        assert reported.status_code == 200, reported.text


async def _seed_catchup_board(
    app: FastAPI,
    maker: async_sessionmaker[AsyncSession],
    *,
    settled_depth: int = 4,
    newcomer_composite: float = 0.87,
    pool_composites: Sequence[float] = (0.90, 0.88, 0.86, 0.84, 0.82),
    extra_keypairs: Sequence[bittensor.Keypair] = (),
    benchmark_capacity: dict[str, object] | None = None,
    bench_version: int = _BENCH_VERSION,
) -> tuple[UUID, UUID, list[int]]:
    """Reproduce today's incident: a promotion into a settled emission set.

    Five members share ``settled_depth`` completed waves, then a freshly
    finalized agent lands in the top five at seed depth zero and gates the
    intersection for everyone. Returns ``(champion, newcomer, settled_seeds)``.

    Runs on benchmark v3 because that is the first version where the platform
    pins a dataset -- and therefore a ``seed`` -- onto the retest ticket. At v2
    every retest lease is a seedless legacy bundle, so nothing here about which
    seed a validator holds would be observable.
    """
    from ditto.api_server.crn import champion_anchored_seeds

    keypairs = (*_KEYPAIRS, *extra_keypairs)
    agent_ids = await _seed_top5_emission_set(
        maker,
        bench_version=bench_version,
        composites=list(pool_composites),
        seed_heartbeats=False,
    )
    now = datetime.now(UTC)
    for keypair in keypairs:
        await _seed_validator_heartbeat(
            maker,
            keypair=keypair,
            protocol_version=13,
            capabilities=_scorer_capable_capabilities(now=now),
            stack=_V7_STACK,
            benchmark_capacity=benchmark_capacity,
        )
    champion = agent_ids[0]
    settled_seeds = champion_anchored_seeds(
        champion, version=bench_version, max_seeds=16
    )[:settled_depth]
    newcomer = await _seed_agent(
        maker,
        status=AgentStatus.SCORED,
        name="promoted-newcomer",
        miner_hotkey="5PromotedNewcomer",
        sha256="ee" * 32,
        created_at=now,
    )
    async with maker() as session, session.begin():
        champion_row = await session.get(Agent, champion)
        assert champion_row is not None
        champion_row.dataset_seed_block = 1
        for index, keypair in enumerate(_KEYPAIRS):
            session.add(
                Score(
                    agent_id=newcomer,
                    bench_version=bench_version,
                    validator_hotkey=keypair.ss58_address,
                    run_id=f"newcomer-{index}",
                    signature=None,
                    seed=index,
                    composite=newcomer_composite,
                    tool_mean=newcomer_composite,
                    memory_mean=newcomer_composite,
                    median_ms=100,
                    n=114,
                    details={
                        "bench_version": bench_version,
                        "composite_stderr": 0.03,
                    },
                    generated_at=now,
                )
            )
        # Each settled member's wave composite equals its own quorum median, so
        # folding the waves in leaves the ranking exactly where it was. Any
        # other value would re-rank the pool and change which agents the test
        # is talking about.
        await append_confirmation_scores(
            session,
            rows=[
                ConfirmationSeedScore(
                    agent_id,
                    _VALIDATOR_HOTKEY,
                    seed,
                    composite,
                    f"settled-{agent_id}-{seed}",
                    None,
                )
                for agent_id, composite in zip(
                    agent_ids[:5], pool_composites[:5], strict=True
                )
                for seed in settled_seeds
            ],
            bench_version=bench_version,
            created_at=now,
        )
    _install_db(app, maker)
    app.state.session_maker = maker
    app.state.continual_retest_settings.invalidate()
    _install_chain_with_block(app, block_number=1, extra_keypairs=tuple(extra_keypairs))
    generator = MagicMock(run_size="full")
    generator.generate = AsyncMock(
        side_effect=lambda seed, *, bench_version: hashlib.sha256(
            f"{bench_version}:{seed}".encode()
        ).hexdigest()
    )
    app.dependency_overrides[get_dataset_generator] = lambda: generator
    return champion, newcomer, settled_seeds


async def _leased_retest_seeds(
    maker: async_sessionmaker[AsyncSession], agent_id: UUID
) -> dict[str, int | None]:
    """``{validator_hotkey: leased seed}`` for one agent's open retest leases."""
    async with maker() as session:
        rows = await session.execute(
            select(ValidatorTicket.validator_hotkey, ValidatorTicket.seed).where(
                ValidatorTicket.agent_id == agent_id,
                ValidatorTicket.bench_version == _BENCH_VERSION,
                ValidatorTicket.purpose == TicketPurpose.CONTINUAL_RETEST,
                ValidatorTicket.status == TicketStatus.ISSUED,
            )
        )
        return dict(rows.all())  # type: ignore[arg-type]


class TestTop5CatchUpConvergence:
    """A member promoted at depth zero converges in one round, not N.

    ``ConfirmationScore`` is append-only and a completed wave is recomputed at
    read time by intersecting the CURRENT emission set's seed sets. A promotion
    therefore arrives at depth zero and gates that intersection for everyone.
    ditto-platform#489 stopped it from discarding accumulated evidence on the
    read side; these tests cover the write side -- making the newcomer's whole
    coverage gap claimable at once so the degraded window is brief.
    """

    @pytest.fixture(autouse=True)
    async def _v7_lane(
        self, app: FastAPI, session_maker: async_sessionmaker[AsyncSession]
    ) -> None:
        """Everything the lane needs once the era it retests is v7.

        The emission sets below used to sit on v2, where a confirmation claim
        needed no dataset generator and no inference grant at all. Neither is
        optional now: ``top5-confirmation-job`` pins a dataset per seed and
        refuses (503) any lease it cannot attach a grant to. Wiring both here
        keeps every test in the class about what it was about -- claims,
        cohorts, bands, waves -- instead of about v7 plumbing.
        """
        _install_dataset_generator(app)
        await _install_ticket_inference(app, session_maker)

    async def test_tempo_window_holds_fresh_growth_but_not_catchup(
        self,
        app: FastAPI,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        """``wave_cadence_tempos``: once a window has opened its seed budget,
        a settled member gets no fresh growth seed until the next window, while
        the promoted newcomer still drains its whole backlog."""
        from uuid import uuid4

        from ditto.api_models.ticket_status import TicketPurpose, TicketStatus
        from ditto.api_server.endpoints.validator import (
            _current_emission_set,
            _top5_confirmation_seed_plan,
        )
        from ditto.api_server.retest_wave_window import current_wave_window
        from ditto.db.models import LedgerEpochSnapshot, ValidatorTicket

        champion, newcomer, settled = await _seed_catchup_board(
            app, session_maker, settled_depth=2
        )
        async with session_maker() as session:
            members = await _current_emission_set(
                session, canonical_version=_BENCH_VERSION
            )
        member_ids = tuple(member.agent_id for member in members)
        settled_member = next(
            agent_id for agent_id in member_ids if agent_id not in (champion, newcomer)
        )
        settled_wave = tuple(
            agent_id for agent_id in member_ids if agent_id != newcomer
        )

        async def plan_for(agent_id: UUID, paced: bool) -> tuple[int, ...]:
            async with session_maker() as session:
                window = (
                    await current_wave_window(
                        session, cadence_tempos=4, seeds_per_window=1
                    )
                    if paced
                    else None
                )
                return await _top5_confirmation_seed_plan(
                    session,
                    champion_agent_id=champion,
                    member_agent_id=agent_id,
                    # The settled wave alone: a depth-zero newcomer in the wave
                    # would hold growth open by itself (strict issuance).
                    wave_member_ids=(
                        member_ids if agent_id == newcomer else settled_wave
                    ),
                    cohort_member_ids=member_ids,
                    canonical_version=_BENCH_VERSION,
                    wave_window=window,
                )

        unpaced = await plan_for(settled_member, paced=False)
        assert len(unpaced) == 1 and unpaced[0] not in settled, (
            "a settled member owes exactly the next fresh growth seed"
        )

        # The window opens after the board's recorded waves, so they belong to
        # earlier windows.
        window_start = datetime.now(UTC)
        async with session_maker() as session, session.begin():
            session.add(
                LedgerEpochSnapshot(
                    snapshot_id=uuid4(),
                    netuid=118,
                    epoch_index=26088,
                    last_epoch_block=26088 * 361,
                    pinned_block=26088 * 361 + 2,
                    pinned_block_hash="0x" + "ab" * 32,
                    pinned_at=window_start,
                    bench_version=_BENCH_VERSION,
                    entries=[],
                    context={},
                    ledger_digest="cd" * 32,
                )
            )
        # Budget not yet spent: the window still opens the fresh seed.
        assert await plan_for(settled_member, paced=True) == unpaced

        # A fresh seed opened inside this window spends the budget of one.
        async with session_maker() as session, session.begin():
            issued = window_start + timedelta(seconds=1)
            session.add(
                ValidatorTicket(
                    agent_id=champion,
                    validator_hotkey="wave-window-validator",
                    slot_id="slot-0",
                    status=TicketStatus.ISSUED,
                    issued_at=issued,
                    deadline=issued + timedelta(hours=2),
                    bench_version=_BENCH_VERSION,
                    attempt_count=1,
                    seed=987_654_321,
                    purpose=TicketPurpose.CONTINUAL_RETEST,
                )
            )
        assert await plan_for(settled_member, paced=True) == ()
        # Catch-up is never paced.
        assert await plan_for(newcomer, paced=True) == tuple(settled)

    async def test_emission_catchup_bypasses_the_growth_cadence(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        """Already-owed coverage drains even when a new wave is not due.

        The reign cadence limits introduction of fresh shared seeds. It must not
        strand a promoted emission member below the already-accepted wave depth:
        that is reconciliation work, and until it lands the fold has less paired
        evidence even while healthy validator slots sit idle.
        """
        champion, newcomer, settled = await _seed_catchup_board(app, session_maker)
        _install_chain_with_block(app, block_number=361)
        app.state.config = replace(app.state.config, top5_backoff_base=2)

        response = await client.post(
            "/api/v1/validator/top5-confirmation-job",
            headers=_top5_auth_header(_KEYPAIRS[0]),
            json=_top5_job_payload(champion, newcomer, keypair=_KEYPAIRS[0]),
        )

        assert response.status_code == 200, response.text
        assert response.json()["agent_id"] == str(newcomer)
        assert response.json()["confirmation_datasets"][0]["seed"] in settled

    async def test_reconciliation_covers_exactly_the_gap_and_repeats_cleanly(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        """Exactly the missing pairs, nothing else, stable under repetition."""
        from ditto.api_server.endpoints.validator import (
            _claimable_confirmation_seed,
            _current_emission_set,
            _top5_confirmation_seed_plan,
        )

        champion, newcomer, settled = await _seed_catchup_board(app, session_maker)
        async with session_maker() as session:
            member_ids = tuple(
                member.agent_id
                for member in await _current_emission_set(
                    session, canonical_version=_BENCH_VERSION
                )
            )

        # Half the gap already covered: the plan must name the other half only.
        covered, missing = settled[:2], settled[2:]
        async with session_maker() as session, session.begin():
            await append_confirmation_scores(
                session,
                rows=[
                    ConfirmationSeedScore(
                        newcomer, _VALIDATOR_HOTKEY, seed, 0.87, f"partial-{seed}", None
                    )
                    for seed in covered
                ],
                bench_version=_BENCH_VERSION,
                created_at=datetime.now(UTC),
            )

        async def _plan(member: UUID) -> tuple[int, ...]:
            async with session_maker() as session:
                return await _top5_confirmation_seed_plan(
                    session,
                    champion_agent_id=champion,
                    member_agent_id=member,
                    wave_member_ids=member_ids,
                    canonical_version=_BENCH_VERSION,
                )

        assert await _plan(newcomer) == tuple(missing)
        # Idempotent: reading the plan is not what makes work happen, so a
        # repeat invocation must return the identical set.
        assert await _plan(newcomer) == tuple(missing)

        # A member that already holds every settled seed has no backlog, and no
        # growth seed either while the newcomer is holding the wave open.
        settled_member = next(
            agent_id for agent_id in member_ids if agent_id != newcomer
        )
        assert await _plan(settled_member) == ()

        # A lease is not evidence: claiming one seed leaves the plan alone but
        # takes that seed out of circulation for other validators.
        first = await client.post(
            "/api/v1/validator/top5-confirmation-job",
            headers=_top5_auth_header(_KEYPAIRS[0]),
            json=_top5_job_payload(champion, newcomer, keypair=_KEYPAIRS[0]),
        )
        assert first.status_code == 200, first.text
        assert await _plan(newcomer) == tuple(missing)
        assert await _leased_retest_seeds(session_maker, newcomer) == {
            _KEYPAIRS[0].ss58_address: missing[0]
        }

        # A second validator takes the NEXT seed rather than queueing behind the
        # first, and the holder re-polling resumes its own seed instead of
        # opening a second one. (End to end the re-poll is refused one layer
        # further down -- a single-slot validator has no idle slot left while it
        # holds this very lease -- so the idempotency is asserted where it
        # lives.)
        leases = await _leased_retest_seeds(session_maker, newcomer)
        assert (
            _claimable_confirmation_seed(
                seeds=missing,
                leases=leases,
                validator_hotkey=_KEYPAIRS[1].ss58_address,
            )
            == missing[1]
        )
        assert (
            _claimable_confirmation_seed(
                seeds=missing,
                leases=leases,
                validator_hotkey=_KEYPAIRS[0].ss58_address,
            )
            == missing[0]
        )

    async def test_catchup_preempts_extended_cohort_top_up(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        """A behind emission member outranks spare-capacity work below it.

        Preemption is a fact about stored evidence, not a promotion timestamp:
        the privilege exists exactly while a backlog does. A member that leaves
        and re-enters the top five keeps its append-only rows and so cannot
        re-acquire a backlog by oscillating.
        """
        from ditto.api_server.endpoints.validator import (
            _current_emission_set,
            _unserved_catchup_members,
        )

        champion, newcomer, settled = await _seed_catchup_board(
            app,
            session_maker,
            pool_composites=(0.90, 0.88, 0.86, 0.84, 0.82, 0.70),
        )
        await _set_retest_cohort_size(session_maker, 10, idle_retests_enabled=True)
        app.state.continual_retest_settings.invalidate()
        async with session_maker() as session:
            member_ids = {
                member.agent_id
                for member in await _current_emission_set(
                    session, canonical_version=_BENCH_VERSION
                )
            }
            extended = await session.scalars(
                select(Agent.agent_id).where(Agent.name == "top5-5")
            )
        extended_member = extended.one()
        assert extended_member not in member_ids

        # The newcomer takes one backlog seed. Before this change that emptied
        # the waiting set -- it was the only member wanting the open wave seed --
        # and the next validator spent its slot on rank six while fifteen
        # backlog seeds sat unclaimed.
        held = await client.post(
            "/api/v1/validator/top5-confirmation-job",
            headers=_top5_auth_header(_KEYPAIRS[0]),
            json=_top5_job_payload(champion, newcomer, keypair=_KEYPAIRS[0]),
        )
        assert held.status_code == 200, held.text

        # Rank six has no confirmation rows at all, so it genuinely wants work.
        # It is refused while the newcomer's backlog is still unserved.
        preempted = await client.post(
            "/api/v1/validator/top5-confirmation-job",
            headers=_top5_auth_header(_KEYPAIRS[1]),
            json=_top5_job_payload(champion, extended_member, keypair=_KEYPAIRS[1]),
        )
        assert preempted.status_code == 409
        assert "less confirmation coverage" in preempted.json()["message"]

        async def _behind() -> frozenset[UUID]:
            async with session_maker() as session:
                return await _unserved_catchup_members(
                    session,
                    champion_agent_id=champion,
                    emission_member_ids=tuple(member_ids),
                    canonical_version=_BENCH_VERSION,
                    now=datetime.now(UTC),
                )

        assert await _behind() == frozenset({newcomer})

        # The privilege is bounded by the backlog, and expires with it. Once the
        # newcomer holds every settled seed it stops preempting anything, and
        # ordinary emission-first ordering is all that is left. There is no
        # promotion timestamp here to re-arm, so a member churning in and out of
        # the top five cannot keep jumping the queue.
        async with session_maker() as session, session.begin():
            await append_confirmation_scores(
                session,
                rows=[
                    ConfirmationSeedScore(
                        newcomer, _VALIDATOR_HOTKEY, seed, 0.87, f"caught-{seed}", None
                    )
                    for seed in settled
                ],
                bench_version=_BENCH_VERSION,
                created_at=datetime.now(UTC),
            )

        assert await _behind() == frozenset()

    async def test_catchup_never_takes_a_slot_from_ordinary_scoring(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        """Preemption reorders the retest lane and nothing else.

        Retests are the idle-time consumer: a validator asks ``/job`` for
        ordinary work first and claims a retest only when that returns nothing.
        The strongest thing catch-up preemption can do to any claim is turn one
        409 on the *retest* endpoint into a different one -- it has no reach
        into ``request_job`` at all -- so a validator it refuses still gets a
        first-quorum submission the instant it asks for one.
        """
        one_slot: dict[str, object] = {
            "configured_slots": 1,
            "healthy_slots": ["slot-0"],
            "admission": "accepting",
            "active": [],
        }
        champion, newcomer, settled = await _seed_catchup_board(
            app,
            session_maker,
            bench_version=_BENCH_VERSION,
            pool_composites=(0.90, 0.88, 0.86, 0.84, 0.82, 0.70),
            benchmark_capacity=one_slot,
        )
        await _set_retest_cohort_size(session_maker, 10, idle_retests_enabled=True)
        app.state.continual_retest_settings.invalidate()
        async with session_maker() as session:
            extended_member = (
                await session.scalars(
                    select(Agent.agent_id).where(Agent.name == "top5-5")
                )
            ).one()
        # A brand-new submission with no scores at all: exactly the work that
        # must never queue behind catch-up.
        fresh = await _seed_agent(
            session_maker,
            status=AgentStatus.EVALUATING,
            name="fresh-submission",
            miner_hotkey="5FreshSubmission",
            sha256="cd" * 32,
        )
        # One validator is already running the newcomer's first backlog seed,
        # which is precisely the state that used to empty the waiting set and
        # let the next validator spend its slot on rank six.
        await _seed_ticket(
            session_maker,
            newcomer,
            keypair=_KEYPAIRS[0],
            deadline=datetime.now(UTC) + timedelta(hours=1),
            purpose=TicketPurpose.CONTINUAL_RETEST,
            seed=settled[0],
        )

        # Catch-up preempts the extended cohort's top-up claim...
        preempted = await client.post(
            "/api/v1/validator/top5-confirmation-job",
            headers=_top5_auth_header(_KEYPAIRS[1]),
            json=_top5_job_payload(champion, extended_member, keypair=_KEYPAIRS[1]),
        )
        assert preempted.status_code == 409
        assert "less confirmation coverage" in preempted.json()["message"]

        # ...and costs it nothing: the same validator's slot is still free, and
        # ordinary scoring hands it the new submission. This is the starvation
        # property -- catch-up reorders the retest lane, never the queue.
        after_preemption = await client.post(
            "/api/v1/validator/job",
            headers=_top5_auth_header(_KEYPAIRS[1]),
            json=_job_payload(_KEYPAIRS[1], slot_id="slot-0"),
        )
        assert after_preemption.status_code == 200, after_preemption.text
        assert after_preemption.json()["agent_id"] == str(fresh)

        # And the reverse rail still holds: a validator whose only slot is on a
        # canonical lease cannot be handed catch-up work, however badly the
        # newcomer needs it. Catch-up never evicts or double-books queue work.
        denied = await client.post(
            "/api/v1/validator/top5-confirmation-job",
            headers=_top5_auth_header(_KEYPAIRS[1]),
            json=_top5_job_payload(champion, newcomer, keypair=_KEYPAIRS[1]),
        )
        assert denied.status_code == 409
        assert "no idle slot" in denied.json()["message"]

        # A third validator, untouched by any of it, still scores the queue.
        third = await client.post(
            "/api/v1/validator/job",
            headers=_top5_auth_header(_KEYPAIRS[2]),
            json=_job_payload(_KEYPAIRS[2], slot_id="slot-0"),
        )
        assert third.status_code == 200, third.text
        assert third.json()["agent_id"] == str(fresh)
        async with session_maker() as session:
            issued = await session.scalar(
                select(func.count())
                .select_from(ValidatorTicket)
                .where(
                    ValidatorTicket.agent_id == fresh,
                    ValidatorTicket.status == TicketStatus.ISSUED,
                    ValidatorTicket.purpose == TicketPurpose.CANONICAL_QUORUM,
                )
            )
        assert issued == 2, "ordinary quorum scoring must be untouched"


class TestSeasonDuelLane:
    """``retest_mode = season_duel`` (``docs/title-duels.md``, phase A).

    The fixture era is v7; the season-duel gate is lowered onto it so the lane
    runs end to end. Every other dueling predicate keeps its own v16 floor,
    which is exactly what phase A needs: it changes only which seeds lease.
    """

    @pytest.fixture(autouse=True)
    async def _v7_duel_lane(
        self,
        app: FastAPI,
        session_maker: async_sessionmaker[AsyncSession],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        import ditto.api_server.season_duel as season_duel

        monkeypatch.setattr(season_duel, "is_dueling_bench_version", lambda _v: True)
        _install_dataset_generator(app)
        await _install_ticket_inference(app, session_maker)

    async def test_plan_is_the_season_duel_not_the_walk(
        self,
        app: FastAPI,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        """A depth-zero entrant owes the K duel seeds, never the whole walk; a
        member already holding them owes nothing more this season."""
        from ditto.api_server.crn import champion_anchored_seeds
        from ditto.api_server.endpoints.validator import (
            _current_emission_set,
            _top5_confirmation_seed_plan,
        )

        champion, newcomer, settled = await _seed_catchup_board(
            app, session_maker, settled_depth=4
        )
        async with session_maker() as session:
            members = await _current_emission_set(
                session, canonical_version=_BENCH_VERSION
            )
        member_ids = tuple(member.agent_id for member in members)
        settled_member = next(
            agent_id for agent_id in member_ids if agent_id not in (champion, newcomer)
        )

        async def plan_for(agent_id: UUID, duel: int | None) -> tuple[int, ...]:
            async with session_maker() as session:
                return await _top5_confirmation_seed_plan(
                    session,
                    champion_agent_id=champion,
                    member_agent_id=agent_id,
                    wave_member_ids=member_ids,
                    cohort_member_ids=member_ids,
                    canonical_version=_BENCH_VERSION,
                    duel_seed_count=duel,
                )

        duel = tuple(
            champion_anchored_seeds(champion, version=_BENCH_VERSION, max_seeds=3)
        )
        assert await plan_for(newcomer, None) == tuple(settled), "the walk: 4 seeds"
        assert await plan_for(newcomer, 3) == duel, "the duel: exactly K seeds"
        assert await plan_for(settled_member, 3) == ()
        assert await plan_for(champion, 3) == ()

    async def test_a_mid_season_crown_keeps_the_opening_family(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        """The season opened under another king: the board champion now owes
        that family's K seeds (not its own walk), split one per validator off
        the reign-backoff cadence."""
        from ditto.api_server.crn import champion_anchored_seeds
        from ditto.db.models import ConfirmationSeedAnchor
        from ditto.db.queries.confirmation_seed_anchors import NIL_SEASON_KEY

        champion, _newcomer, _settled = await _seed_catchup_board(
            app, session_maker, settled_depth=4
        )
        opener = await _seed_agent(
            session_maker, status=AgentStatus.SCORED, name="opener", sha256="a3" * 32
        )
        async with session_maker() as session, session.begin():
            session.add(
                ConfirmationSeedAnchor(
                    champion_agent_id=opener,
                    bench_version=_BENCH_VERSION,
                    season_key=NIL_SEASON_KEY,
                    ready_block=97,
                    anchor_block=100,
                )
            )
        await _set_retest_cohort_size(session_maker, 5, retest_mode="season_duel")
        app.state.continual_retest_settings.invalidate()
        for keypair in _KEYPAIRS:
            response = await client.post(
                "/api/v1/validator/top5-confirmation-job",
                headers=_top5_auth_header(keypair),
                json=_auto_top5_job_payload("slot-0", keypair=keypair),
            )
            assert response.status_code == 200, response.text
            assert response.json()["agent_id"] == str(champion)
        leased = await _leased_retest_seeds(session_maker, champion)
        assert sorted(seed for seed in leased.values() if seed is not None) == sorted(
            champion_anchored_seeds(opener, version=_BENCH_VERSION, max_seeds=3)
        )


async def test_season_duel_anchor_is_the_season_opener(
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    """A crown change mid-season keeps the family on the opening champion."""
    from ditto.api_server.season_duel import season_duel_anchor_champion
    from ditto.db.models import ConfirmationSeedAnchor
    from ditto.db.queries.confirmation_seed_anchors import NIL_SEASON_KEY

    opener = await _seed_agent(
        session_maker, status=AgentStatus.SCORED, name="opener", sha256="a1" * 32
    )
    usurper = await _seed_agent(
        session_maker, status=AgentStatus.SCORED, name="usurper", sha256="a2" * 32
    )
    async with session_maker() as session:
        assert (
            await season_duel_anchor_champion(
                session, bench_version=_BENCH_VERSION, champion_agent_id=usurper
            )
            == usurper
        ), "no row yet: the current champion opens the season"
    async with session_maker() as session, session.begin():
        for agent_id, block in ((usurper, 200), (opener, 100)):
            session.add(
                ConfirmationSeedAnchor(
                    champion_agent_id=agent_id,
                    bench_version=_BENCH_VERSION,
                    season_key=NIL_SEASON_KEY,
                    ready_block=block - 3,
                    anchor_block=block,
                )
            )
    async with session_maker() as session:
        assert (
            await season_duel_anchor_champion(
                session, bench_version=_BENCH_VERSION, champion_agent_id=usurper
            )
            == opener
        )


def test_season_duel_gate_is_inert_below_the_dueling_floor() -> None:
    from ditto.api_models.continual_retest_settings import ContinualRetestSettings
    from ditto.api_server.season_duel import season_duel_seed_count

    duel = ContinualRetestSettings(retest_mode="season_duel", season_duel_seeds=4)
    assert season_duel_seed_count(duel, bench_version=15) is None
    assert season_duel_seed_count(duel, bench_version=16) == 4
    assert season_duel_seed_count(ContinualRetestSettings(), bench_version=16) is None


def test_season_duel_unserved_counts_only_unleased_owed_seeds() -> None:
    from ditto.api_server.season_duel import season_duel_owed, season_duel_unserved

    a, b, c = uuid4(), uuid4(), uuid4()
    assert season_duel_owed((1, 2, 3), (2, 9)) == (1, 3)
    unserved = season_duel_unserved(
        member_ids=(a, b, c),
        duel_seeds=(1, 2, 3),
        seeds_by_agent={a: (1, 2, 3), b: (1,), c: ()},
        leases={b: {"v1": 2, "v2": 3}, c: {"v1": 1}},
    )
    assert unserved == frozenset({c})


async def test_v30_treasury_capability_is_signed_and_cannot_be_retrofitted(
    app: FastAPI,
    client: httpx.AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    from ditto.tests.api_server.test_treasury_weights import pin

    _install_db(app, session_maker)
    _install_chain(app)
    p = pin()
    treasury = p.fleet[0].model_dump(exclude={"validator_hotkey", "protocol_version"})
    capabilities = {**_quorum_capabilities(), "treasury_weights": treasury}
    common: dict[str, Any] = {
        "protocol_version": 30,
        "capabilities": capabilities,
        "stack": _V7_STACK,
        "stack_health": _V9_STACK_HEALTH,
        "benchmark_capacity": _IDLE_CAPACITY,
        "confirmation_progress": [],
        "updater_status": {
            "enabled": False,
            "state": "not_managed",
            "self_refresh_installed": False,
            "observed_at": int(datetime.now(UTC).timestamp()),
        },
    }
    accepted = await client.post(
        "/api/v1/validator/heartbeat",
        headers=_AUTH_HEADER,
        json=_heartbeat_payload(**common),
    )
    assert accepted.status_code == 200, accepted.text
    async with session_maker() as session:
        row = await session.get(ValidatorHeartbeat, _VALIDATOR_HOTKEY)
        assert row is not None
        assert row.capabilities is not None
        assert row.capabilities["treasury_weights"] == treasury

    for field in ("approved_policy_digest", "collector_policy_digest"):
        tampered = json.loads(json.dumps(_heartbeat_payload(**common)))
        cast(dict[str, Any], tampered["capabilities"])["treasury_weights"][field] = (
            "f" * 64
        )
        refused = await client.post(
            "/api/v1/validator/heartbeat", headers=_AUTH_HEADER, json=tampered
        )
        assert refused.status_code == 401, refused.text
    legacy = _heartbeat_payload(**{**common, "protocol_version": 29})
    refused = await client.post(
        "/api/v1/validator/heartbeat", headers=_AUTH_HEADER, json=legacy
    )
    assert refused.status_code == 422, refused.text
    async with session_maker() as session:
        row = await session.get(ValidatorHeartbeat, _VALIDATOR_HOTKEY)
        assert row is not None
        assert row.protocol_version == 30
        assert row.capabilities is not None
        assert row.capabilities["treasury_weights"] == treasury


async def test_nonce_heartbeat_verifies_on_the_production_protocol(
    app: FastAPI,
    client: httpx.AsyncClient,
    session_maker: async_sessionmaker[AsyncSession],
) -> None:
    """Protocol 38 signs far more fields than v1; the nonce suffix must fit it."""
    _install_db(app, session_maker)
    _install_chain(app)
    now = int(datetime.now(UTC).timestamp())
    common: dict[str, Any] = {
        "protocol_version": 38,
        "capabilities": _quorum_capabilities(),
        "stack": _V7_STACK,
        "stack_health": _V9_STACK_HEALTH,
        "benchmark_capacity": _IDLE_CAPACITY,
        "confirmation_progress": [],
        "updater_status": {
            "enabled": False,
            "state": "not_managed",
            "self_refresh_installed": False,
            "observed_at": now,
        },
        "host_specs": {
            "cpu_count": 8,
            "memory_total_mib": 32000,
            "disk_total_gib": 400,
            "architecture": "x86_64",
        },
    }

    async def post(payload: dict[str, object]) -> httpx.Response:
        return await client.post(
            "/api/v1/validator/heartbeat", headers=_AUTH_HEADER, json=payload
        )

    # A validator that has not upgraded yet still heartbeats without a nonce.
    legacy = await post(_heartbeat_payload(**common, timestamp=now - 2))
    assert legacy.status_code == 200, legacy.text

    signed = _heartbeat_payload(**common, timestamp=now - 1, nonce=uuid4())
    stripped = {k: v for k, v in signed.items() if k != "nonce"}
    assert (await post(stripped)).status_code == 401
    accepted = await post(signed)
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["accepted"] is True
    assert (await post(signed)).status_code == 409


async def _seed_three_slot_round_reserved_validator(
    app: FastAPI,
    session_maker: async_sessionmaker[AsyncSession],
    *,
    now: datetime,
    active_slots: list[dict[str, object]] | None = None,
) -> None:
    """Configure a 3-memory-admitted-slot validator with 1 reserved round slot."""
    capabilities = _scorer_capable_capabilities(now=now, versions=(_BENCH_VERSION,))
    scorer = capabilities["scorer_benchmarks"]
    assert isinstance(scorer, dict)
    scorer["generator_rounds"] = True
    await _seed_validator_heartbeat(
        session_maker,
        protocol_version=32,
        capabilities=capabilities,
        stack=_V7_STACK,
        benchmark_capacity={
            "configured_slots": 8,
            "healthy_slots": ["slot-0", "slot-1", "slot-2"],
            "admission": "accepting",
            "active": active_slots or [],
        },
    )
    gen_settings = GeneratorCompetitionSettings(
        mode="shadow", validator_rounds_enabled=True
    )
    async with session_maker() as session, session.begin():
        session.add(
            ValidatorSlotSettingsRevision(
                parent_revision=0,
                scope="*",
                settings={
                    "max_concurrent_slots": 3,
                    "generator_round_reserved_slots": 1,
                    "disk_percent_ceiling": 90,
                    "memory_percent_ceiling": 90,
                    "cpu_percent_ceiling": 0,
                    "resource_block_percent_ceiling": 95,
                    "paused_validator_hotkeys": [],
                },
                checksum="8" * 64,
                reason="3-slot validator with 1 reserved round slot",
                actor="backroom:test",
            )
        )
        session.add(
            GeneratorCompetitionSettingsRevision(
                parent_revision=0,
                scope="*",
                settings=gen_settings.model_dump(mode="json"),
                checksum=settings_checksum(gen_settings),
                reason="enable generator rounds for stranded retest regression",
                actor="backroom:test",
            )
        )
    app.state.session_maker = session_maker
    app.state.validator_slot_settings.invalidate()
    app.state.generator_round_reservation.invalidate()
    await _install_ticket_inference(app, session_maker)


async def _seed_stranded_admin_replacement_job(
    session_maker: async_sessionmaker[AsyncSession],
    *,
    slot_id: str,
    now: datetime,
    first_reported_at: datetime | None = None,
) -> UUID:
    from ditto.db.queries.audit import EVENT_SCORE_RETEST_REQUESTED, append_audit_entry

    agent_id = await _seed_agent(
        session_maker,
        status=AgentStatus.SCORED,
        name="logan-v44",
        sha256="cc" * 32,
    )
    deadline = now + timedelta(minutes=90)
    async with session_maker() as session, session.begin():
        session.add(
            ValidatorTicket(
                agent_id=agent_id,
                validator_hotkey=_VALIDATOR_HOTKEY,
                bench_version=_BENCH_VERSION,
                slot_id=slot_id,
                status=TicketStatus.ISSUED,
                purpose=TicketPurpose.CANONICAL_QUORUM,
                purpose_revision=2,
                issued_at=now - timedelta(minutes=30),
                deadline=deadline,
                attempt_count=2,
                manual_retry_grants=0,
                infra_retry_grants=0,
                first_reported_at=first_reported_at,
            )
        )
        await append_audit_entry(
            session,
            agent_id=agent_id,
            validator_hotkey=_VALIDATOR_HOTKEY,
            event=EVENT_SCORE_RETEST_REQUESTED,
            payload={
                "request_id": str(uuid4()),
                "actor": "operator",
                "reason": "replace validator score after infra failure",
                "bench_version": _BENCH_VERSION,
                "run_id": "run-orig",
                "replacement_deadline": deadline.isoformat(),
            },
            recorded_at=now - timedelta(minutes=30),
        )
    return agent_id


class TestStrandedScoreReplacementRecovery:
    async def test_slot_0_adopts_stranded_replacement_under_round_reservation(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        now = datetime.now(UTC)
        _install_db(app, session_maker)
        _install_chain(app)
        # Reproduce 2026-12-25: folio runs on slot-1, logan v44 is an unstarted
        # replacement ticket stranded on reserved slot-2, and another canonical
        # submission waits in the queue.
        folio_id = await _seed_agent(
            session_maker,
            status=AgentStatus.EVALUATING,
            name="folio",
            sha256="11" * 32,
        )
        await _seed_ticket(
            session_maker,
            folio_id,
            slot_id="slot-1",
            deadline=now + timedelta(minutes=60),
            issued_at=now - timedelta(minutes=10),
        )
        async with session_maker() as session, session.begin():
            folio_ticket = await session.get(
                ValidatorTicket, (folio_id, _BENCH_VERSION, _VALIDATOR_HOTKEY)
            )
            assert folio_ticket is not None
            folio_ticket.first_reported_at = now - timedelta(minutes=9)

        logan_id = await _seed_stranded_admin_replacement_job(
            session_maker, slot_id="slot-2", now=now, first_reported_at=None
        )
        queued_id = await _seed_agent(
            session_maker,
            status=AgentStatus.EVALUATING,
            name="waiting-canonical",
            sha256="22" * 32,
        )
        assert queued_id != logan_id
        await _seed_three_slot_round_reserved_validator(
            app,
            session_maker,
            now=now,
            active_slots=[
                {
                    "slot_id": "slot-1",
                    "agent_id": str(folio_id),
                    "bench_version": _BENCH_VERSION,
                }
            ],
        )

        # slot-0 polls: must adopt logan v44 off reserved slot-2 instead of
        # declining 204 round_reservation or leasing waiting-canonical.
        resp = await client.post(
            "/api/v1/validator/job",
            headers=_AUTH_HEADER,
            json=_job_payload(slot_id="slot-0"),
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["agent_id"] == str(logan_id)

        async with session_maker() as session:
            logan_ticket = await session.get(
                ValidatorTicket, (logan_id, _BENCH_VERSION, _VALIDATOR_HOTKEY)
            )
            grant = await session.scalar(
                select(InferenceGrant).where(
                    InferenceGrant.agent_id == logan_id,
                    InferenceGrant.bench_version == _BENCH_VERSION,
                    InferenceGrant.validator_hotkey == _VALIDATOR_HOTKEY,
                )
            )
        assert logan_ticket is not None
        assert logan_ticket.slot_id == "slot-0"
        assert grant is not None
        assert grant.slot_id == "slot-0"

        # With slot-0 (logan) and slot-1 (folio) holding the two non-round
        # slots, reserved slot-2 must still be held back from non-round work.
        reserved_poll = await client.post(
            "/api/v1/validator/job",
            headers=_AUTH_HEADER,
            json=_job_payload(slot_id="slot-2"),
        )
        assert reserved_poll.status_code == 204, reserved_poll.text

    async def test_slot_0_adopts_stranded_replacement_ahead_of_queued_canonical(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        now = datetime.now(UTC)
        _install_db(app, session_maker)
        _install_chain(app)
        logan_id = await _seed_stranded_admin_replacement_job(
            session_maker, slot_id="slot-2", now=now, first_reported_at=None
        )
        queued_id = await _seed_agent(
            session_maker,
            status=AgentStatus.EVALUATING,
            name="waiting-canonical",
            sha256="33" * 32,
        )
        await _seed_three_slot_round_reserved_validator(app, session_maker, now=now)

        # slot-0 adopts stranded logan v44 before ordinary EVALUATING work.
        first = await client.post(
            "/api/v1/validator/job",
            headers=_AUTH_HEADER,
            json=_job_payload(slot_id="slot-0"),
        )
        assert first.status_code == 200, first.text
        assert first.json()["agent_id"] == str(logan_id)

        # slot-1 then claims the ordinary queued submission and must NOT steal
        # logan v44 from slot-0.
        second = await client.post(
            "/api/v1/validator/job",
            headers=_AUTH_HEADER,
            json=_job_payload(slot_id="slot-1"),
        )
        assert second.status_code == 200, second.text
        assert second.json()["agent_id"] == str(queued_id)

        # slot-2 stays reserved for generator rounds.
        third = await client.post(
            "/api/v1/validator/job",
            headers=_AUTH_HEADER,
            json=_job_payload(slot_id="slot-2"),
        )
        assert third.status_code == 204, third.text

    async def test_round_reservation_still_blocks_slot_0_when_slot_2_retest_started(
        self,
        app: FastAPI,
        client: httpx.AsyncClient,
        session_maker: async_sessionmaker[AsyncSession],
    ) -> None:
        now = datetime.now(UTC)
        _install_db(app, session_maker)
        _install_chain(app)
        folio_id = await _seed_agent(
            session_maker,
            status=AgentStatus.EVALUATING,
            name="folio",
            sha256="44" * 32,
        )
        await _seed_ticket(
            session_maker,
            folio_id,
            slot_id="slot-1",
            deadline=now + timedelta(minutes=60),
            issued_at=now - timedelta(minutes=10),
        )
        # Unlike a stranded unstarted ticket, this replacement on slot-2 has
        # already reported progress (first_reported_at is set).
        logan_id = await _seed_stranded_admin_replacement_job(
            session_maker,
            slot_id="slot-2",
            now=now,
            first_reported_at=now - timedelta(minutes=5),
        )
        await _seed_agent(
            session_maker,
            status=AgentStatus.EVALUATING,
            name="waiting-canonical",
            sha256="55" * 32,
        )
        await _seed_three_slot_round_reserved_validator(app, session_maker, now=now)

        resp = await client.post(
            "/api/v1/validator/job",
            headers=_AUTH_HEADER,
            json=_job_payload(slot_id="slot-0"),
        )
        assert resp.status_code == 204, resp.text
        async with session_maker() as session:
            logan_ticket = await session.get(
                ValidatorTicket, (logan_id, _BENCH_VERSION, _VALIDATOR_HOTKEY)
            )
        assert logan_ticket is not None
        assert logan_ticket.slot_id == "slot-2"
