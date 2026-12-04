"""Validator platform client authentication tests."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import MagicMock
from uuid import UUID

import bittensor
import httpx
import pytest

from ditto.api_models.agent_status import AgentStatus
from ditto.api_models.coding import (
    CodingCapabilityCertificationReceipt,
    CodingRunManifest,
    CodingTaskEvidence,
)
from ditto.api_models.validator import (
    FAILURE_DETAIL_MAX_LENGTH,
    LEGACY_FAILURE_DETAIL_MAX_LENGTH,
    FailJobRequest,
    HarnessMemoryTelemetry,
    JobRequest,
    JobResponse,
    LedgerEntry,
    LedgerResponse,
    LedgerScoreProof,
    ScoreReport,
    ValidatorHeartbeatRequest,
)
from ditto.tests.validator.test_v9_reward_projection import (
    _entry as _v9_confirmed_entry,
)
from ditto.validator import signing
from ditto.validator.errors import (
    PlatformError,
    PlatformHeartbeatRequiredError,
    PlatformInfrastructureError,
    PlatformRetryLaterError,
)
from ditto.validator.platform import PlatformClient, last_job_decline_reason
from ditto.validator.signing import (
    artifact_signing_message,
    job_fail_signing_message,
    job_signing_message,
    ledger_signing_message,
    sign_coding_certification,
    sign_score,
    sign_score_payout,
    transcript_signing_message,
)

_SELECTION_VECTOR_PATH = (
    Path(__file__).parents[3]
    / "packages/dittobench-coding-contract/testdata/coding_selection_v1.json"
)
_ARTIFACT_VECTOR_PATH = (
    Path(__file__).parents[3]
    / "packages/dittobench-coding-contract/testdata/coding_artifact_capability_v1.json"
)
_EXECUTION_VECTOR_PATH = (
    Path(__file__).parents[3]
    / "packages/dittobench-coding-contract/testdata/coding_execution_plan_v1.json"
)
_AUTHORING_FREEZE_VECTOR_PATH = (
    Path(__file__).parents[3]
    / "packages/dittobench-coding-contract/testdata/coding_authoring_freeze_v1.json"
)
_GRADING_LEASE_VECTOR_PATH = (
    Path(__file__).parents[3]
    / "packages/dittobench-coding-contract/testdata/coding_grading_lease_v1.json"
)
_SHADOW_RESULT_VECTOR_PATH = (
    Path(__file__).parents[3]
    / "packages"
    / "dittobench-coding-contract"
    / "testdata"
    / "coding_shadow_result_submission_v1.json"
)
_SUPERVISOR_PATH = (
    Path(__file__).parents[3]
    / "packages"
    / "dittobench-coding-contract"
    / "testdata"
    / "coding_attempt_supervisor_v1.json"
)


def _authoring_response() -> dict[str, Any]:
    selection = json.loads(_SELECTION_VECTOR_PATH.read_text(encoding="utf-8"))
    artifacts = json.loads(_ARTIFACT_VECTOR_PATH.read_text(encoding="utf-8"))
    execution = json.loads(_EXECUTION_VECTOR_PATH.read_text(encoding="utf-8"))
    task = selection["task_version"]["payload"]
    return {
        "schema": "dittobench-coding-authoring-lease-v1",
        "coding_contract_version": 1,
        "weight_eligible": False,
        "ticket_id": artifacts["capabilities"][0]["ticket_id"],
        "ticket_deadline": artifacts["capabilities"][0]["ticket_deadline"],
        "coding_run_id": selection["run_manifest"]["coding_run_id"],
        "run_manifest_sha256": selection["run_authority"]["run_manifest_sha256"],
        "task_set_manifest_sha256": selection["run_manifest"][
            "task_set_manifest_sha256"
        ],
        "repository_epoch": task["repository_epoch"],
        "issue_sha256": task["issue_sha256"],
        "runtime_policy_sha256": task["runtime_policy_sha256"],
        "budgets_sha256": task["budgets_sha256"],
        "issue": selection["issue"],
        "runtime_policy": selection["runtime_policy"],
        "budgets": selection["budgets"],
        "runner_plan_sha256": execution["expected"]["runner_plan_sha256"],
        "runner_plan": execution["runner_plan"],
        "run_manifest": selection["run_manifest"],
        "capabilities": artifacts["capabilities"][:3],
    }


def _grading_vector() -> dict[str, Any]:
    return json.loads(_GRADING_LEASE_VECTOR_PATH.read_text(encoding="utf-8"))


def _shadow_result_vector() -> dict[str, Any]:
    return json.loads(_SHADOW_RESULT_VECTOR_PATH.read_text(encoding="utf-8"))


def _shadow_result_authority(
    vector: dict[str, Any],
) -> tuple[CodingRunManifest, list[CodingTaskEvidence]]:
    manifest = CodingRunManifest.model_validate_json(
        json.dumps(vector["authority"]["run_manifest"])
    )
    tasks = [
        CodingTaskEvidence.model_validate_json(json.dumps(item))
        for item in vector["authority"]["task_evidence"]
    ]
    return manifest, tasks


async def test_job_claim_is_fresh_and_signed_by_validator_hotkey() -> None:
    keypair = bittensor.Keypair.create_from_uri("//Alice")

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["X-Validator-Hotkey"] == keypair.ss58_address
        claim = JobRequest.model_validate(json.loads(request.content))
        message = job_signing_message(
            validator_hotkey=claim.validator_hotkey,
            nonce=claim.nonce,
            requested_at=claim.requested_at,
        )
        assert keypair.verify(message, bytes.fromhex(claim.signature))
        return httpx.Response(204)

    config = SimpleNamespace(
        platform_api_url="https://platform.test",
        validator_hotkey=keypair.ss58_address,
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        platform = PlatformClient(config, http, keypair)  # type: ignore[arg-type]
        assert await platform.request_job() is None


@pytest.mark.parametrize(
    ("header", "expected"),
    [
        ("allocator_busy", "allocator_busy"),
        ("no_candidate", "no_candidate"),
        (None, None),
        ("Not A Reason!", None),
        ("x" * 65, None),
    ],
)
async def test_job_claim_204_exposes_platforms_decline_reason(
    header: str | None, expected: str | None
) -> None:
    """The worker backs off differently for a busy allocator and an empty queue."""
    keypair = bittensor.Keypair.create_from_uri("//Alice")
    responses = [
        httpx.Response(
            204, headers={"X-Ditto-Decline-Reason": header} if header else {}
        ),
        httpx.Response(204),
    ]

    def handler(_request: httpx.Request) -> httpx.Response:
        return responses.pop(0)

    config = SimpleNamespace(
        platform_api_url="https://platform.test",
        validator_hotkey=keypair.ss58_address,
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        platform = PlatformClient(config, http, keypair)  # type: ignore[arg-type]
        assert await platform.request_job(slot_id="slot-0") is None
        assert last_job_decline_reason() == expected
        # Each call starts clean: a later bare 204 never inherits the reason.
        assert await platform.request_job(slot_id="slot-0") is None
        assert last_job_decline_reason() is None


@pytest.mark.parametrize(
    ("status", "expected"),
    [(428, PlatformHeartbeatRequiredError), (426, PlatformError)],
)
async def test_job_claim_types_the_stale_heartbeat_gate(
    status: int, expected: type[PlatformError]
) -> None:
    """Only 428 is the refreshable heartbeat gate; 426 still means upgrade."""
    keypair = bittensor.Keypair.create_from_uri("//Alice")

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, json={"detail": "gate"})

    config = SimpleNamespace(
        platform_api_url="https://platform.test",
        validator_hotkey=keypair.ss58_address,
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        platform = PlatformClient(config, http, keypair)  # type: ignore[arg-type]
        with pytest.raises(expected) as raised:
            await platform.request_job(slot_id="slot-0")
    assert (type(raised.value) is PlatformHeartbeatRequiredError) is (status == 428)


@pytest.mark.parametrize(
    ("retry_after", "expected_seconds"),
    [
        ("15", 15.0),
        ("2.5", 2.5),
        ("0", 1.0),
        ("9999", 120.0),
        (None, None),
        ("", None),
        ("Wed, 21 Oct 2015 07:28:00 GMT", None),
        ("-5", None),
        ("nan", None),
        ("inf", None),
    ],
)
async def test_job_claim_types_a_retry_later_refusal(
    retry_after: str | None, expected_seconds: float | None
) -> None:
    """Only a 503 with usable delta-seconds Retry-After is a retry-later."""
    keypair = bittensor.Keypair.create_from_uri("//Alice")
    headers = {} if retry_after is None else {"Retry-After": retry_after}

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            503, json={"detail": "dueling slice preparation pending"}, headers=headers
        )

    config = SimpleNamespace(
        platform_api_url="https://platform.test",
        validator_hotkey=keypair.ss58_address,
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        platform = PlatformClient(config, http, keypair)  # type: ignore[arg-type]
        with pytest.raises(PlatformError) as raised:
            await platform.request_job(slot_id="slot-0")
    if expected_seconds is None:
        assert type(raised.value) is PlatformError
    else:
        assert isinstance(raised.value, PlatformRetryLaterError)
        assert raised.value.retry_after_seconds == expected_seconds
        assert "dueling slice preparation pending" in str(raised.value)


async def test_confirmation_claim_types_a_retry_later_refusal() -> None:
    keypair = bittensor.Keypair.create_from_uri("//Alice")

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            503,
            json={"detail": "dueling slice preparation pending"},
            headers={"Retry-After": "15"},
        )

    config = SimpleNamespace(
        platform_api_url="https://platform.test",
        validator_hotkey=keypair.ss58_address,
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        platform = PlatformClient(config, http, keypair)  # type: ignore[arg-type]
        with pytest.raises(PlatformRetryLaterError) as raised:
            await platform.request_top5_confirmation_job(slot_id="slot-0")
    assert raised.value.retry_after_seconds == 15.0


async def test_job_claim_conflict_is_not_a_retry_later() -> None:
    """409 keeps its plain refusal even when it carries Retry-After."""
    keypair = bittensor.Keypair.create_from_uri("//Alice")

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            409, json={"detail": "stale"}, headers={"Retry-After": "5"}
        )

    config = SimpleNamespace(
        platform_api_url="https://platform.test",
        validator_hotkey=keypair.ss58_address,
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        platform = PlatformClient(config, http, keypair)  # type: ignore[arg-type]
        with pytest.raises(PlatformError) as raised:
            await platform.request_job(slot_id="slot-0")
    assert type(raised.value) is PlatformError


def _coding_certification_submit_args() -> tuple[
    UUID, int, UUID, str, CodingCapabilityCertificationReceipt, str
]:
    keypair = bittensor.Keypair.create_from_uri("//Alice")
    agent_id = UUID("11111111-1111-4111-8111-111111111111")
    vector = json.loads(
        (
            Path(__file__).parents[3]
            / "packages"
            / "dittobench-coding-contract"
            / "testdata"
            / "coding_certification_v1.json"
        ).read_text(encoding="utf-8")
    )
    receipt = CodingCapabilityCertificationReceipt.model_validate_json(
        json.dumps(vector["receipt"])
    )
    expected = vector["expected"]
    lease_id = UUID(expected["lease_id"])
    signature = sign_coding_certification(
        keypair,
        validator_hotkey=keypair.ss58_address,
        agent_id=agent_id,
        bench_version=expected["bench_version"],
        lease_id=lease_id,
        screened_image_sha256=expected["screened_image_sha256"],
        receipt=receipt,
    )
    return (
        agent_id,
        expected["bench_version"],
        lease_id,
        expected["screened_image_sha256"],
        receipt,
        signature,
    )


async def test_artifact_request_is_fresh_agent_bound_and_signed() -> None:
    keypair = bittensor.Keypair.create_from_uri("//Alice")
    agent_id = UUID("550e8400-e29b-41d4-a716-446655440000")

    def handler(request: httpx.Request) -> httpx.Response:
        nonce = UUID(request.headers["X-Validator-Artifact-Nonce"])
        requested_at = datetime.fromisoformat(
            request.headers["X-Validator-Artifact-Requested-At"]
        )
        message = artifact_signing_message(
            validator_hotkey=keypair.ss58_address,
            agent_id=agent_id,
            nonce=nonce,
            requested_at=requested_at,
        )
        assert keypair.verify(
            message,
            bytes.fromhex(request.headers["X-Validator-Artifact-Signature"]),
        )
        return httpx.Response(
            200,
            json={
                "agent_id": str(agent_id),
                "sha256": "ab" * 32,
                "download_url": "https://storage.test/artifact",
                "expires_at": datetime.now(UTC).isoformat(),
            },
        )

    config = SimpleNamespace(
        platform_api_url="https://platform.test",
        validator_hotkey=keypair.ss58_address,
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        response = await PlatformClient(
            config,  # type: ignore[arg-type]
            http,
            keypair,
        ).get_artifact(agent_id)

    assert response.agent_id == agent_id


async def test_report_ticket_failed_is_fresh_lease_bound_and_signed() -> None:
    keypair = bittensor.Keypair.create_from_uri("//Alice")
    agent_id = UUID("550e8400-e29b-41d4-a716-446655440000")
    deadline = datetime(2026, 7, 14, 12, 30, tzinfo=UTC)
    job = JobResponse(
        agent_id=agent_id,
        miner_hotkey="5MinerA" + "x" * 41,
        sha256="ab" * 32,
        deadline=deadline,
        seed=12345,
        dataset_sha256="cd" * 32,
        run_size="full",
    )

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/validator/job/fail")
        fail = FailJobRequest.model_validate(json.loads(request.content))
        assert fail.validator_hotkey == keypair.ss58_address
        assert fail.agent_id == agent_id
        assert fail.ticket_deadline == deadline
        assert fail.reason == "infrastructure"
        message = job_fail_signing_message(
            validator_hotkey=fail.validator_hotkey,
            agent_id=fail.agent_id,
            ticket_deadline=fail.ticket_deadline,
            nonce=fail.nonce,
            requested_at=fail.requested_at,
        )
        assert keypair.verify(message, bytes.fromhex(fail.signature))
        return httpx.Response(200, json={"agent_id": str(agent_id), "reopened": True})

    config = SimpleNamespace(
        platform_api_url="https://platform.test",
        validator_hotkey=keypair.ss58_address,
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        response = await PlatformClient(
            config,  # type: ignore[arg-type]
            http,
            keypair,
        ).report_ticket_failed(job, "infrastructure")

    assert response.agent_id == agent_id
    assert response.reopened is True


async def test_report_ticket_failed_carries_the_scorer_failure_code() -> None:
    # ditto-subnet#279 deliverable (1). `reason` is a three-value class chosen to
    # drive the platform's reissue policy, so it says how the platform should
    # respond and nothing about what happened. The validator knows which of the
    # five `_SANDBOX_INFRASTRUCTURE_CODES` fired; before this it threw the code
    # away and left only a host log line, which is why the ~60-minute `mnemo*`
    # killer was never identified. Now it reaches the ticket.
    keypair = bittensor.Keypair.create_from_uri("//Alice")
    agent_id = UUID("550e8400-e29b-41d4-a716-446655440000")
    job = JobResponse(
        agent_id=agent_id,
        miner_hotkey="5MinerA" + "x" * 41,
        sha256="ab" * 32,
        deadline=datetime(2026, 7, 14, 12, 30, tzinfo=UTC),
        seed=1,
        dataset_sha256="cd" * 32,
        run_size="full",
    )

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        assert body["failure_detail"] == "sandbox_network_unavailable"
        fail = FailJobRequest.model_validate(body)
        assert fail.failure_detail == "sandbox_network_unavailable"
        # Advisory, so it is deliberately outside the signed payload, exactly as
        # `reason` is. Signing it would have made an additive field a protocol
        # break with no security gained.
        message = job_fail_signing_message(
            validator_hotkey=fail.validator_hotkey,
            agent_id=fail.agent_id,
            ticket_deadline=fail.ticket_deadline,
            nonce=fail.nonce,
            requested_at=fail.requested_at,
        )
        assert keypair.verify(message, bytes.fromhex(fail.signature))
        return httpx.Response(200, json={"agent_id": str(agent_id), "reopened": True})

    config = SimpleNamespace(
        platform_api_url="https://platform.test",
        validator_hotkey=keypair.ss58_address,
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        response = await PlatformClient(
            config,  # type: ignore[arg-type]
            http,
            keypair,
        ).report_ticket_failed(job, "infrastructure", "sandbox_network_unavailable")

    assert response.reopened is True


async def test_report_without_a_detail_sends_no_new_key() -> None:
    # Backward compatibility from the sending side. A report with no detail must
    # be byte-identical to what this client sent before the field existed, so a
    # platform predating it sees no new key at all and cannot 422 the hand-back.
    # A rejected hand-back leaves the lease to expire silently, which is exactly
    # the ambiguity this whole change exists to remove.
    keypair = bittensor.Keypair.create_from_uri("//Alice")
    agent_id = UUID("550e8400-e29b-41d4-a716-446655440000")
    job = JobResponse(
        agent_id=agent_id,
        miner_hotkey="5MinerA" + "x" * 41,
        sha256="ab" * 32,
        deadline=datetime(2026, 7, 14, 12, 30, tzinfo=UTC),
        seed=1,
        dataset_sha256="cd" * 32,
        run_size="full",
    )
    seen: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        return httpx.Response(200, json={"agent_id": str(agent_id), "reopened": True})

    config = SimpleNamespace(
        platform_api_url="https://platform.test",
        validator_hotkey=keypair.ss58_address,
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        await PlatformClient(
            config,  # type: ignore[arg-type]
            http,
            keypair,
        ).report_ticket_failed(job, "scoring_error")

    assert "failure_detail" not in seen[0]
    assert set(seen[0]) == {
        "validator_hotkey",
        "agent_id",
        "ticket_deadline",
        "reason",
        "nonce",
        "requested_at",
        "signature",
    }


def _fail_job() -> JobResponse:
    return JobResponse(
        agent_id=UUID("550e8400-e29b-41d4-a716-446655440000"),
        miner_hotkey="5MinerA" + "x" * 41,
        sha256="ab" * 32,
        deadline=datetime(2026, 7, 14, 12, 30, tzinfo=UTC),
        seed=1,
        dataset_sha256="cd" * 32,
        run_size="full",
    )


async def test_a_long_detail_reaches_an_upgraded_platform_whole() -> None:
    # The forward case, and the point of the whole change: a validator carrying
    # the widened bound talking to a platform that has it too. The real
    # 2026-07-27 message, which the old 200-char cap cut at "inference r", must
    # arrive character for character.
    keypair = bittensor.Keypair.create_from_uri("//Alice")
    job = _fail_job()
    detail = (
        "DittobenchError: run 2b7c6b6c-ae45-493d-b8f5-b1a4a6ff8b3a failed: "
        "harness exhausted its inference allowance: agent-attributable "
        "inference decline: the platform rejected 81 of the harness's "
        "inference request(s) outright, before reserving any capacity"
    )
    assert len(detail) > LEGACY_FAILURE_DETAIL_MAX_LENGTH
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        seen.append(body["failure_detail"])
        # Validated through the real wire model, so the length bound is the
        # actual one and not the test's opinion of it.
        assert FailJobRequest.model_validate(body).failure_detail == detail
        return httpx.Response(
            200, json={"agent_id": str(job.agent_id), "reopened": True}
        )

    config = SimpleNamespace(
        platform_api_url="https://platform.test",
        validator_hotkey=keypair.ss58_address,
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        response = await PlatformClient(
            config,  # type: ignore[arg-type]
            http,
            keypair,
        ).report_ticket_failed(job, "infrastructure", detail)

    assert response.reopened is True
    # One request. No retry fires when nothing rejects the detail.
    assert seen == [detail]
    assert seen[0].endswith("before reserving any capacity")


async def test_a_long_detail_is_not_replayed_on_legacy_422() -> None:
    # A rolling old Platform may reject the widened detail. Replaying a mutated
    # failure report would still be an automatic retry, so the validator parks
    # locally and lets the lease expire with the original request as evidence.
    keypair = bittensor.Keypair.create_from_uri("//Alice")
    job = _fail_job()
    detail = "D" * (LEGACY_FAILURE_DETAIL_MAX_LENGTH * 3)
    seen: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        seen.append(body)
        return httpx.Response(422, text="string_too_long")

    config = SimpleNamespace(
        platform_api_url="https://platform.test",
        validator_hotkey=keypair.ss58_address,
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        with pytest.raises(PlatformError):
            await PlatformClient(
                config,  # type: ignore[arg-type]
                http,
                keypair,
            ).report_ticket_failed(job, "infrastructure", detail)

    assert len(seen) == 1
    assert len(seen[0]["failure_detail"]) > LEGACY_FAILURE_DETAIL_MAX_LENGTH


async def test_a_short_detail_is_not_retried_on_422() -> None:
    # The retry is a targeted skew workaround, not a general one. A 422 on a
    # detail already inside the legacy bound cannot be about length, so
    # re-sending it would burn a round trip to get the same answer. It stays a
    # single attempt and a typed error, exactly as before this change.
    keypair = bittensor.Keypair.create_from_uri("//Alice")
    job = _fail_job()
    attempts = 0

    def handler(_: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        return httpx.Response(422, text="some other validation failure")

    config = SimpleNamespace(
        platform_api_url="https://platform.test",
        validator_hotkey=keypair.ss58_address,
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        with pytest.raises(PlatformError):
            await PlatformClient(
                config,  # type: ignore[arg-type]
                http,
                keypair,
            ).report_ticket_failed(job, "scoring_error", "sandbox_oom")

    assert attempts == 1


async def test_a_detail_at_the_widened_cap_is_sent_unmodified() -> None:
    # The boundary. Exactly at the cap is legal and must not be trimmed,
    # re-marked, or otherwise touched on the way out.
    keypair = bittensor.Keypair.create_from_uri("//Alice")
    job = _fail_job()
    detail = "q" * FAILURE_DETAIL_MAX_LENGTH
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        seen.append(body["failure_detail"])
        return httpx.Response(
            200, json={"agent_id": str(job.agent_id), "reopened": True}
        )

    config = SimpleNamespace(
        platform_api_url="https://platform.test",
        validator_hotkey=keypair.ss58_address,
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        await PlatformClient(
            config,  # type: ignore[arg-type]
            http,
            keypair,
        ).report_ticket_failed(job, "scoring_error", detail)

    assert seen == [detail]
    assert len(seen[0]) == FAILURE_DETAIL_MAX_LENGTH


async def test_report_ticket_failed_raises_typed_error_on_rejection() -> None:
    keypair = bittensor.Keypair.create_from_uri("//Alice")
    job = JobResponse(
        agent_id=UUID("550e8400-e29b-41d4-a716-446655440000"),
        miner_hotkey="5MinerA" + "x" * 41,
        sha256="ab" * 32,
        deadline=datetime(2026, 7, 14, 12, 30, tzinfo=UTC),
        seed=1,
        dataset_sha256="cd" * 32,
        run_size="full",
    )

    def handler(_: httpx.Request) -> httpx.Response:
        # An old platform without the endpoint answers 404; the client surfaces a
        # typed PlatformError that the worker treats as best-effort.
        return httpx.Response(404, text="not found")

    config = SimpleNamespace(
        platform_api_url="https://platform.test",
        validator_hotkey=keypair.ss58_address,
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        with pytest.raises(PlatformError):
            await PlatformClient(
                config,  # type: ignore[arg-type]
                http,
                keypair,
            ).report_ticket_failed(job, "scoring_error")


@pytest.mark.parametrize(
    "invalid_image_fields",
    [
        {"screened_image_url": "https://storage.test/image.tar"},
        {
            "screened_image_url": "",
            "screened_image_sha256": "12" * 32,
            "screened_image_size_bytes": 123,
            "screened_image_id": "sha256:" + "34" * 32,
            "screened_image_ref": "ditto-screen/agent:latest",
        },
    ],
)
async def test_invalid_artifact_image_contract_is_a_typed_platform_error(
    invalid_image_fields: dict[str, object],
) -> None:
    keypair = bittensor.Keypair.create_from_uri("//Alice")
    agent_id = UUID("550e8400-e29b-41d4-a716-446655440000")

    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "agent_id": str(agent_id),
                "sha256": "ab" * 32,
                "download_url": "https://storage.test/artifact",
                "expires_at": datetime.now(UTC).isoformat(),
                **invalid_image_fields,
            },
        )

    config = SimpleNamespace(
        platform_api_url="https://platform.test",
        validator_hotkey=keypair.ss58_address,
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        with pytest.raises(PlatformError, match="artifact response was invalid"):
            await PlatformClient(config, http, keypair).get_artifact(agent_id)  # type: ignore[arg-type]


async def test_ledger_request_is_fresh_and_signed() -> None:
    keypair = bittensor.Keypair.create_from_uri("//Alice")

    def handler(request: httpx.Request) -> httpx.Response:
        nonce = UUID(request.headers["X-Validator-Ledger-Nonce"])
        requested_at = datetime.fromisoformat(
            request.headers["X-Validator-Ledger-Requested-At"]
        )
        message = ledger_signing_message(
            validator_hotkey=keypair.ss58_address,
            nonce=nonce,
            requested_at=requested_at,
        )
        assert keypair.verify(
            message,
            bytes.fromhex(request.headers["X-Validator-Ledger-Signature"]),
        )
        return httpx.Response(
            200,
            json={
                "entries": [],
                "count": 0,
                "generated_at": datetime.now(UTC).isoformat(),
                "stale": False,
                "age_seconds": 0,
            },
        )

    config = SimpleNamespace(
        platform_api_url="https://platform.test",
        validator_hotkey=keypair.ss58_address,
        netuid=118,
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        response = await PlatformClient(
            config,  # type: ignore[arg-type]
            http,
            keypair,
        ).get_ledger()

    assert response.entries == []


async def test_router_ledger_request_is_fresh_and_signed() -> None:
    """``get_router_ledger`` uses the identical proof-of-possession as the memory
    ledger, and parses a shadow ledger whose real number rides shadow_composite.
    """
    keypair = bittensor.Keypair.create_from_uri("//Alice")
    seen: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["path"] = request.url.path
        nonce = UUID(request.headers["X-Validator-Ledger-Nonce"])
        requested_at = datetime.fromisoformat(
            request.headers["X-Validator-Ledger-Requested-At"]
        )
        message = ledger_signing_message(
            validator_hotkey=keypair.ss58_address,
            nonce=nonce,
            requested_at=requested_at,
        )
        assert keypair.verify(
            message,
            bytes.fromhex(request.headers["X-Validator-Ledger-Signature"]),
        )
        return httpx.Response(
            200,
            json={
                "entries": [
                    {
                        "miner_hotkey": _HOTKEY,
                        "agent_id": "550e8400-e29b-41d4-a716-446655440000",
                        "router_contract_version": 1,
                        "weight_eligible": False,
                        "combined_score": 0.0,
                        "shadow_composite": 0.51,
                        "harnesses": [
                            {
                                "harness": "claude_code",
                                "operational": True,
                                "floor_pass": True,
                                "efficiency": 0.51,
                                "upstream_token_cost_micros": 4242,
                            }
                        ],
                        "first_seen": datetime.now(UTC).isoformat(),
                    }
                ],
                "count": 1,
                "generated_at": datetime.now(UTC).isoformat(),
                "stale": False,
            },
        )

    config = SimpleNamespace(
        platform_api_url="https://platform.test",
        validator_hotkey=keypair.ss58_address,
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        ledger = await PlatformClient(
            config,  # type: ignore[arg-type]
            http,
            keypair,
        ).get_router_ledger()

    assert seen["path"].endswith("/scoring/router-ledger")
    (entry,) = ledger.entries
    assert entry.weight_eligible is False
    assert entry.combined_score == 0.0
    assert entry.shadow_composite == pytest.approx(0.51)


async def test_router_ledger_non_200_raises_platform_error() -> None:
    keypair = bittensor.Keypair.create_from_uri("//Alice")

    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(503, text="scorer relay down")

    config = SimpleNamespace(
        platform_api_url="https://platform.test",
        validator_hotkey=keypair.ss58_address,
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        with pytest.raises(PlatformError, match="router ledger rejected"):
            await PlatformClient(config, http, keypair).get_router_ledger()  # type: ignore[arg-type]


def _signed_ledger_payload(
    *, bench_version: int, agent_id: UUID, miner_hotkey: str
) -> dict[str, object]:
    deadline = datetime(2026, 8, 10, 12, 30, tzinfo=UTC)
    keypairs = [
        bittensor.Keypair.create_from_uri(f"//PlatformLedger{i}") for i in range(3)
    ]
    proofs: list[LedgerScoreProof] = []
    for index, (keypair, composite) in enumerate(
        zip(keypairs, (0.4, 0.6, 0.8), strict=True)
    ):
        run_id = f"run_{index}"
        transcript = "cd" * 32
        base_evidence = "ef" * 32 if bench_version == 9 else None
        signature = sign_score(
            keypair,
            validator_hotkey=keypair.ss58_address,
            agent_id=agent_id,
            ticket_deadline=deadline,
            run_id=run_id,
            composite=composite,
            seed=index,
            bench_version=bench_version,
            transcript_sha256=transcript,
            base_evidence_sha256=base_evidence,
        )
        proofs.append(
            LedgerScoreProof(
                validator_hotkey=keypair.ss58_address,
                run_id=run_id,
                composite=composite,
                seed=index,
                bench_version=bench_version,
                ticket_deadline=deadline,
                transcript_sha256=transcript,
                base_evidence_sha256=base_evidence,
                signature=signature,
            )
        )
    median = proofs[1]
    return LedgerEntry(
        miner_hotkey=miner_hotkey,
        agent_id=agent_id,
        composite=median.composite,
        n=114,
        first_seen=deadline,
        sha256="ab" * 32,
        size_bytes=1024,
        run_id=median.run_id,
        seed=median.seed,
        validator_hotkey=median.validator_hotkey,
        bench_version=bench_version,
        signature=median.signature,
        score_proofs=proofs,
        status=AgentStatus.SCORED,
    ).model_dump(mode="json")


async def test_ledger_accepts_mixed_verified_v8_and_v9_rows() -> None:
    keypair = bittensor.Keypair.create_from_uri("//Alice")
    v8_id = UUID("550e8400-e29b-41d4-a716-446655440000")
    v9_id = UUID("650e8400-e29b-41d4-a716-446655440000")
    entries = [
        _signed_ledger_payload(
            bench_version=8, agent_id=v8_id, miner_hotkey="5MinerV8" + "x" * 40
        ),
        _signed_ledger_payload(
            bench_version=9, agent_id=v9_id, miner_hotkey="5MinerV9" + "x" * 40
        ),
    ]

    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "entries": entries,
                "count": len(entries),
                "generated_at": datetime.now(UTC).isoformat(),
                "stale": False,
                "age_seconds": 0,
            },
        )

    config = SimpleNamespace(
        platform_api_url="https://platform.test",
        validator_hotkey=keypair.ss58_address,
        netuid=118,
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        ledger = await PlatformClient(config, http, keypair).get_ledger()  # type: ignore[arg-type]

    assert [entry.agent_id for entry in ledger.entries] == [v8_id, v9_id]
    assert [entry.bench_version for entry in ledger.entries] == [8, 9]


@pytest.mark.parametrize("bench_version", [None, 1, 6, 7, 9])
async def test_ledger_rejects_entry_without_verifiable_quorum_receipts(
    bench_version: int | None,
) -> None:
    keypair = bittensor.Keypair.create_from_uri("//Alice")
    agent_id = UUID("550e8400-e29b-41d4-a716-446655440000")

    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "entries": [
                    {
                        "miner_hotkey": _HOTKEY,
                        "agent_id": str(agent_id),
                        "composite": 0.9,
                        "n": 114,
                        "first_seen": datetime.now(UTC).isoformat(),
                        "sha256": "ab" * 32,
                        "size_bytes": 1024,
                        "run_id": "run_1",
                        "seed": 42,
                        "validator_hotkey": keypair.ss58_address,
                        "bench_version": bench_version,
                        "signature": "cd" * 64,
                        "score_proofs": [],
                        "status": "scored",
                    }
                ],
                "count": 1,
                "generated_at": datetime.now(UTC).isoformat(),
                "stale": False,
                "age_seconds": 0,
            },
        )

    config = SimpleNamespace(
        platform_api_url="https://platform.test",
        validator_hotkey=keypair.ss58_address,
        netuid=118,
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        with pytest.raises(PlatformError, match="score proof verification failed"):
            await PlatformClient(config, http, keypair).get_ledger()  # type: ignore[arg-type]


_HELD_ID = UUID("00000000-0000-4000-8000-0000000000a1")
_RUNNER_UP_ID = UUID("00000000-0000-4000-8000-0000000000b2")


def _provisional_ledger_payload(provisional: dict[str, Any]) -> dict[str, Any]:
    """A protocol-28 epoch pin: one verified payable runner-up plus a held
    crown incumbent served only as ``provisional_incumbent``."""
    runner_up = _signed_ledger_payload(
        bench_version=12, agent_id=_RUNNER_UP_ID, miner_hotkey="5Runner" + "x" * 41
    )
    return {
        "entries": [runner_up],
        "count": 1,
        "generated_at": datetime.now(UTC).isoformat(),
        "stale": False,
        "age_seconds": 0,
        "active_bench_version": 12,
        "epoch_index": 25029,
        "pinned_block": 9033831,
        "crown_mode": "incumbent",
        "crown_incumbent_agent_id": str(provisional["agent_id"]),
        "provisional_incumbent": provisional,
        "reward_eligibility_mode": "enforce",
    }


def _held() -> dict[str, Any]:
    return _signed_ledger_payload(
        bench_version=12, agent_id=_HELD_ID, miner_hotkey="5Held" + "x" * 43
    )


async def _get_ledger(payload: dict[str, Any]) -> LedgerResponse:
    keypair = bittensor.Keypair.create_from_uri("//Alice")

    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=payload)

    config = SimpleNamespace(
        platform_api_url="https://platform.test",
        validator_hotkey=keypair.ss58_address,
        netuid=118,
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        return await PlatformClient(config, http, keypair).get_ledger()  # type: ignore[arg-type]


def _without_proofs(held: dict[str, Any]) -> None:
    held["score_proofs"] = []


def _below_receipt_contract(held: dict[str, Any]) -> None:
    held["score_proofs"] = []
    held["bench_version"] = None


def _below_quorum(held: dict[str, Any]) -> None:
    held["score_proofs"] = held["score_proofs"][:2]


def _forged_signature(held: dict[str, Any]) -> None:
    # The served row still matches its median receipt field for field; only
    # the signature over that receipt is not the validator's.
    held["score_proofs"][1]["signature"] = "cd" * 64
    held["signature"] = "cd" * 64


def _inflated_composite(held: dict[str, Any]) -> None:
    held["composite"] = 0.99


def _bound_to_another_row(held: dict[str, Any]) -> None:
    # Genuine receipts, but signed for a different agent on the same ledger.
    other = _signed_ledger_payload(
        bench_version=12, agent_id=_RUNNER_UP_ID, miner_hotkey=held["miner_hotkey"]
    )
    held.update({**other, "agent_id": held["agent_id"]})


def _bound_to_another_lease(held: dict[str, Any]) -> None:
    # Each receipt is signed over its exact ticket deadline, the lease the
    # score was produced under; replaying it under another epoch's lease must
    # break the signature.
    for proof in held["score_proofs"]:
        deadline = datetime.fromisoformat(proof["ticket_deadline"])
        proof["ticket_deadline"] = (deadline + timedelta(days=1)).isoformat()


def _bound_to_another_validator(held: dict[str, Any]) -> None:
    # The median receipt claims a validator hotkey that did not sign it.
    impostor = bittensor.Keypair.create_from_uri("//PlatformLedgerImpostor")
    held["score_proofs"][1]["validator_hotkey"] = impostor.ss58_address
    held["validator_hotkey"] = impostor.ss58_address


def _duplicate_validator(held: dict[str, Any]) -> None:
    held["score_proofs"][0] = dict(held["score_proofs"][1])


def _relabelled_bench_version(held: dict[str, Any]) -> None:
    # Genuine v12 receipts relabelled as another benchmark contract.
    held["bench_version"] = 11
    for proof in held["score_proofs"]:
        proof["bench_version"] = 11


def _with_payout_receipts(entry: dict[str, Any], *, netuid: int) -> dict[str, Any]:
    """Attach a valid payout receipt (#2661) to every proof of one entry."""
    signers = {
        kp.ss58_address: kp
        for kp in (
            bittensor.Keypair.create_from_uri(f"//PlatformLedger{i}") for i in range(3)
        )
    }
    proofs = []
    for proof in entry["score_proofs"]:
        receipt = sign_score_payout(
            signers[proof["validator_hotkey"]],
            netuid=netuid,
            validator_hotkey=proof["validator_hotkey"],
            agent_id=UUID(str(entry["agent_id"])),
            ticket_deadline=datetime.fromisoformat(proof["ticket_deadline"]),
            run_id=proof["run_id"],
            miner_hotkey=entry["miner_hotkey"],
            n=entry["n"],
        )
        proofs.append({**proof, "n": entry["n"], "payout_signature": receipt})
    return {**entry, "score_proofs": proofs}


@pytest.mark.parametrize("served_netuid", [118, 1])
async def test_enforced_payout_floor_uses_the_configured_netuid(
    monkeypatch: pytest.MonkeyPatch, served_netuid: int
) -> None:
    """With the floor set, ``get_ledger`` checks every row, the provisional
    incumbent included, against the validator's own configured netuid (118)."""
    monkeypatch.setattr(signing, "MIN_PAYOUT_RECEIPT_BENCH_VERSION", 12)
    payload = _provisional_ledger_payload(
        _with_payout_receipts(_held(), netuid=served_netuid)
    )
    payload["entries"] = [
        _with_payout_receipts(entry, netuid=served_netuid)
        for entry in payload["entries"]
    ]

    if served_netuid == 118:
        ledger = await _get_ledger(payload)
        assert ledger.provisional_incumbent is not None
        assert ledger.entries[0].score_proofs[0].payout_signature is not None
    else:
        with pytest.raises(PlatformError, match="score proof verification failed"):
            await _get_ledger(payload)


_THIEF = "5Thief" + "x" * 42


async def test_enforced_payout_floor_rejects_a_rebound_miner_hotkey(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(signing, "MIN_PAYOUT_RECEIPT_BENCH_VERSION", 12)
    payload = _provisional_ledger_payload(_with_payout_receipts(_held(), netuid=118))
    payload["entries"] = [
        _with_payout_receipts(entry, netuid=118) | {"miner_hotkey": _THIEF}
        for entry in payload["entries"]
    ]

    with pytest.raises(PlatformError, match="score proof verification failed"):
        await _get_ledger(payload)


async def test_unset_payout_floor_accepts_a_ledger_without_receipts() -> None:
    assert signing.MIN_PAYOUT_RECEIPT_BENCH_VERSION is None
    ledger = await _get_ledger(_provisional_ledger_payload(_held()))
    assert ledger.entries[0].score_proofs[0].payout_signature is None


async def test_ledger_accepts_verified_provisional_incumbent() -> None:
    ledger = await _get_ledger(_provisional_ledger_payload(_held()))

    assert ledger.provisional_incumbent is not None
    assert ledger.provisional_incumbent.agent_id == _HELD_ID
    assert ledger.crown_incumbent_agent_id == _HELD_ID
    assert [entry.agent_id for entry in ledger.entries] == [_RUNNER_UP_ID]


@pytest.mark.parametrize(
    "tamper",
    [
        _without_proofs,
        _below_receipt_contract,
        _below_quorum,
        _forged_signature,
        _inflated_composite,
        _bound_to_another_row,
        _bound_to_another_lease,
        _bound_to_another_validator,
        _duplicate_validator,
        _relabelled_bench_version,
    ],
)
async def test_ledger_rejects_provisional_incumbent_without_verifiable_proof(
    tamper: Any,
) -> None:
    """#2576: the held incumbent is never paid but still decides the crown,
    tail and score-ceiling cohort, so an unverifiable one rejects the whole
    ledger exactly as an unverifiable payable row does."""
    held = _held()
    tamper(held)

    with pytest.raises(PlatformError, match="score proof verification failed") as exc:
        await _get_ledger(_provisional_ledger_payload(held))
    assert str(_HELD_ID) in str(exc.value)


async def test_v9_enforce_ledger_accepts_confirmed_provisional_incumbent() -> None:
    held = _v9_confirmed_entry().model_dump(mode="json")
    payload = {
        **_provisional_ledger_payload(held),
        "entries": [],
        "count": 0,
        "v9_confirmation_mode": "enforce",
    }

    ledger = await _get_ledger(payload)

    assert ledger.provisional_incumbent is not None
    assert ledger.provisional_incumbent.v9_confirmation is not None


async def test_v9_enforce_ledger_rejects_unconfirmed_provisional_incumbent() -> None:
    held = _v9_confirmed_entry().model_dump(mode="json")
    del held["v9_confirmation"]
    payload = {
        **_provisional_ledger_payload(held),
        "entries": [],
        "count": 0,
        "v9_confirmation_mode": "enforce",
    }

    with pytest.raises(PlatformError, match="without full confirmation"):
        await _get_ledger(payload)


async def test_ledger_rejects_provisional_v9_receipt_without_enforce_marker() -> None:
    held = _v9_confirmed_entry().model_dump(mode="json")
    payload = {**_provisional_ledger_payload(held), "entries": [], "count": 0}

    with pytest.raises(PlatformError, match="without enforce marker"):
        await _get_ledger(payload)


_HOTKEY = "5GrwvaEF5zXb26Fz9rcQpDWS57CtERHpNehXCPcNoHGKutQY"


def _config() -> MagicMock:
    config = MagicMock()
    config.platform_api_url = "https://platform.example"
    config.validator_hotkey = _HOTKEY
    return config


def _request() -> ValidatorHeartbeatRequest:
    return ValidatorHeartbeatRequest(
        validator_hotkey=_HOTKEY,
        software_version="0.1.0",
        protocol_version=1,
        code_digest="ab" * 32,
        state="running_benchmark",
        timestamp=1_752_443_200,
        signature="cd" * 64,
    )


async def test_submit_heartbeat_posts_signed_contract() -> None:
    captured: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["header"] = request.headers["X-Validator-Hotkey"]
        captured["body"] = request.read()
        return httpx.Response(
            200,
            json={"accepted": True, "seen_at": datetime.now(UTC).isoformat()},
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        response = await PlatformClient(_config(), http, MagicMock()).submit_heartbeat(
            _request()
        )

    assert response.accepted is True
    assert captured["url"] == "https://platform.example/api/v1/validator/heartbeat"
    assert captured["header"] == _HOTKEY
    assert b'"software_version":"0.1.0"' in captured["body"]


async def test_submit_heartbeat_surfaces_rejection() -> None:
    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(401, text="no")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        with pytest.raises(PlatformError, match=r"heartbeat rejected \(401\)"):
            await PlatformClient(_config(), http, MagicMock()).submit_heartbeat(
                _request()
            )


async def test_exchange_inference_grant_preserves_ticket_route_identity() -> None:
    keypair = bittensor.Keypair.create_from_uri("//Alice")
    grant_id = UUID("00000000-0000-0000-0000-000000000001")
    expires_at = datetime.now(UTC)

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/v1/inference/exchange"
        return httpx.Response(
            200,
            headers={
                "X-Ditto-Request-Budget": "8192",
                "X-Ditto-Token-Budget": "75000000",
                "X-Ditto-Embedding-Request-Budget": "100000",
                "X-Ditto-Embedding-Token-Budget": "1000000000",
                "X-Ditto-Max-Output-Tokens": "8192",
            },
            json={
                "grant_id": str(grant_id),
                "bearer": "b" * 32,
                "proxy_url": "https://platform.test/api/v1/inference/chat/completions",
                "expires_at": expires_at.isoformat(),
                "generation": 1,
                "provider": "WandB",
                "profile_revision": "openrouter-route-wandb-v1",
                "model": "openai/gpt-oss-20b",
            },
        )

    config = SimpleNamespace(
        platform_api_url="https://platform.test",
        validator_hotkey=keypair.ss58_address,
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        response = await PlatformClient(
            cast(Any, config),
            http,
            keypair,
        ).exchange_inference_grant(
            grant_id,
            "A" * 43,
            "https://platform.test/api/v1/inference/exchange",
        )

    assert response.provider == "WandB"
    assert response.model == "openai/gpt-oss-20b"
    assert response.request_budget == 8192
    assert response.token_budget == 75_000_000
    assert response.embedding_request_budget == 100_000
    assert response.embedding_token_budget == 1_000_000_000
    assert response.max_output_tokens == 8192


async def test_exchange_inference_grant_prefers_json_budget_evidence() -> None:
    keypair = bittensor.Keypair.create_from_uri("//Alice")
    grant_id = UUID("00000000-0000-0000-0000-000000000001")
    expires_at = datetime.now(UTC)

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/v1/inference/exchange"
        return httpx.Response(
            200,
            json={
                "grant_id": str(grant_id),
                "bearer": "b" * 32,
                "proxy_url": "https://platform.test/api/v1/inference/chat/completions",
                "expires_at": expires_at.isoformat(),
                "generation": 1,
                "provider": "WandB",
                "profile_revision": "openrouter-route-wandb-v1",
                "model": "openai/gpt-oss-20b",
                "request_budget": 8192,
                "token_budget": 75_000_000,
                "embedding_request_budget": 100_000,
                "embedding_token_budget": 1_000_000_000,
                "max_output_tokens": 8192,
            },
        )

    config = SimpleNamespace(
        platform_api_url="https://platform.test",
        validator_hotkey=keypair.ss58_address,
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        response = await PlatformClient(
            cast(Any, config),
            http,
            keypair,
        ).exchange_inference_grant(
            grant_id,
            "A" * 43,
            "https://platform.test/api/v1/inference/exchange",
        )

    assert response.request_budget == 8192
    assert response.token_budget == 75_000_000
    assert response.embedding_request_budget == 100_000
    assert response.embedding_token_budget == 1_000_000_000
    assert response.max_output_tokens == 8192


async def _exchange_with(headers: dict[str, str], extra_json: dict[str, object]) -> Any:
    keypair = bittensor.Keypair.create_from_uri("//Alice")
    grant_id = UUID("00000000-0000-0000-0000-000000000001")

    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers=headers,
            json={
                "grant_id": str(grant_id),
                "bearer": "b" * 32,
                "proxy_url": "https://platform.test/api/v1/inference/chat/completions",
                "expires_at": datetime.now(UTC).isoformat(),
                "generation": 1,
                "request_budget": 8192,
                "token_budget": 75_000_000,
                "embedding_request_budget": 100_000,
                "embedding_token_budget": 1_000_000_000,
                "max_output_tokens": 8192,
                **extra_json,
            },
        )

    config = SimpleNamespace(
        platform_api_url="https://platform.test",
        validator_hotkey=keypair.ss58_address,
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        return await PlatformClient(
            cast(Any, config), http, keypair
        ).exchange_inference_grant(
            grant_id,
            "A" * 43,
            "https://platform.test/api/v1/inference/exchange",
        )


async def test_exchange_inference_grant_reads_the_cost_ceiling() -> None:
    from_json = await _exchange_with(
        {},
        {"cost_ceiling_microusd": 2_500_000, "cost_ceiling_mode": "enforce"},
    )
    assert from_json.cost_ceiling_microusd == 2_500_000
    assert from_json.cost_ceiling_mode == "enforce"

    # Body fields win; headers are only the fallback for a body without them.
    from_headers = await _exchange_with(
        {
            "X-Ditto-Cost-Ceiling-Microusd": "1000",
            "X-Ditto-Cost-Ceiling-Mode": "shadow",
        },
        {},
    )
    assert from_headers.cost_ceiling_microusd == 1000
    assert from_headers.cost_ceiling_mode == "shadow"


@pytest.mark.parametrize(
    "half",
    [{"cost_ceiling_mode": "enforce"}, {"cost_ceiling_microusd": 2_500_000}],
)
async def test_exchange_inference_grant_heals_half_a_cost_ceiling(
    half: dict[str, object],
) -> None:
    """Half a ceiling in the body comes from the headers, or not at all."""
    healed = await _exchange_with(
        {
            "X-Ditto-Cost-Ceiling-Microusd": "1000",
            "X-Ditto-Cost-Ceiling-Mode": "enforce",
        },
        half,
    )
    assert healed.cost_ceiling_microusd == 1000
    assert healed.cost_ceiling_mode == "enforce"

    dropped = await _exchange_with({}, half)
    assert dropped.cost_ceiling_microusd is None
    assert dropped.cost_ceiling_mode is None
    assert dropped.request_budget == 8192


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"X-Ditto-Cost-Ceiling-Microusd": "1000"},
        {"X-Ditto-Cost-Ceiling-Mode": "enforce"},
        {
            "X-Ditto-Cost-Ceiling-Microusd": "lots",
            "X-Ditto-Cost-Ceiling-Mode": "enforce",
        },
        {
            "X-Ditto-Cost-Ceiling-Microusd": "1000",
            "X-Ditto-Cost-Ceiling-Mode": "enforced",
        },
        {
            "X-Ditto-Cost-Ceiling-Microusd": "0",
            "X-Ditto-Cost-Ceiling-Mode": "enforce",
        },
        {
            "X-Ditto-Cost-Ceiling-Microusd": str(1 << 64),
            "X-Ditto-Cost-Ceiling-Mode": "enforce",
        },
        # int() would take each of these; a body integer could not be any.
        {
            "X-Ditto-Cost-Ceiling-Microusd": "+1000",
            "X-Ditto-Cost-Ceiling-Mode": "enforce",
        },
        {
            "X-Ditto-Cost-Ceiling-Microusd": "1_000",
            "X-Ditto-Cost-Ceiling-Mode": "enforce",
        },
        {
            "X-Ditto-Cost-Ceiling-Microusd": "1000 ",
            "X-Ditto-Cost-Ceiling-Mode": "enforce",
        },
    ],
)
async def test_exchange_inference_grant_drops_an_unusable_cost_ceiling(
    headers: dict[str, str],
) -> None:
    """A missing or malformed ceiling leaves the broker unarmed, never broken."""
    response = await _exchange_with(headers, {})
    assert response.cost_ceiling_microusd is None
    assert response.cost_ceiling_mode is None
    assert response.request_budget == 8192


@pytest.mark.parametrize(
    "malformed",
    [
        {"cost_ceiling_microusd": 0, "cost_ceiling_mode": "enforce"},
        {"cost_ceiling_microusd": 1 << 64, "cost_ceiling_mode": "enforce"},
        {"cost_ceiling_microusd": True, "cost_ceiling_mode": "enforce"},
        {"cost_ceiling_microusd": "1000", "cost_ceiling_mode": "enforce"},
        {"cost_ceiling_microusd": 1000, "cost_ceiling_mode": "enforced"},
        {"cost_ceiling_microusd": 1000, "cost_ceiling_mode": 3},
        {"cost_ceiling_microusd": 1000, "cost_ceiling_mode": []},
        {"cost_ceiling_microusd": 1000, "cost_ceiling_mode": {"mode": "enforce"}},
        {"cost_ceiling_microusd": [1000], "cost_ceiling_mode": "enforce"},
    ],
)
async def test_exchange_inference_grant_survives_a_malformed_body_ceiling(
    malformed: dict[str, object],
) -> None:
    """A bad body ceiling is healed from the headers or dropped, never fatal."""
    healed = await _exchange_with(
        {
            "X-Ditto-Cost-Ceiling-Microusd": "1000",
            "X-Ditto-Cost-Ceiling-Mode": "shadow",
        },
        malformed,
    )
    assert healed.cost_ceiling_microusd == 1000
    assert healed.cost_ceiling_mode == "shadow"

    dropped = await _exchange_with({}, malformed)
    assert dropped.cost_ceiling_microusd is None
    assert dropped.cost_ceiling_mode is None
    assert dropped.request_budget == 8192


async def test_exchange_inference_grant_json_survives_partial_headers() -> None:
    """A Cloudflare hop that drops some X-Ditto-* headers must not disarm JSON."""
    keypair = bittensor.Keypair.create_from_uri("//Alice")
    grant_id = UUID("00000000-0000-0000-0000-000000000001")
    expires_at = datetime.now(UTC)

    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"X-Ditto-Request-Budget": "8192"},
            json={
                "grant_id": str(grant_id),
                "bearer": "b" * 32,
                "proxy_url": "https://platform.test/api/v1/inference/chat/completions",
                "expires_at": expires_at.isoformat(),
                "generation": 1,
                "request_budget": 8192,
                "token_budget": 75_000_000,
                "embedding_request_budget": 100_000,
                "embedding_token_budget": 1_000_000_000,
                "max_output_tokens": 8192,
            },
        )

    config = SimpleNamespace(
        platform_api_url="https://platform.test",
        validator_hotkey=keypair.ss58_address,
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        response = await PlatformClient(
            cast(Any, config), http, keypair
        ).exchange_inference_grant(
            grant_id,
            "A" * 43,
            "https://platform.test/api/v1/inference/exchange",
        )

    assert response.token_budget == 75_000_000
    assert response.max_output_tokens == 8192


async def test_exchange_inference_grant_rejects_partial_json_budget_evidence() -> None:
    keypair = bittensor.Keypair.create_from_uri("//Alice")
    grant_id = UUID("00000000-0000-0000-0000-000000000001")

    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "grant_id": str(grant_id),
                "bearer": "b" * 32,
                "proxy_url": "https://platform.test/api/v1/inference/chat/completions",
                "expires_at": datetime.now(UTC).isoformat(),
                "generation": 1,
                "request_budget": 8192,
            },
        )

    config = SimpleNamespace(
        platform_api_url="https://platform.test",
        validator_hotkey=keypair.ss58_address,
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        with pytest.raises(
            PlatformInfrastructureError, match="incomplete budget evidence"
        ):
            await PlatformClient(
                cast(Any, config), http, keypair
            ).exchange_inference_grant(
                grant_id,
                "A" * 43,
                "https://platform.test/api/v1/inference/exchange",
            )


async def test_exchange_inference_grant_rejects_partial_budget_evidence() -> None:
    keypair = bittensor.Keypair.create_from_uri("//Alice")
    grant_id = UUID("00000000-0000-0000-0000-000000000001")

    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"X-Ditto-Request-Budget": "8192"},
            json={
                "grant_id": str(grant_id),
                "bearer": "b" * 32,
                "proxy_url": "https://platform.test/api/v1/inference/chat/completions",
                "expires_at": datetime.now(UTC).isoformat(),
                "generation": 1,
            },
        )

    config = SimpleNamespace(
        platform_api_url="https://platform.test",
        validator_hotkey=keypair.ss58_address,
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        with pytest.raises(
            PlatformInfrastructureError, match="incomplete budget evidence"
        ):
            await PlatformClient(
                cast(Any, config), http, keypair
            ).exchange_inference_grant(
                grant_id,
                "A" * 43,
                "https://platform.test/api/v1/inference/exchange",
            )


async def test_exchange_inference_grant_parks_transient_503() -> None:
    keypair = bittensor.Keypair.create_from_uri("//Alice")
    grant_id = UUID("00000000-0000-0000-0000-000000000001")
    attempts: list[UUID] = []

    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        attempts.append(UUID(payload["nonce"]))
        return httpx.Response(503)

    config = SimpleNamespace(
        platform_api_url="https://platform.test",
        validator_hotkey=keypair.ss58_address,
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        with pytest.raises(PlatformInfrastructureError, match="rejected \\(503\\)"):
            await PlatformClient(
                cast(Any, config), http, keypair
            ).exchange_inference_grant(
                grant_id,
                "A" * 43,
                "https://platform.test/api/v1/inference/exchange",
            )

    assert len(attempts) == 1


async def test_exchange_inference_grant_single_503_is_infrastructure() -> None:
    keypair = bittensor.Keypair.create_from_uri("//Alice")
    attempts = 0

    def handler(_: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        return httpx.Response(503)

    config = SimpleNamespace(
        platform_api_url="https://platform.test",
        validator_hotkey=keypair.ss58_address,
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        with pytest.raises(PlatformInfrastructureError, match="rejected \\(503\\)"):
            await PlatformClient(
                cast(Any, config), http, keypair
            ).exchange_inference_grant(
                UUID("00000000-0000-0000-0000-000000000001"),
                "A" * 43,
                "https://platform.test/api/v1/inference/exchange",
            )

    assert attempts == 1


def _score_report() -> ScoreReport:
    return ScoreReport(
        run_id="run_1",
        seed=1,
        composite=0.5,
        tool_mean=0.5,
        memory_mean=0.5,
        median_ms=10,
        n=1,
        generated_at=datetime.now(UTC),
        per_case=[],
        structural_fingerprint=None,
        details=None,
    )


async def test_submit_score_parks_persistent_502_after_bounded_retries(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    keypair = bittensor.Keypair.create_from_uri("//Alice")
    agent_id = UUID("550e8400-e29b-41d4-a716-446655440000")
    attempts = 0
    sleeps: list[float] = []

    async def fake_sleep(delay: float) -> None:
        sleeps.append(delay)

    monkeypatch.setattr("ditto.validator.platform.asyncio.sleep", fake_sleep)

    def handler(_: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        return httpx.Response(502, text="")

    config = SimpleNamespace(
        platform_api_url="https://platform.test",
        validator_hotkey=keypair.ss58_address,
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        with pytest.raises(
            PlatformInfrastructureError, match="score rejected \\(502\\)"
        ):
            await PlatformClient(cast(Any, config), http, keypair).submit_score(
                agent_id,
                signature="ab" * 64,
                report=_score_report(),
                ticket_deadline=datetime.now(UTC) + timedelta(hours=1),
            )

    assert attempts == 6
    assert sleeps == [2.0, 8.0, 20.0, 45.0, 90.0]


async def test_submit_score_replays_identical_body_after_transient_502(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    keypair = bittensor.Keypair.create_from_uri("//Alice")
    agent_id = UUID("550e8400-e29b-41d4-a716-446655440000")
    bodies: list[bytes] = []

    async def fake_sleep(_: float) -> None:
        return None

    monkeypatch.setattr("ditto.validator.platform.asyncio.sleep", fake_sleep)

    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(request.content)
        if len(bodies) == 1:
            return httpx.Response(502, text="")
        if len(bodies) == 2:
            raise httpx.ConnectError("relay restarting")
        return httpx.Response(
            200,
            json={
                "agent_id": str(agent_id),
                "status": "evaluating",
                "accepted": True,
            },
        )

    config = SimpleNamespace(
        platform_api_url="https://platform.test",
        validator_hotkey=keypair.ss58_address,
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        response = await PlatformClient(cast(Any, config), http, keypair).submit_score(
            agent_id,
            signature="ab" * 64,
            report=_score_report(),
            ticket_deadline=datetime.now(UTC) + timedelta(hours=1),
        )

    assert response.accepted is True
    assert len(bodies) == 3
    assert bodies[0] == bodies[1] == bodies[2]


async def test_submit_score_stops_retrying_before_the_lease_deadline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    keypair = bittensor.Keypair.create_from_uri("//Alice")
    agent_id = UUID("550e8400-e29b-41d4-a716-446655440000")
    attempts = 0
    sleeps: list[float] = []

    async def fake_sleep(delay: float) -> None:
        sleeps.append(delay)

    monkeypatch.setattr("ditto.validator.platform.asyncio.sleep", fake_sleep)

    def handler(_: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        return httpx.Response(503, text="")

    config = SimpleNamespace(
        platform_api_url="https://platform.test",
        validator_hotkey=keypair.ss58_address,
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        with pytest.raises(PlatformInfrastructureError, match="\\(503\\)"):
            await PlatformClient(cast(Any, config), http, keypair).submit_score(
                agent_id,
                signature="ab" * 64,
                report=_score_report(),
                ticket_deadline=datetime.now(UTC) + timedelta(seconds=45),
            )

    # 45s of lease minus the 30s margin leaves room only for the 2s and 8s waits.
    assert sleeps == [2.0, 8.0]
    assert attempts == 3


async def test_submit_score_retries_through_a_naive_ticket_deadline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    keypair = bittensor.Keypair.create_from_uri("//Alice")
    agent_id = UUID("550e8400-e29b-41d4-a716-446655440000")
    attempts = 0

    async def fake_sleep(_: float) -> None:
        return None

    monkeypatch.setattr("ditto.validator.platform.asyncio.sleep", fake_sleep)

    def handler(_: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        return httpx.Response(502, text="")

    config = SimpleNamespace(
        platform_api_url="https://platform.test",
        validator_hotkey=keypair.ss58_address,
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        with pytest.raises(PlatformInfrastructureError, match="\\(502\\)"):
            await PlatformClient(cast(Any, config), http, keypair).submit_score(
                agent_id,
                signature="ab" * 64,
                report=_score_report(),
                ticket_deadline=datetime(2099, 1, 1),
            )

    assert attempts == 6


async def test_submit_score_4xx_stays_a_scoring_error() -> None:
    keypair = bittensor.Keypair.create_from_uri("//Alice")
    agent_id = UUID("550e8400-e29b-41d4-a716-446655440000")

    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(409, json={"detail": "agent is not scoreable"})

    config = SimpleNamespace(
        platform_api_url="https://platform.test",
        validator_hotkey=keypair.ss58_address,
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        with pytest.raises(PlatformError, match="score rejected \\(409\\)") as caught:
            await PlatformClient(cast(Any, config), http, keypair).submit_score(
                agent_id,
                signature="ab" * 64,
                report=_score_report(),
            )
    assert type(caught.value) is PlatformError


@pytest.mark.parametrize(
    "body",
    [b"not json", b'{"unexpected": true}'],
    ids=["unparseable", "invalid"],
)
async def test_submit_score_unreadable_200_is_infrastructure(body: bytes) -> None:
    """A 200 may carry a committed score, so its bad body is never a refusal."""
    keypair = bittensor.Keypair.create_from_uri("//Alice")
    agent_id = UUID("550e8400-e29b-41d4-a716-446655440000")

    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=body)

    config = SimpleNamespace(
        platform_api_url="https://platform.test",
        validator_hotkey=keypair.ss58_address,
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        with pytest.raises(
            PlatformInfrastructureError, match="returned an invalid response"
        ):
            await PlatformClient(cast(Any, config), http, keypair).submit_score(
                agent_id,
                signature="ab" * 64,
                report=_score_report(),
            )


async def test_submit_score_invalid_request_is_a_scoring_error() -> None:
    """A request that fails local validation is never sent or re-leased."""
    keypair = bittensor.Keypair.create_from_uri("//Alice")
    agent_id = UUID("550e8400-e29b-41d4-a716-446655440000")
    sent: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return httpx.Response(200, json={})

    config = SimpleNamespace(
        platform_api_url="https://platform.test",
        validator_hotkey=keypair.ss58_address,
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        with pytest.raises(PlatformError, match="did not validate") as caught:
            await PlatformClient(cast(Any, config), http, keypair).submit_score(
                agent_id,
                signature="not-a-signature",
                report=_score_report(),
            )
    assert type(caught.value) is PlatformError
    assert sent == []


async def test_submit_transcript_puts_raw_bytes_with_signed_proof() -> None:
    keypair = bittensor.Keypair.create_from_uri("//Alice")
    agent_id = UUID("550e8400-e29b-41d4-a716-446655440000")
    body = b'{"run_id":"run_1","cases":[]}'

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "PUT"
        assert request.url.path == (
            f"/api/v1/validator/agent/{agent_id}/transcript/run_1"
        )
        assert request.headers["X-Validator-Hotkey"] == keypair.ss58_address
        assert request.content == body
        digest = hashlib.sha256(body).hexdigest()
        nonce = UUID(request.headers["X-Validator-Transcript-Nonce"])
        requested_at = datetime.fromisoformat(
            request.headers["X-Validator-Transcript-Requested-At"]
        )
        assert request.headers["X-Validator-Transcript-Sha256"] == digest
        assert keypair.verify(
            transcript_signing_message(
                validator_hotkey=keypair.ss58_address,
                agent_id=agent_id,
                run_id="run_1",
                transcript_sha256=digest,
                nonce=nonce,
                requested_at=requested_at,
            ),
            bytes.fromhex(request.headers["X-Validator-Transcript-Signature"]),
        )
        return httpx.Response(
            200,
            json={
                "agent_id": str(agent_id),
                "run_id": "run_1",
                "transcript_sha256": "ab" * 32,
                "stored": True,
            },
        )

    config = SimpleNamespace(
        platform_api_url="https://platform.test",
        validator_hotkey=keypair.ss58_address,
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        platform = PlatformClient(config, http, keypair)  # type: ignore[arg-type]
        await platform.submit_transcript(agent_id, run_id="run_1", body=body)


async def test_submit_transcript_rejection_raises_platform_error() -> None:
    keypair = bittensor.Keypair.create_from_uri("//Alice")
    agent_id = UUID("550e8400-e29b-41d4-a716-446655440000")

    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(409, text="digest mismatch")

    config = SimpleNamespace(
        platform_api_url="https://platform.test",
        validator_hotkey=keypair.ss58_address,
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        platform = PlatformClient(config, http, keypair)  # type: ignore[arg-type]
        with pytest.raises(PlatformError, match="transcript rejected"):
            await platform.submit_transcript(agent_id, run_id="run_1", body=b"{}")


def test_exchange_accepts_the_split_inference_host_and_nothing_else() -> None:
    """The platform may serve its inference plane on its own public hostname.

    DITTO_INFERENCE_PUBLIC_BASE_URL is independent of the API host a validator
    posts jobs and scores to. Both are allowlisted; anything else is refused, so
    a hostile ticket still cannot redirect a grant exchange.
    """
    import asyncio
    from types import SimpleNamespace
    from uuid import uuid4

    config = SimpleNamespace(
        platform_api_url="https://platform.test",
        platform_inference_base_url="https://inference.test",
        validator_hotkey="5Test",
        http_timeout_seconds=5.0,
    )
    client = PlatformClient.__new__(PlatformClient)
    client._config = cast(Any, config)
    client._base = config.platform_api_url.rstrip("/")
    client._inference_base = config.platform_inference_base_url.rstrip("/")

    for hostile in (
        "https://attacker.example/api/v1/inference/exchange",
        "https://platform.test.attacker.example/api/v1/inference/exchange",
        "https://inference.test/api/v1/inference/exchange/../../evil",
    ):
        with pytest.raises(PlatformError, match="not the platform"):
            asyncio.run(client.exchange_inference_grant(uuid4(), "key", hostile))


def _artifact_ok(agent_id: UUID) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "agent_id": str(agent_id),
            "sha256": "ab" * 32,
            "download_url": "https://storage.test/artifact",
            "expires_at": datetime.now(UTC).isoformat(),
        },
    )


async def test_get_artifact_rides_out_a_platform_restart_502(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # SN-426: Caddy answered 502 while ditto-api restarted during a deploy, and
    # the validator handed the ticket back as scoring_error against the miner.
    keypair = bittensor.Keypair.create_from_uri("//Alice")
    agent_id = UUID("550e8400-e29b-41d4-a716-446655440000")
    nonces: list[str] = []
    sleeps: list[float] = []

    async def fake_sleep(delay: float) -> None:
        sleeps.append(delay)

    monkeypatch.setattr("ditto.validator.platform.asyncio.sleep", fake_sleep)

    def handler(request: httpx.Request) -> httpx.Response:
        nonces.append(request.headers["X-Validator-Artifact-Nonce"])
        if len(nonces) == 1:
            return httpx.Response(502, text="")
        return _artifact_ok(agent_id)

    config = SimpleNamespace(
        platform_api_url="https://platform.test",
        validator_hotkey=keypair.ss58_address,
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        response = await PlatformClient(cast(Any, config), http, keypair).get_artifact(
            agent_id
        )

    assert response.agent_id == agent_id
    assert sleeps == [1.0]
    # Each attempt is a fresh proof, so Platform's nonce replay guard holds.
    assert len(set(nonces)) == 2


@pytest.mark.parametrize("status", [408, 429, 500, 502, 503, 504])
async def test_get_artifact_outage_is_platform_infrastructure(
    monkeypatch: pytest.MonkeyPatch, status: int
) -> None:
    keypair = bittensor.Keypair.create_from_uri("//Alice")
    agent_id = UUID("550e8400-e29b-41d4-a716-446655440000")
    attempts = 0
    sleeps: list[float] = []

    async def fake_sleep(delay: float) -> None:
        sleeps.append(delay)

    monkeypatch.setattr("ditto.validator.platform.asyncio.sleep", fake_sleep)

    def handler(_: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        return httpx.Response(status, text="upstream gone")

    config = SimpleNamespace(
        platform_api_url="https://platform.test",
        validator_hotkey=keypair.ss58_address,
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        with pytest.raises(
            PlatformInfrastructureError, match=f"artifact unavailable \\({status}\\)"
        ):
            await PlatformClient(cast(Any, config), http, keypair).get_artifact(
                agent_id
            )

    assert attempts == 4
    assert sleeps == [1.0, 3.0, 8.0]


async def test_get_artifact_transport_failure_is_platform_infrastructure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    keypair = bittensor.Keypair.create_from_uri("//Alice")
    agent_id = UUID("550e8400-e29b-41d4-a716-446655440000")

    async def fake_sleep(_: float) -> None:
        pass

    monkeypatch.setattr("ditto.validator.platform.asyncio.sleep", fake_sleep)

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    config = SimpleNamespace(
        platform_api_url="https://platform.test",
        validator_hotkey=keypair.ss58_address,
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        with pytest.raises(PlatformInfrastructureError, match="artifact fetch failed"):
            await PlatformClient(cast(Any, config), http, keypair).get_artifact(
                agent_id
            )


@pytest.mark.parametrize("status", [403, 404, 409])
async def test_get_artifact_refusal_is_not_retried_or_infrastructure(
    monkeypatch: pytest.MonkeyPatch, status: int
) -> None:
    keypair = bittensor.Keypair.create_from_uri("//Alice")
    agent_id = UUID("550e8400-e29b-41d4-a716-446655440000")
    attempts = 0

    async def fake_sleep(_: float) -> None:
        raise AssertionError("a refusal must not be retried")

    monkeypatch.setattr("ditto.validator.platform.asyncio.sleep", fake_sleep)

    def handler(_: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        return httpx.Response(status, text="no")

    config = SimpleNamespace(
        platform_api_url="https://platform.test",
        validator_hotkey=keypair.ss58_address,
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        with pytest.raises(
            PlatformError, match=f"artifact rejected \\({status}\\)"
        ) as raised:
            await PlatformClient(cast(Any, config), http, keypair).get_artifact(
                agent_id
            )

    assert not isinstance(raised.value, PlatformInfrastructureError)
    assert attempts == 1


_TELEMETRY = HarnessMemoryTelemetry(
    peak_bytes=1900 << 20,
    p50_bytes=600 << 20,
    p95_bytes=1700 << 20,
    samples=812,
    sampled_seconds=1624.0,
    limit_bytes=2048 << 20,
)


@pytest.mark.parametrize("telemetry", [_TELEMETRY, None])
async def test_submit_score_carries_harness_memory_only_when_measured(
    telemetry: HarnessMemoryTelemetry | None,
) -> None:
    """SN-500: unsigned telemetry beside the report, absent when unmeasured."""
    keypair = bittensor.Keypair.create_from_uri("//Alice")
    agent_id = UUID("550e8400-e29b-41d4-a716-446655440000")
    bodies: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        return httpx.Response(
            200,
            json={"agent_id": str(agent_id), "status": "evaluating", "accepted": True},
        )

    config = SimpleNamespace(
        platform_api_url="https://platform.test",
        validator_hotkey=keypair.ss58_address,
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        await PlatformClient(cast(Any, config), http, keypair).submit_score(
            agent_id,
            signature="ab" * 64,
            report=_score_report(),
            ticket_deadline=datetime.now(UTC) + timedelta(hours=1),
            harness_memory=telemetry,
        )

    if telemetry is None:
        assert "harness_memory" not in bodies[0]
    else:
        assert bodies[0]["harness_memory"]["p95_bytes"] == 1700 << 20


async def test_report_ticket_failed_carries_harness_memory() -> None:
    keypair = bittensor.Keypair.create_from_uri("//Alice")
    agent_id = UUID("550e8400-e29b-41d4-a716-446655440000")
    job = JobResponse(
        agent_id=agent_id,
        miner_hotkey="5MinerA" + "x" * 41,
        sha256="ab" * 32,
        deadline=datetime(2026, 7, 14, 12, 30, tzinfo=UTC),
        seed=1,
        dataset_sha256="cd" * 32,
        run_size="full",
    )
    bodies: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        return httpx.Response(200, json={"agent_id": str(agent_id), "reopened": True})

    config = SimpleNamespace(
        platform_api_url="https://platform.test",
        validator_hotkey=keypair.ss58_address,
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        await PlatformClient(cast(Any, config), http, keypair).report_ticket_failed(
            job, "sandbox_oom", "harness_oom", harness_memory=_TELEMETRY
        )
        await PlatformClient(cast(Any, config), http, keypair).report_ticket_failed(
            job, "scoring_error"
        )

    assert bodies[0]["harness_memory"]["peak_bytes"] == 1900 << 20
    assert "harness_memory" not in bodies[1]
