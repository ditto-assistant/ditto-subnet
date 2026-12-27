"""Hostile contract tests for the private Bench v9 confirmation transport.

This lane is intentionally disjoint from canonical scoring and the legacy
top-five shared-seed lane.  These tests lock that separation at the validator
HTTP boundary and lock every field covered by the three signing domains.
"""

from __future__ import annotations

import copy
import hashlib
import json
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID

import bittensor
import httpx
import pytest

from ditto.api_models.validator import (
    ArtifactResponse,
    V9ConfirmationCompositePolicy,
    V9ConfirmationEvidenceRoot,
)
from ditto.api_models.validator_confirmation import (
    AblationDimensionEnvelope,
    ConfirmationUsageTotals,
    LongMemDimensionEnvelope,
    V9ConfirmationClaimRequest,
    V9ConfirmationCompletionReport,
    V9ConfirmationJobResponse,
    V9ConfirmationPreparedReport,
    V9ConfirmationPrepareRequest,
    V9ConfirmationRawDimension,
    V9ConfirmationScorerReadiness,
    V9ConfirmationScorerResult,
)
from ditto.validator import worker as worker_module
from ditto.validator.dittobench import DittobenchClient, InferenceBrokerSession
from ditto.validator.errors import (
    ConfirmationScorerError,
    DittobenchError,
    PlatformError,
)
from ditto.validator.platform import PlatformClient
from ditto.validator.signing import (
    rebuild_v9_confirmation_evidence_root,
    v9_confirmation_artifact_signing_message,
    v9_confirmation_bundle_signing_message,
    v9_confirmation_claim_signing_message,
    v9_confirmation_fail_signing_message,
    v9_confirmation_prepare_signing_message,
    v9_confirmation_prepare_wire_sha256,
)
from ditto.validator.worker import ValidatorWorker
from ditto_screening_protocol.confirmation import canonical_json
from ditto_screening_protocol.confirmation_transport import (
    CONFIRMATION_FAILURE_CLASS_VALUES,
)
from ditto_screening_protocol.confirmation_wire import (
    completion_report_from_go_dimensions,
)

_HOTKEY = "5GrwvaEF5zXb26Fz9rcQpDWS57CtERHpNehXCPcNoHGKutQY"
_CONFIRMATION_SESSION = InferenceBrokerSession(
    session_id="confirmation-session-transport",
    activation_secret="s" * 32,
    broker_public_key="A" * 43,
)
_BUNDLE_ID = UUID("10000000-0000-0000-0000-000000000001")
_TICKET_ID = UUID("20000000-0000-0000-0000-000000000002")
_RESERVATION_ID = UUID("30000000-0000-0000-0000-000000000003")
_AGENT_ID = UUID("40000000-0000-0000-0000-000000000004")
_NONCE = UUID("50000000-0000-0000-0000-000000000005")


def _configure_confirmation_session(dittobench: MagicMock) -> None:
    dittobench.prepare_inference_session = AsyncMock(return_value=_CONFIRMATION_SESSION)
    dittobench.activate_confirmation_inference_session = AsyncMock()
    dittobench.cancel_inference_session = AsyncMock()


_REQUESTED_AT = datetime(
    2026,
    8,
    8,
    13,
    14,
    15,
    123456,
    tzinfo=timezone(timedelta(hours=-4)),
)
_BROKER_PUBLIC_KEY = "A" * 43
_DEADLINE = datetime(2026, 8, 9, 1, 2, 3, 456789, tzinfo=timezone(timedelta(hours=2)))
_ARTIFACT_SHA = "a" * 64
_PROFILE_REVISION = "confirmation-v9-2026-08-08"
_PROFILE_CHECKSUM = "b2" * 32
_SETTINGS_CHECKSUM = "c3" * 32
_EVIDENCE_SHA = "d4" * 32


def _config(hotkey: str = _HOTKEY) -> Any:
    return cast(
        Any,
        SimpleNamespace(
            platform_api_url="https://platform.test/",
            validator_hotkey=hotkey,
        ),
    )


def _execution_profile(bench_version: int = 9) -> dict[str, Any]:
    budget = {
        "max_chat_requests": 17,
        "max_chat_input_bytes": 18_000,
        "max_embedding_requests": 19,
        "max_embedding_inputs": 20,
        "max_embedding_input_bytes": 21_000,
    }
    return {
        "schema_version": 1,
        "revision": _PROFILE_REVISION,
        "checksum": _PROFILE_CHECKSUM,
        "longmem_profile_revision": "longmem-profile-v1",
        "longmem_profile_checksum": "e5" * 32,
        "longmem_dataset_revision": "longmem-v1-pinned",
        "longmem_dataset_sha256": "f6" * 32,
        "longmem_selector_revision": "longmemeval-s-stratified-sha256-v1",
        "longmem_selection_seed": 8675309,
        "longmem_cases_per_capability": 2 if bench_version == 9 else 8,
        "longmem_seed_batch_pairs": 3,
        **(
            {}
            if bench_version == 9
            else {
                "bench_version": bench_version,
                "longmem_min_history_sessions": 55,
                "longmem_min_history_bytes": 400_000,
            }
        ),
        "longmem_projection_key_sha256": "e" * 64,
        "provider_lanes": [
            {
                "lane": lane,
                "provider": "trusted-provider",
                "route_provider": "openai",
                "receipt_provider": "OpenAI",
                "profile_revision": f"{lane}-profile-v1",
                "model": "openai/gpt-oss-20b",
                "max_requests": 9,
                "max_prompt_tokens": 10_000,
                "max_completion_tokens": 2_000,
                "max_total_tokens": 12_000,
                "max_cost_usd_micros": 42_000,
            }
            for lane in ("reader", "judge")
        ],
        "embedding_lane": {
            "lane": "embedding",
            "provider": "perplexity",
            "profile_revision": "embedding-profile-v1",
            "model": "perplexity/pplx-embed-v1-0.6b",
            "dimensions": 768,
            "max_requests": 100,
            "max_input_tokens": 100_000,
            "max_cost_usd_micros": 50_000,
        },
        "ablation_profile_revision": "ablation-profile-v1",
        "ablation_profile_checksum": "01" * 32,
        "ablation_dataset_sha256": "02" * 32,
        "ablation_threshold_manifest_sha256": "03" * 32,
        "ablation_selection_key_sha256": "04" * 32,
        "ablation_projection_key_sha256": "05" * 32,
        "ablation_coordinator_policy": {
            "sample_size": 4,
            "max_attempts": 1,
            "max_requests": 12,
            "request_timeout_milliseconds": 1_000,
            "total_timeout_milliseconds": 5_000,
        },
        "inference_ablation": {
            "intervention": "inference",
            "contract_version": "ablation-v1",
            "threshold_micros": 200_000,
            "budget": budget,
        },
        "embedding_ablation": {
            "intervention": "embedding",
            "contract_version": "ablation-v1",
            "threshold_micros": 100_000,
            "budget": budget,
        },
        "composite": {
            "schema_version": 1,
            "revision": "confirmation-composite-v1",
            "formula_revision": "weighted-quality-gates-v1",
            "base_weight_bps": 7_500,
            "longmem_weight_bps": 2_500,
            "checksum": "09" * 32,
        },
    }


def _job_payload(bench_version: int = 9) -> dict[str, Any]:
    return {
        "purpose": "v9_confirmation_bundle",
        "bundle_id": str(_BUNDLE_ID),
        "ticket_id": str(_TICKET_ID),
        "reservation_id": str(_RESERVATION_ID),
        "agent_id": str(_AGENT_ID),
        "slot_id": "longmem-3",
        "deadline": _DEADLINE.isoformat(),
        "artifact_sha256": _ARTIFACT_SHA,
        "bench_version": bench_version,
        "settings_revision": 7,
        "settings_checksum": _SETTINGS_CHECKSUM,
        "retest_generation": 2,
        "mode": "shadow",
        "per_bundle_request_cap": 100,
        "per_bundle_token_cap": 250_000,
        "execution_profile": _execution_profile(bench_version),
        "inference_grants": [
            {
                "lane": lane,
                "grant_id": str(UUID(int=index + 10)),
                "bearer": f"grant-{lane}-" + ("x" * 32),
                "generation": 1,
                "proxy_url": (
                    "https://platform.test/api/v1/inference/confirmation/"
                    + ("embeddings" if lane == "embedding" else "chat/completions")
                ),
                "expires_at": _DEADLINE.isoformat(),
                "model": (
                    "perplexity/pplx-embed-v1-0.6b"
                    if lane == "embedding"
                    else "openai/gpt-oss-20b"
                ),
                "provider": "perplexity" if lane == "embedding" else "trusted-provider",
                "route_provider": "perplexity" if lane == "embedding" else "openai",
                "receipt_provider": "perplexity" if lane == "embedding" else "OpenAI",
                "profile_revision": f"{lane}-profile-v1",
                "request_budget": 100,
                "token_budget": 250_000,
                "cost_budget_microusd": 50_000,
            }
            for index, lane in enumerate(("reader", "judge", "embedding"))
        ],
    }


def _job(bench_version: int = 9) -> V9ConfirmationJobResponse:
    return V9ConfirmationJobResponse.model_validate(_job_payload(bench_version))


def _report() -> V9ConfirmationCompletionReport:
    prepared, _, _ = _worker_prepared_report(_job())
    return V9ConfirmationCompletionReport(
        longmemeval=prepared.longmemeval,
        inference_ablation=prepared.inference_ablation,
        embedding_ablation=prepared.embedding_ablation,
        ablation_coordinator_latency_ms=37,
        bundle_signature="ab" * 64,
    )


def _scorer_result(bench_version: int = 9) -> V9ConfirmationScorerResult:
    testdata = (
        Path(__file__).resolve().parents[3]
        / "services"
        / "dittobench-api"
        / "internal"
        / "confirmationwire"
        / "testdata"
    )
    # Go produces confirmation evidence only for the epochs its own
    # ConfirmationBenchVersionSupported allows, so there is a committed vector
    # for those and not for the intermediate carried-forward epochs. Those
    # still exercise the transport and lease path against the v9 vector.
    fixture_path = testdata / f"go_confirmation_evidence_v{bench_version}.json"
    if not fixture_path.is_file():
        fixture_path = testdata / "go_confirmation_evidence_v9.json"
    fixture = json.loads(fixture_path.read_text())
    dimensions = {
        name: V9ConfirmationRawDimension.model_validate(fixture[name])
        for name in (
            "longmemeval",
            "inference_ablation",
            "embedding_ablation",
        )
    }
    latency = 37
    wire_sha256 = v9_confirmation_prepare_wire_sha256(
        ablation_coordinator_latency_ms=latency,
        longmemeval=dimensions["longmemeval"].model_dump(mode="json"),
        inference_ablation=dimensions["inference_ablation"].model_dump(mode="json"),
        embedding_ablation=dimensions["embedding_ablation"].model_dump(mode="json"),
    )
    return V9ConfirmationScorerResult(
        longmemeval=dimensions["longmemeval"],
        inference_ablation=dimensions["inference_ablation"],
        embedding_ablation=dimensions["embedding_ablation"],
        ablation_coordinator_latency_ms=latency,
        evidence_sha256=wire_sha256,
    )


def _prepared_payload() -> dict[str, Any]:
    prepared, _, _ = _worker_prepared_report(_job())
    payload = prepared.model_dump(mode="json")
    # Transport-only tests exercise identity binding independently from the
    # worker's signed-root replay, so keep their recognizable server digest.
    payload["evidence_sha256"] = _EVIDENCE_SHA
    return payload


def _prepared() -> V9ConfirmationPreparedReport:
    return V9ConfirmationPreparedReport.model_validate(_prepared_payload())


def _worker_prepared_report(
    job: V9ConfirmationJobResponse,
) -> tuple[
    V9ConfirmationPreparedReport,
    V9ConfirmationEvidenceRoot,
    str,
]:
    """Stand in for Platform's prepare endpoint.

    This mirrors ``rebuild_confirmation_evidence`` on the Platform side; the
    root it builds is the one the validator's own rebuild must reproduce
    digest-for-digest, so the ``bench_version`` source must be the same leased
    profile on both sides.
    """
    scorer_result = _scorer_result(job.execution_profile.bench_version)
    normalized = completion_report_from_go_dimensions(
        ablation_coordinator_latency_ms=(scorer_result.ablation_coordinator_latency_ms),
        longmemeval=scorer_result.longmemeval.model_dump(mode="json"),
        inference_ablation=scorer_result.inference_ablation.model_dump(mode="json"),
        embedding_ablation=scorer_result.embedding_ablation.model_dump(mode="json"),
    )
    longmemeval = normalized.longmemeval
    latency = scorer_result.ablation_coordinator_latency_ms
    expected_root = V9ConfirmationEvidenceRoot(
        schema_version=1,
        artifact_sha256=job.artifact_sha256,
        bench_version=job.execution_profile.bench_version,
        confirmation_profile_revision=job.execution_profile.revision,
        confirmation_profile_checksum=job.execution_profile.checksum,
        settings_revision=job.settings_revision,
        settings_checksum=job.settings_checksum,
        retest_generation=job.retest_generation,
        ablation_coordinator_latency_ms=latency,
        composite_policy=V9ConfirmationCompositePolicy.model_validate(
            job.execution_profile.composite.model_dump(mode="json")
        ),
        longmemeval=longmemeval,
        inference_ablation=normalized.inference_ablation,
        embedding_ablation=normalized.embedding_ablation,
        totals=ConfirmationUsageTotals(
            request_count=longmemeval.request_count,
            input_tokens=longmemeval.input_tokens,
            output_tokens=longmemeval.output_tokens,
            provider_cost_microusd=longmemeval.provider_cost_microusd,
            latency_ms=longmemeval.latency_ms + latency,
        ),
    )
    expected_digest = hashlib.sha256(canonical_json(expected_root)).hexdigest()
    prepared = V9ConfirmationPreparedReport(
        bundle_id=job.bundle_id,
        ticket_id=job.ticket_id,
        ablation_coordinator_latency_ms=latency,
        longmemeval=longmemeval,
        inference_ablation=normalized.inference_ablation,
        embedding_ablation=normalized.embedding_ablation,
        evidence_sha256=expected_digest,
    )
    return prepared, expected_root, expected_digest


def _artifact_payload() -> dict[str, Any]:
    image_sha = "ef" * 32
    return {
        "agent_id": str(_AGENT_ID),
        "sha256": _ARTIFACT_SHA,
        "download_url": "https://storage.test/v9-artifact",
        "expires_at": datetime(2026, 8, 9, tzinfo=UTC).isoformat(),
        "bench_version": 9,
        "screening_policy_version": 9,
        "screened_image_url": "https://storage.test/v9-screened-image",
        "screened_image_sha256": image_sha,
        "screened_image_size_bytes": 42_000,
        "screened_image_id": f"sha256:{image_sha}",
        "screened_image_ref": "ditto-screen/agent:v9",
    }


@pytest.mark.asyncio
async def test_scorer_failure_diagnostic_reaches_validator_log_boundary() -> None:
    job = _job().model_copy(update={"deadline": datetime.now(UTC) + timedelta(hours=1)})
    artifact = ArtifactResponse.model_validate(_artifact_payload())

    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(
            422,
            json={"error": "confirmation execution failed at dimension_execution"},
            headers={
                "X-Ditto-Confirmation-Failure-Class": "longmem_run_http_status",
                "X-Ditto-Confirmation-Failure-Status": "500",
            },
        )

    config = cast(
        Any,
        SimpleNamespace(
            dittobench_api_url="http://dittobench.test",
            dittobench_control_token="control-token",
        ),
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        client = DittobenchClient(config, http)
        with pytest.raises(DittobenchError) as raised:
            await client.execute_v9_confirmation(
                job=job,
                artifact=artifact,
                inference_session_id=_CONFIRMATION_SESSION.session_id,
            )

    message = str(raised.value)
    assert "confirmation execution failed at dimension_execution" in message
    assert "failure_class=longmem_run_http_status failure_status=500" in message


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("headers", "forbidden"),
    [
        ({}, "failure_class="),
        (
            {"X-Ditto-Confirmation-Failure-Class": "private-arbitrary-class"},
            "private-arbitrary-class",
        ),
        (
            {
                "X-Ditto-Confirmation-Failure-Class": "longmem_run_http_status",
                "X-Ditto-Confirmation-Failure-Status": "9" * 5_000,
            },
            "failure_class=",
        ),
    ],
)
async def test_scorer_failure_diagnostic_rejects_header_drift(
    headers: dict[str, str], forbidden: str
) -> None:
    job = _job().model_copy(update={"deadline": datetime.now(UTC) + timedelta(hours=1)})
    artifact = ArtifactResponse.model_validate(_artifact_payload())

    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(
            422,
            json={"error": "confirmation execution failed at dimension_execution"},
            headers=headers,
        )

    config = cast(
        Any,
        SimpleNamespace(
            dittobench_api_url="http://dittobench.test",
            dittobench_control_token="control-token",
        ),
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        client = DittobenchClient(config, http)
        with pytest.raises(DittobenchError) as raised:
            await client.execute_v9_confirmation(
                job=job,
                artifact=artifact,
                inference_session_id=_CONFIRMATION_SESSION.session_id,
            )

    assert forbidden not in str(raised.value)


def _submit_response(*, replayed: bool = False) -> dict[str, Any]:
    return {
        "bundle_id": str(_BUNDLE_ID),
        "ticket_id": str(_TICKET_ID),
        "accepted": True,
        "state": "completed",
        "qualification_status": "qualified",
        "evidence_sha256": _EVIDENCE_SHA,
        "replayed": replayed,
    }


@pytest.mark.parametrize(
    "dimension",
    [
        {"go_evidence_sha256": "AA" * 32, "latency_ms": 1},
        {"go_evidence_sha256": "zz" * 32, "latency_ms": 1},
        {"go_evidence_sha256": "91" * 32, "latency_ms": True},
        {"go_evidence_sha256": "91" * 32, "latency_ms": -1},
    ],
)
def test_prepare_wire_digest_rejects_noncanonical_native_identity(
    dimension: dict[str, Any],
) -> None:
    with pytest.raises(ValueError):
        v9_confirmation_prepare_wire_sha256(
            ablation_coordinator_latency_ms=37,
            longmemeval=dimension,
            inference_ablation={"go_evidence_sha256": "92" * 32, "latency_ms": 2},
            embedding_ablation={"go_evidence_sha256": "93" * 32, "latency_ms": 3},
        )


_PREPARE_FIELDS = [
    ("validator_hotkey", "5FHneW46xGXgs5mUiveU4sbTyGBzmstWkBrhZQvQmCgmH6kT"),
    ("bundle_id", UUID("10000000-0000-0000-0000-000000000009")),
    ("ticket_id", UUID("20000000-0000-0000-0000-000000000009")),
    ("wire_sha256", "14" * 32),
    ("nonce", UUID("50000000-0000-0000-0000-000000000009")),
    ("requested_at", _REQUESTED_AT + timedelta(microseconds=1)),
]


_CLAIM_FIELDS = [
    ("validator_hotkey", "5FHneW46xGXgs5mUiveU4sbTyGBzmstWkBrhZQvQmCgmH6kT"),
    ("slot_id", "slot-4"),
    ("profile_revision", "other-profile"),
    ("profile_checksum", "ff" * 32),
    ("nonce", UUID("50000000-0000-0000-0000-000000000006")),
    ("requested_at", _REQUESTED_AT + timedelta(microseconds=1)),
]


_ARTIFACT_FIELDS = [
    ("validator_hotkey", "5FHneW46xGXgs5mUiveU4sbTyGBzmstWkBrhZQvQmCgmH6kT"),
    ("bundle_id", UUID("10000000-0000-0000-0000-000000000009")),
    ("ticket_id", UUID("20000000-0000-0000-0000-000000000009")),
    ("nonce", UUID("50000000-0000-0000-0000-000000000009")),
    ("requested_at", _REQUESTED_AT + timedelta(seconds=1)),
]


_BUNDLE_FIELDS = [
    ("reporter_hotkey", "5FHneW46xGXgs5mUiveU4sbTyGBzmstWkBrhZQvQmCgmH6kT"),
    ("bundle_id", UUID("10000000-0000-0000-0000-000000000009")),
    ("ticket_id", UUID("20000000-0000-0000-0000-000000000009")),
    ("deadline", _DEADLINE + timedelta(microseconds=1)),
    ("artifact_sha256", "10" * 32),
    ("profile_revision", "other-profile"),
    ("profile_checksum", "11" * 32),
    ("settings_revision", 8),
    ("settings_checksum", "12" * 32),
    ("retest_generation", 3),
    ("evidence_sha256", "13" * 32),
]


@pytest.mark.parametrize(
    "builder,kwargs",
    [
        (
            v9_confirmation_claim_signing_message,
            {
                "validator_hotkey": _HOTKEY,
                "slot_id": "longmem-3",
                "profile_revision": _PROFILE_REVISION,
                "profile_checksum": _PROFILE_CHECKSUM,
                "broker_public_key": _BROKER_PUBLIC_KEY,
                "nonce": _NONCE,
                "requested_at": _REQUESTED_AT.replace(tzinfo=None),
            },
        ),
        (
            v9_confirmation_artifact_signing_message,
            {
                "validator_hotkey": _HOTKEY,
                "bundle_id": _BUNDLE_ID,
                "ticket_id": _TICKET_ID,
                "nonce": _NONCE,
                "requested_at": _REQUESTED_AT.replace(tzinfo=None),
            },
        ),
        (
            v9_confirmation_bundle_signing_message,
            {
                "reporter_hotkey": _HOTKEY,
                "bundle_id": _BUNDLE_ID,
                "ticket_id": _TICKET_ID,
                "deadline": _DEADLINE.replace(tzinfo=None),
                "artifact_sha256": _ARTIFACT_SHA,
                "profile_revision": _PROFILE_REVISION,
                "profile_checksum": _PROFILE_CHECKSUM,
                "settings_revision": 7,
                "settings_checksum": _SETTINGS_CHECKSUM,
                "retest_generation": 2,
                "evidence_sha256": _EVIDENCE_SHA,
            },
        ),
    ],
)
def test_confirmation_signing_domains_reject_naive_datetimes(
    builder: Any, kwargs: dict[str, Any]
) -> None:
    with pytest.raises(ValueError, match="timezone"):
        builder(**kwargs)


async def test_claim_uses_exact_private_route_headers_and_signed_profile() -> None:
    keypair = bittensor.Keypair.create_from_uri("//Alice")
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        assert request.method == "POST"
        assert request.url == httpx.URL(
            "https://platform.test/api/v1/validator/v9-confirmation/job"
        )
        assert request.headers["X-Validator-Hotkey"] == keypair.ss58_address
        claim = V9ConfirmationClaimRequest.model_validate_json(request.content)
        assert claim.validator_hotkey == keypair.ss58_address
        assert claim.slot_id == "longmem-3"
        assert claim.profile_revision == _PROFILE_REVISION
        assert claim.profile_checksum == _PROFILE_CHECKSUM
        assert claim.broker_public_key == _BROKER_PUBLIC_KEY
        message = v9_confirmation_claim_signing_message(
            validator_hotkey=claim.validator_hotkey,
            slot_id=claim.slot_id,
            profile_revision=claim.profile_revision,
            profile_checksum=claim.profile_checksum,
            broker_public_key=claim.broker_public_key,
            nonce=claim.nonce,
            requested_at=claim.requested_at,
        )
        assert keypair.verify(message, bytes.fromhex(claim.signature))
        body = _job_payload()
        body["execution_profile"]["future_profile_field"] = True
        return httpx.Response(200, json=body)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        client = PlatformClient(_config(keypair.ss58_address), http, keypair)
        job = await client.request_v9_confirmation_job(
            slot_id="longmem-3",
            profile_revision=_PROFILE_REVISION,
            profile_checksum=_PROFILE_CHECKSUM,
            broker_public_key=_BROKER_PUBLIC_KEY,
        )

    assert job is not None
    assert job.purpose == "v9_confirmation_bundle"
    assert job.bench_version == 9
    assert "future_profile_field" not in job.execution_profile.model_dump()
    assert len(requests) == 1
    assert "top5-confirmation" not in requests[0].url.path


async def test_claim_returns_none_on_204_without_parsing_a_body() -> None:
    keypair = bittensor.Keypair.create_from_uri("//Alice")

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/validator/v9-confirmation/job")
        return httpx.Response(204, content=b"not-json-and-must-not-be-read")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        client = PlatformClient(_config(keypair.ss58_address), http, keypair)
        result = await client.request_v9_confirmation_job(
            slot_id="longmem-0",
            profile_revision=_PROFILE_REVISION,
            profile_checksum=_PROFILE_CHECKSUM,
            broker_public_key=_BROKER_PUBLIC_KEY,
        )

    assert result is None


@pytest.mark.parametrize(
    ("mutate", "error"),
    [
        (lambda body: body.update(purpose="canonical_quorum"), "response was invalid"),
        (lambda body: body.update(slot_id="longmem-2"), "signed claim"),
        (
            lambda body: body["execution_profile"].update(revision="wrong-profile"),
            "signed claim",
        ),
        (
            lambda body: body["execution_profile"].update(checksum="ee" * 32),
            "signed claim",
        ),
    ],
)
async def test_claim_rejects_malformed_or_requested_identity_mismatched_job(
    mutate: Any, error: str
) -> None:
    keypair = bittensor.Keypair.create_from_uri("//Alice")

    def handler(_: httpx.Request) -> httpx.Response:
        body = copy.deepcopy(_job_payload())
        mutate(body)
        return httpx.Response(200, json=body)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        with pytest.raises(PlatformError, match=error):
            client = PlatformClient(_config(keypair.ss58_address), http, keypair)
            await client.request_v9_confirmation_job(
                slot_id="longmem-3",
                profile_revision=_PROFILE_REVISION,
                profile_checksum=_PROFILE_CHECKSUM,
                broker_public_key=_BROKER_PUBLIC_KEY,
            )


async def test_claim_rejects_invalid_json_and_http_rejection() -> None:
    keypair = bittensor.Keypair.create_from_uri("//Alice")
    responses = iter(
        [
            httpx.Response(200, content=b"{"),
            httpx.Response(409, text="profile is not registered"),
        ]
    )

    def handler(_: httpx.Request) -> httpx.Response:
        return next(responses)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        client = PlatformClient(_config(keypair.ss58_address), http, keypair)
        with pytest.raises(PlatformError, match="job response was invalid"):
            await client.request_v9_confirmation_job(
                slot_id="longmem-3",
                profile_revision=_PROFILE_REVISION,
                profile_checksum=_PROFILE_CHECKSUM,
                broker_public_key=_BROKER_PUBLIC_KEY,
            )
        with pytest.raises(PlatformError, match=r"claim rejected \(409\)"):
            await client.request_v9_confirmation_job(
                slot_id="longmem-3",
                profile_revision=_PROFILE_REVISION,
                profile_checksum=_PROFILE_CHECKSUM,
                broker_public_key=_BROKER_PUBLIC_KEY,
            )


@pytest.mark.parametrize("bench_version", [10, 11, 12])
async def test_artifact_fetch_accepts_matching_confirmation_bench_version(
    bench_version: int,
) -> None:
    keypair = bittensor.Keypair.create_from_uri("//Alice")
    job = _job().model_copy(update={"bench_version": bench_version})

    def handler(_: httpx.Request) -> httpx.Response:
        body = _artifact_payload()
        body["bench_version"] = bench_version
        return httpx.Response(200, json=body)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        artifact = await PlatformClient(
            _config(keypair.ss58_address), http, keypair
        ).get_v9_confirmation_artifact(job)

    assert artifact.bench_version == bench_version
    assert artifact.agent_id == job.agent_id
    assert artifact.sha256 == job.artifact_sha256


@pytest.mark.parametrize(
    "identity_change",
    [
        {"agent_id": "40000000-0000-0000-0000-000000000099"},
        {"sha256": "ff" * 32},
        {"bench_version": 8},
        {"bench_version": None},
        {"bench_version": 11},
    ],
)
async def test_artifact_fetch_rejects_every_identity_mismatch(
    identity_change: dict[str, Any],
) -> None:
    keypair = bittensor.Keypair.create_from_uri("//Alice")

    def handler(_: httpx.Request) -> httpx.Response:
        body = _artifact_payload()
        body.update(identity_change)
        return httpx.Response(200, json=body)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        with pytest.raises(PlatformError, match="artifact identity mismatch"):
            await PlatformClient(
                _config(keypair.ss58_address), http, keypair
            ).get_v9_confirmation_artifact(_job())


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(200, content=b"not-json"),
        httpx.Response(200, json={"agent_id": str(_AGENT_ID)}),
    ],
)
async def test_artifact_fetch_normalizes_malformed_response(
    response: httpx.Response,
) -> None:
    keypair = bittensor.Keypair.create_from_uri("//Alice")
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _: response)
    ) as http:
        with pytest.raises(PlatformError, match="artifact response was invalid"):
            await PlatformClient(
                _config(keypair.ss58_address), http, keypair
            ).get_v9_confirmation_artifact(_job())


async def test_prepare_uses_exact_private_route_header_body_digest_and_signature() -> (
    None
):
    keypair = bittensor.Keypair.create_from_uri("//Alice")
    result = _scorer_result()

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        assert request.url == httpx.URL(
            f"https://platform.test/api/v1/validator/v9-confirmation/bundle/{_BUNDLE_ID}/prepare-report"
        )
        assert request.headers["X-Validator-Hotkey"] == keypair.ss58_address
        assert "top5-confirmation" not in request.url.path
        prepare = V9ConfirmationPrepareRequest.model_validate_json(request.content)
        assert prepare.validator_hotkey == keypair.ss58_address
        assert prepare.ticket_id == _TICKET_ID
        assert prepare.ablation_coordinator_latency_ms == 37
        assert prepare.longmemeval == result.longmemeval
        assert prepare.inference_ablation == result.inference_ablation
        assert prepare.embedding_ablation == result.embedding_ablation
        rebuilt = v9_confirmation_prepare_wire_sha256(
            ablation_coordinator_latency_ms=prepare.ablation_coordinator_latency_ms,
            longmemeval=prepare.longmemeval.model_dump(mode="json"),
            inference_ablation=prepare.inference_ablation.model_dump(mode="json"),
            embedding_ablation=prepare.embedding_ablation.model_dump(mode="json"),
        )
        assert prepare.wire_sha256 == rebuilt == result.evidence_sha256
        signed = v9_confirmation_prepare_signing_message(
            validator_hotkey=prepare.validator_hotkey,
            bundle_id=_BUNDLE_ID,
            ticket_id=prepare.ticket_id,
            wire_sha256=prepare.wire_sha256,
            nonce=prepare.nonce,
            requested_at=prepare.requested_at,
        )
        assert keypair.verify(signed, bytes.fromhex(prepare.signature))
        assert json.loads(request.content) == {
            "validator_hotkey": keypair.ss58_address,
            "ticket_id": str(_TICKET_ID),
            "nonce": str(prepare.nonce),
            "requested_at": prepare.requested_at.isoformat().replace("+00:00", "Z"),
            "wire_sha256": result.evidence_sha256,
            "ablation_coordinator_latency_ms": 37,
            "longmemeval": result.longmemeval.model_dump(mode="json"),
            "inference_ablation": result.inference_ablation.model_dump(mode="json"),
            "embedding_ablation": result.embedding_ablation.model_dump(mode="json"),
            "signature": prepare.signature,
        }
        body = _prepared_payload()
        body["future_preparation_field"] = True
        return httpx.Response(200, json=body)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        prepared = await PlatformClient(
            _config(keypair.ss58_address), http, keypair
        ).prepare_v9_confirmation_report(_job(), result)

    assert prepared == _prepared()
    assert prepared.evidence_sha256 == _EVIDENCE_SHA
    assert prepared.evidence_sha256 != result.evidence_sha256
    assert "future_preparation_field" not in prepared.model_dump()


async def test_prepare_rejects_untrusted_scorer_wire_digest_before_http() -> None:
    keypair = bittensor.Keypair.create_from_uri("//Alice")
    requests = 0

    def handler(_: httpx.Request) -> httpx.Response:
        nonlocal requests
        requests += 1
        return httpx.Response(500)

    result = _scorer_result().model_copy(update={"evidence_sha256": "99" * 32})
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        with pytest.raises(PlatformError, match=r"scorer .* digest"):
            await PlatformClient(
                _config(keypair.ss58_address), http, keypair
            ).prepare_v9_confirmation_report(_job(), result)

    assert requests == 0


@pytest.mark.parametrize(
    ("mutate", "error"),
    [
        (
            lambda body: body.update(bundle_id="10000000-0000-0000-0000-000000000099"),
            "identity mismatch",
        ),
        (
            lambda body: body.update(ticket_id="20000000-0000-0000-0000-000000000099"),
            "identity mismatch",
        ),
        (
            lambda body: body.update(ablation_coordinator_latency_ms=38),
            "identity mismatch",
        ),
        (lambda body: body.pop("evidence_sha256"), "response was invalid"),
        (
            lambda body: body.update(evidence_sha256="not-a-root"),
            "response was invalid",
        ),
    ],
)
async def test_prepare_rejects_malformed_or_identity_mismatched_response(
    mutate: Any, error: str
) -> None:
    keypair = bittensor.Keypair.create_from_uri("//Alice")

    def handler(_: httpx.Request) -> httpx.Response:
        body = copy.deepcopy(_prepared_payload())
        mutate(body)
        return httpx.Response(200, json=body)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        with pytest.raises(PlatformError, match=error):
            await PlatformClient(
                _config(keypair.ss58_address), http, keypair
            ).prepare_v9_confirmation_report(_job(), _scorer_result())


@pytest.mark.parametrize(
    ("response", "error"),
    [
        (httpx.Response(200, content=b"{"), "response was invalid"),
        (httpx.Response(409, text="ticket expired"), r"rejected \(409\)"),
        (httpx.Response(204), r"rejected \(204\)"),
    ],
)
async def test_prepare_normalizes_invalid_json_rejection_and_no_content(
    response: httpx.Response, error: str
) -> None:
    keypair = bittensor.Keypair.create_from_uri("//Alice")
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _: response)
    ) as http:
        with pytest.raises(PlatformError, match=error):
            await PlatformClient(
                _config(keypair.ss58_address), http, keypair
            ).prepare_v9_confirmation_report(_job(), _scorer_result())


@pytest.mark.parametrize("replayed", [False, True])
async def test_report_submission_accepts_initial_and_idempotent_replay(
    replayed: bool,
) -> None:
    keypair = bittensor.Keypair.create_from_uri("//Alice")
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda _: httpx.Response(200, json=_submit_response(replayed=replayed))
        )
    ) as http:
        accepted = await PlatformClient(
            _config(keypair.ss58_address), http, keypair
        ).submit_v9_confirmation_report(_job(), _report())

    assert accepted.replayed is replayed
    assert accepted.state == "completed"


@pytest.mark.parametrize(
    "identity_change",
    [
        {"bundle_id": "10000000-0000-0000-0000-000000000099"},
        {"ticket_id": "20000000-0000-0000-0000-000000000099"},
    ],
)
async def test_report_submission_rejects_acceptance_identity_mismatch(
    identity_change: dict[str, Any],
) -> None:
    keypair = bittensor.Keypair.create_from_uri("//Alice")

    def handler(_: httpx.Request) -> httpx.Response:
        body = _submit_response()
        body.update(identity_change)
        return httpx.Response(200, json=body)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        with pytest.raises(PlatformError, match="acceptance identity mismatch"):
            await PlatformClient(
                _config(keypair.ss58_address), http, keypair
            ).submit_v9_confirmation_report(_job(), _report())


@pytest.mark.parametrize(
    "response,error",
    [
        (httpx.Response(200, content=b"{"), "submit response was invalid"),
        (httpx.Response(200, json={"accepted": True}), "submit response was invalid"),
        (httpx.Response(409, text="duplicate conflict"), r"report rejected \(409\)"),
    ],
)
async def test_report_submission_normalizes_malformed_and_rejected_responses(
    response: httpx.Response, error: str
) -> None:
    keypair = bittensor.Keypair.create_from_uri("//Alice")
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _: response)
    ) as http:
        with pytest.raises(PlatformError, match=error):
            await PlatformClient(
                _config(keypair.ss58_address), http, keypair
            ).submit_v9_confirmation_report(_job(), _report())


@pytest.mark.parametrize("replayed", [False, True])
async def test_failure_hand_back_uses_only_private_signed_route(replayed: bool) -> None:
    keypair = bittensor.Keypair.create_from_uri("//Alice")

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == (
            f"/api/v1/validator/v9-confirmation/bundle/{_BUNDLE_ID}/fail"
        )
        body = json.loads(request.content)
        requested_at = datetime.fromisoformat(body["requested_at"])
        signed = v9_confirmation_fail_signing_message(
            validator_hotkey=body["validator_hotkey"],
            bundle_id=_BUNDLE_ID,
            ticket_id=UUID(body["ticket_id"]),
            reason=body["reason"],
            nonce=UUID(body["nonce"]),
            requested_at=requested_at,
        )
        assert keypair.verify(signed, bytes.fromhex(body["signature"]))
        assert body["reason"] == "infrastructure"
        return httpx.Response(
            200,
            json={
                "bundle_id": str(_BUNDLE_ID),
                "ticket_id": str(_TICKET_ID),
                "accepted": True,
                "state": "failed",
                "settled_microusd": 200_000,
                "replayed": replayed,
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        failed = await PlatformClient(
            _config(keypair.ss58_address), http, keypair
        ).fail_v9_confirmation_job(_job(), reason="infrastructure")

    assert failed.replayed is replayed
    assert failed.settled_microusd == 200_000


def test_rebuild_rejects_native_wire_digest_tampering() -> None:
    job = _job()
    scorer_result = _scorer_result().model_copy(update={"evidence_sha256": "ff" * 32})
    prepared, _, _ = _worker_prepared_report(job)

    with pytest.raises(ValueError, match="native wire digest mismatch"):
        rebuild_v9_confirmation_evidence_root(job, scorer_result, prepared)


def test_rebuild_rejects_native_dimension_evidence_tampering() -> None:
    job = _job()
    original = _scorer_result()
    native = original.longmemeval.model_dump(mode="json")
    native_evidence = cast(dict[str, object], native["evidence"])
    native_evidence["dataset_revision"] = "fabricated-revision"
    fabricated_dimension = V9ConfirmationRawDimension.model_validate(native)
    wire_sha256 = v9_confirmation_prepare_wire_sha256(
        ablation_coordinator_latency_ms=original.ablation_coordinator_latency_ms,
        longmemeval=fabricated_dimension.model_dump(mode="json"),
        inference_ablation=original.inference_ablation.model_dump(mode="json"),
        embedding_ablation=original.embedding_ablation.model_dump(mode="json"),
    )
    fabricated_result = original.model_copy(
        update={
            "longmemeval": fabricated_dimension,
            "evidence_sha256": wire_sha256,
        }
    )
    prepared, _, _ = _worker_prepared_report(job)

    with pytest.raises(ValueError, match="native evidence is invalid"):
        rebuild_v9_confirmation_evidence_root(job, fabricated_result, prepared)


@pytest.mark.parametrize(
    "tampered_field",
    [
        "evidence_sha256",
        "longmemeval",
        "ablation_coordinator_latency_ms",
    ],
)
async def test_worker_rejects_platform_root_tampering_before_sign_or_submit(
    monkeypatch: pytest.MonkeyPatch,
    tampered_field: str,
) -> None:
    job = _job().model_copy(
        update={
            "slot_id": "longmem-0",
            "deadline": datetime.now(UTC) + timedelta(hours=1),
        }
    )
    scorer_result = _scorer_result()
    prepared, _, _ = _worker_prepared_report(job)
    if tampered_field == "evidence_sha256":
        prepared = prepared.model_copy(update={tampered_field: "ff" * 32})
    elif tampered_field == "ablation_coordinator_latency_ms":
        prepared = prepared.model_copy(update={tampered_field: 38})
    else:
        original_envelope = getattr(prepared, tampered_field)
        assert isinstance(
            original_envelope,
            (LongMemDimensionEnvelope, AblationDimensionEnvelope),
        )
        envelope = original_envelope.model_copy(
            update={"latency_ms": original_envelope.latency_ms + 1}
        )
        prepared = prepared.model_copy(update={tampered_field: envelope})

    platform = MagicMock()
    platform.request_v9_confirmation_job = AsyncMock(return_value=job)
    platform.get_v9_confirmation_artifact = AsyncMock(
        return_value=ArtifactResponse.model_validate(_artifact_payload())
    )
    platform.prepare_v9_confirmation_report = AsyncMock(return_value=prepared)
    platform.submit_v9_confirmation_report = AsyncMock()
    platform.fail_v9_confirmation_job = AsyncMock()
    dittobench = MagicMock()
    _configure_confirmation_session(dittobench)
    dittobench.v9_confirmation_readiness = AsyncMock(
        return_value=V9ConfirmationScorerReadiness(
            ready=True,
            profile_revision=_PROFILE_REVISION,
            profile_checksum=_PROFILE_CHECKSUM,
        )
    )
    dittobench.execute_v9_confirmation = AsyncMock(return_value=scorer_result)
    signing_spy = MagicMock(return_value="ab" * 64)
    monkeypatch.setattr(
        worker_module,
        "sign_v9_confirmation_bundle",
        signing_spy,
    )
    worker = ValidatorWorker(
        config=cast(
            Any,
            SimpleNamespace(
                validator_hotkey=_HOTKEY,
                netuid=118,
                benchmark_capacity=1,
            ),
        ),
        platform=platform,
        dittobench=dittobench,
        chain=MagicMock(),
        keypair=MagicMock(),
    )

    await worker._run_v9_confirmation_lane(slot_ids=["longmem-0"])

    signing_spy.assert_not_called()
    platform.submit_v9_confirmation_report.assert_not_awaited()
    platform.fail_v9_confirmation_job.assert_awaited_once()
    handed_back = platform.fail_v9_confirmation_job.await_args.kwargs
    assert handed_back["reason"] == "execution_failed"
    # The hand-back also carries the allowlisted cause, which is the only way
    # an operator can tell a repeatable break from a transient one.
    assert handed_back["failure_class"] in CONFIRMATION_FAILURE_CLASS_VALUES
    assert handed_back["failure_stage"] is not None


def _confirmation_worker(
    platform: MagicMock, error: Exception, job: V9ConfirmationJobResponse
) -> ValidatorWorker:
    """A worker whose only confirmation outcome is ``error``."""
    platform.request_v9_confirmation_job = AsyncMock(return_value=job)
    platform.get_v9_confirmation_artifact = AsyncMock(
        return_value=ArtifactResponse.model_validate(_artifact_payload())
    )
    platform.submit_v9_confirmation_report = AsyncMock()
    dittobench = MagicMock()
    _configure_confirmation_session(dittobench)
    dittobench.v9_confirmation_readiness = AsyncMock(
        return_value=V9ConfirmationScorerReadiness(
            ready=True,
            profile_revision=_PROFILE_REVISION,
            profile_checksum=_PROFILE_CHECKSUM,
        )
    )
    dittobench.execute_v9_confirmation = AsyncMock(side_effect=error)
    return ValidatorWorker(
        config=cast(
            Any,
            SimpleNamespace(
                validator_hotkey=_HOTKEY,
                netuid=118,
                benchmark_capacity=1,
            ),
        ),
        platform=platform,
        dittobench=dittobench,
        chain=MagicMock(),
        keypair=MagicMock(),
    )


@pytest.mark.asyncio
async def test_worker_degrades_an_unknown_scorer_class_to_the_type_derived_one() -> (
    None
):
    """A slug outside the shared allowlist must not be forwarded.

    Platform rejects an unrecognized class exactly when a failure is being
    reported, so passing one through would trade a coarse diagnostic for no
    hand-back at all. The admission decision belongs on this side.
    """
    job = _job().model_copy(
        update={
            "slot_id": "longmem-0",
            "deadline": datetime.now(UTC) + timedelta(hours=1),
        }
    )
    platform = MagicMock()
    platform.fail_v9_confirmation_job = AsyncMock()
    worker = _confirmation_worker(
        platform,
        ConfirmationScorerError(
            "v9 confirmation execution rejected (422)",
            scorer_failure_class="longmem_run_invented_kind",
            scorer_failure_status=500,
        ),
        job,
    )

    await worker._run_v9_confirmation_lane(slot_ids=["longmem-0"])

    platform.fail_v9_confirmation_job.assert_awaited_once_with(
        job,
        reason="execution_failed",
        failure_class="dittobench",
        failure_stage="running_confirmation",
        failure_status=None,
    )


@pytest.mark.asyncio
async def test_worker_retries_the_hand_back_with_the_coarse_class() -> None:
    """A Platform that refuses the new class must still get the ticket back.

    During a rolling upgrade the reporter can forward a class the running
    Platform does not accept yet. Losing the hand-back over it is strictly
    worse than losing the diagnostic: the ticket keeps its slot and its
    reservation until the deadline hours later.
    """
    job = _job().model_copy(
        update={
            "slot_id": "longmem-0",
            "deadline": datetime.now(UTC) + timedelta(hours=1),
        }
    )
    platform = MagicMock()
    platform.fail_v9_confirmation_job = AsyncMock(
        side_effect=[
            PlatformError("v9 confirmation failure rejected (422): failure_class"),
            None,
        ]
    )
    worker = _confirmation_worker(
        platform,
        ConfirmationScorerError(
            "v9 confirmation execution rejected (422)",
            scorer_failure_class="longmem_seed_incomplete_ack",
            scorer_failure_status=0,
        ),
        job,
    )

    await worker._run_v9_confirmation_lane(slot_ids=["longmem-0"])

    assert platform.fail_v9_confirmation_job.await_count == 2
    first, second = platform.fail_v9_confirmation_job.await_args_list
    assert first.kwargs["failure_class"] == "longmem_seed_incomplete_ack"
    assert first.kwargs["failure_status"] == 0
    # The retry drops both diagnostics rather than guessing which one offended:
    # the coarse pair is what every Platform release has always accepted.
    assert second.kwargs["failure_class"] == "dittobench"
    assert second.kwargs["failure_status"] is None
    assert second.kwargs["failure_stage"] == "running_confirmation"


@pytest.mark.asyncio
async def test_worker_does_not_retry_a_hand_back_that_sent_no_scorer_class() -> None:
    """Only a forwarded class can be the thing Platform refused.

    Retrying any other rejection would double a hand-back that failed for an
    unrelated reason -- a stale timestamp, a signature, an outage -- and hide
    the real cause behind a second identical error.
    """
    job = _job().model_copy(
        update={
            "slot_id": "longmem-0",
            "deadline": datetime.now(UTC) + timedelta(hours=1),
        }
    )
    platform = MagicMock()
    platform.fail_v9_confirmation_job = AsyncMock(
        side_effect=PlatformError("v9 confirmation failure rejected (409)")
    )
    worker = _confirmation_worker(platform, DittobenchError("bad evidence"), job)

    await worker._run_v9_confirmation_lane(slot_ids=["longmem-0"])

    assert platform.fail_v9_confirmation_job.await_count == 1


@pytest.mark.asyncio
async def test_executor_stage_class_is_refused_with_a_nonzero_status() -> None:
    """A stage failure has no HTTP exchange, so a status would be fabricated.

    The admission gate must reject the pair outright rather than keeping the
    class and dropping the status: a scorer sending one is drifting from this
    contract, and silently repairing it would hide that.
    """
    job = _job().model_copy(update={"deadline": datetime.now(UTC) + timedelta(hours=1)})
    artifact = ArtifactResponse.model_validate(_artifact_payload())

    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(
            422,
            json={"error": "confirmation execution failed at runtime_close"},
            headers={
                "X-Ditto-Confirmation-Failure-Class": "longmem_exec_runtime_close",
                "X-Ditto-Confirmation-Failure-Status": "502",
            },
        )

    config = cast(
        Any,
        SimpleNamespace(
            dittobench_api_url="http://dittobench.test",
            dittobench_control_token="control-token",
        ),
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        client = DittobenchClient(config, http)
        with pytest.raises(DittobenchError) as raised:
            await client.execute_v9_confirmation(
                job=job,
                artifact=artifact,
                inference_session_id=_CONFIRMATION_SESSION.session_id,
            )

    # Rejected shape: a plain DittobenchError with no forwarded class at all.
    assert not isinstance(raised.value, ConfirmationScorerError)
    assert worker_module.confirmation_failure_class(raised.value) == "dittobench"


@pytest.mark.asyncio
async def test_execution_class_reaches_the_signed_hand_back() -> None:
    """The finest class the scorer can name must survive to the hand-back."""
    job = _job().model_copy(update={"deadline": datetime.now(UTC) + timedelta(hours=1)})
    artifact = ArtifactResponse.model_validate(_artifact_payload())
    slug = "longmem_eval_accounting_run_receipt_uncommitted"

    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(
            422,
            json={"error": "confirmation execution failed at dimension_execution"},
            headers={
                "X-Ditto-Confirmation-Failure-Class": slug,
                "X-Ditto-Confirmation-Failure-Status": "0",
            },
        )

    config = cast(
        Any,
        SimpleNamespace(
            dittobench_api_url="http://dittobench.test",
            dittobench_control_token="control-token",
        ),
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        client = DittobenchClient(config, http)
        with pytest.raises(ConfirmationScorerError) as raised:
            await client.execute_v9_confirmation(
                job=job,
                artifact=artifact,
                inference_session_id=_CONFIRMATION_SESSION.session_id,
            )

    assert worker_module.confirmation_failure_class(raised.value) == slug
    assert worker_module.confirmation_failure_status(raised.value) == 0


@pytest.mark.parametrize(
    ("error", "reason", "failure_class"),
    [
        (DittobenchError("bad evidence"), "execution_failed", "dittobench"),
        (
            worker_module.ValidatorInfrastructureError("local outage"),
            "infrastructure",
            "validator_infrastructure",
        ),
        # LeaseDeadlineError subclasses DittobenchError, so the MRO walk
        # classifies it there rather than falling through to "unclassified".
        (worker_module.LeaseDeadlineError("deadline"), "deadline", "dittobench"),
    ],
)
async def test_worker_hands_private_failure_back_with_typed_reason(
    error: Exception, reason: str, failure_class: str
) -> None:
    job = _job().model_copy(
        update={
            "slot_id": "longmem-0",
            "deadline": datetime.now(UTC) + timedelta(hours=1),
        }
    )
    platform = MagicMock()
    platform.request_v9_confirmation_job = AsyncMock(return_value=job)
    platform.get_v9_confirmation_artifact = AsyncMock(
        return_value=ArtifactResponse.model_validate(_artifact_payload())
    )
    platform.fail_v9_confirmation_job = AsyncMock()
    platform.submit_v9_confirmation_report = AsyncMock()
    dittobench = MagicMock()
    _configure_confirmation_session(dittobench)
    dittobench.v9_confirmation_readiness = AsyncMock(
        return_value=V9ConfirmationScorerReadiness(
            ready=True,
            profile_revision=_PROFILE_REVISION,
            profile_checksum=_PROFILE_CHECKSUM,
        )
    )
    dittobench.execute_v9_confirmation = AsyncMock(side_effect=error)
    worker = ValidatorWorker(
        config=cast(
            Any,
            SimpleNamespace(
                validator_hotkey=_HOTKEY,
                netuid=118,
                benchmark_capacity=1,
            ),
        ),
        platform=platform,
        dittobench=dittobench,
        chain=MagicMock(),
        keypair=MagicMock(),
    )

    await worker._run_v9_confirmation_lane(slot_ids=["longmem-0"])

    platform.fail_v9_confirmation_job.assert_awaited_once_with(
        job,
        reason=reason,
        failure_class=failure_class,
        failure_stage="running_confirmation",
        # None, not 0: every error in this table is classified from its Python
        # type, and a type-derived class has no scorer status behind it.
        failure_status=None,
    )
    platform.submit_v9_confirmation_report.assert_not_awaited()


async def test_worker_cancellation_hands_back_then_reraises() -> None:
    job = _job().model_copy(
        update={
            "slot_id": "longmem-0",
            "deadline": datetime.now(UTC) + timedelta(hours=1),
        }
    )
    execution_started = worker_module.asyncio.Event()

    async def never_finishes(**_kwargs: object) -> V9ConfirmationScorerResult:
        execution_started.set()
        await worker_module.asyncio.Event().wait()
        raise AssertionError("unreachable")

    platform = MagicMock()
    platform.request_v9_confirmation_job = AsyncMock(return_value=job)
    platform.get_v9_confirmation_artifact = AsyncMock(
        return_value=ArtifactResponse.model_validate(_artifact_payload())
    )
    platform.fail_v9_confirmation_job = AsyncMock()
    dittobench = MagicMock()
    _configure_confirmation_session(dittobench)
    dittobench.v9_confirmation_readiness = AsyncMock(
        return_value=V9ConfirmationScorerReadiness(
            ready=True,
            profile_revision=_PROFILE_REVISION,
            profile_checksum=_PROFILE_CHECKSUM,
        )
    )
    dittobench.execute_v9_confirmation = AsyncMock(side_effect=never_finishes)
    worker = ValidatorWorker(
        config=cast(
            Any,
            SimpleNamespace(
                validator_hotkey=_HOTKEY,
                netuid=118,
                benchmark_capacity=1,
            ),
        ),
        platform=platform,
        dittobench=dittobench,
        chain=MagicMock(),
        keypair=MagicMock(),
    )
    task = worker_module.asyncio.create_task(
        worker._run_v9_confirmation_lane(slot_ids=["longmem-0"])
    )
    await execution_started.wait()
    task.cancel()

    with pytest.raises(worker_module.asyncio.CancelledError):
        await task

    # Cancellation is not a diagnosable failure, so it reports no class.
    platform.fail_v9_confirmation_job.assert_awaited_once_with(
        job,
        reason="cancelled",
        failure_class=None,
        failure_stage=None,
        failure_status=None,
    )
