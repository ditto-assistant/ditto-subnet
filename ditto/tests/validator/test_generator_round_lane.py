"""The validator's generator-round lane: run one panel agent on a round dataset.

Platform routes a round panel run onto a free slot; the worker fetches the
artifact and the round dataset, runs them with dittobench-api's
``generator-round-v1`` mode, and posts per-case results to the round endpoint.
A failure is handed back on the round's own endpoint, never ``/job/fail``, so
the agent is never charged an attempt.
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import httpx
import pytest

from ditto.api_models.generator_round_validator import (
    BUILTIN_ORACLE_VERSION,
    GeneratorRoundCaseResult,
    GeneratorRoundJobRequest,
    GeneratorRoundJobResponse,
    GeneratorRoundScoreRequest,
    GeneratorRoundScoreResponse,
    round_results_digest,
)
from ditto.api_models.validator import ArtifactResponse
from ditto.tests.validator.test_worker import _config, _platform_with_ledger
from ditto.validator.dittobench import DittobenchClient
from ditto.validator.errors import DittobenchError, ValidatorInfrastructureError
from ditto.validator.worker import ValidatorWorker

_DATASET = b'{"contract":"dittobench-generator-round/v1"}'


def _job(**overrides: object) -> GeneratorRoundJobResponse:
    base: dict[str, object] = {
        "round_index": 12,
        "agent_id": uuid4(),
        "slot_id": "slot-0",
        "miner_hotkey": "5PanelMiner0",
        "sha256": "ab" * 32,
        "deadline": datetime.now(UTC) + timedelta(minutes=90),
        "bench_version": 13,
        "dataset_sha256": hashlib.sha256(_DATASET).hexdigest(),
        "seed": 99,
        "case_count": 2,
    }
    base.update(overrides)
    return GeneratorRoundJobResponse.model_validate(base)


def _artifact(job: GeneratorRoundJobResponse) -> ArtifactResponse:
    return ArtifactResponse(
        agent_id=job.agent_id,
        sha256=job.sha256,
        download_url="https://signed.example/x.tar.gz",
        expires_at=datetime.now(UTC),
        # The artifact route answers with the lease's own bench version.
        bench_version=job.bench_version,
        screening_policy_version=9,
        screened_image_url="https://signed.example/image.tar",
        screened_image_sha256="12" * 32,
        screened_image_size_bytes=123,
        screened_image_id="sha256:" + "34" * 32,
        screened_image_ref="ditto-screen/x:latest",
    )


def _worker(job: GeneratorRoundJobResponse | None, dittobench: MagicMock):
    platform = _platform_with_ledger(jobs=[], ledger=[])
    platform.request_generator_round_job = AsyncMock(return_value=job)
    platform.get_artifact = AsyncMock(
        side_effect=lambda _agent_id: _artifact(job) if job else None
    )
    platform.get_private_dataset = AsyncMock(return_value=_DATASET)
    platform.submit_generator_round_score = AsyncMock(
        return_value=GeneratorRoundScoreResponse(
            round_index=12, agent_id=job.agent_id if job else uuid4(), accepted=True
        )
    )
    platform.fail_generator_round_job = AsyncMock(return_value=None)
    platform.report_ticket_failed = AsyncMock()
    config = _config()
    config.dittobench_mock = True  # no inference broker in unit tests
    worker = ValidatorWorker(
        config=config,
        platform=platform,
        dittobench=dittobench,
        chain=MagicMock(),
        keypair=MagicMock(sign=MagicMock(return_value=b"\x01" * 64)),
    )
    worker._scorer_runs_generator_rounds = True
    return worker, platform


async def test_refused_results_are_not_handed_back_as_a_failure() -> None:
    """Platform refuses a run that answered too few cases with neither accepted
    nor duplicate, and has already closed its lease: the worker backs off."""
    job = _job()
    dittobench = MagicMock()
    dittobench.run_generator_round = AsyncMock(
        return_value=(
            "run-1",
            [{"case_id": "c0/a", "category": "generator_round_fault"}],
        )
    )
    worker, platform = _worker(job, dittobench)
    platform.submit_generator_round_score.return_value = GeneratorRoundScoreResponse(
        round_index=12, agent_id=job.agent_id, accepted=False, duplicate=False
    )
    assert await worker._run_generator_round_lane() is True
    assert worker._last_generator_round_succeeded is False
    platform.submit_generator_round_score.assert_awaited_once()
    platform.fail_generator_round_job.assert_not_awaited()
    platform.report_ticket_failed.assert_not_awaited()


async def test_no_round_work_is_quiet() -> None:
    worker, platform = _worker(None, MagicMock())
    assert await worker._run_generator_round_lane() is False
    platform.fail_generator_round_job.assert_not_awaited()


@pytest.mark.parametrize(
    ("error", "reason", "slot_kept"),
    [
        (DittobenchError("harness never became healthy"), "scoring_error", True),
        (ValidatorInfrastructureError("scorer down"), "infrastructure", False),
    ],
)
async def test_failures_go_to_the_round_endpoint_never_job_fail(
    error: Exception, reason: str, slot_kept: bool
) -> None:
    job = _job()
    dittobench = MagicMock()
    dittobench.run_generator_round = AsyncMock(side_effect=error)
    worker, platform = _worker(job, dittobench)

    assert await worker._run_generator_round_lane() is True

    platform.fail_generator_round_job.assert_awaited_once()
    assert platform.fail_generator_round_job.await_args.kwargs["reason"] == reason
    platform.report_ticket_failed.assert_not_awaited()
    platform.submit_generator_round_score.assert_not_awaited()
    assert ("slot-0" in worker._healthy_slots) is slot_kept


async def test_a_lease_for_a_slot_it_did_not_offer_is_refused() -> None:
    job = _job(slot_id="slot-1")
    dittobench = MagicMock()
    dittobench.run_generator_round = AsyncMock()
    worker, platform = _worker(job, dittobench)

    assert await worker._run_generator_round_lane() is True

    platform.request_generator_round_job.assert_awaited_once_with(slot_id="slot-0")
    dittobench.run_generator_round.assert_not_awaited()
    assert platform.fail_generator_round_job.await_args.kwargs["detail"] == (
        "round_job_not_executable"
    )


async def test_artifact_identity_mismatch_is_refused() -> None:
    job = _job()
    dittobench = MagicMock()
    dittobench.run_generator_round = AsyncMock()
    worker, platform = _worker(job, dittobench)
    platform.get_artifact = AsyncMock(
        return_value=_artifact(job).model_copy(update={"sha256": "cd" * 32})
    )

    await worker._run_generator_round_lane()

    dittobench.run_generator_round.assert_not_awaited()
    assert (
        platform.fail_generator_round_job.await_args.kwargs["reason"] == "scoring_error"
    )


@pytest.mark.parametrize(
    ("bench_version", "scorer_round_versions"),
    [
        (12, (13, 14)),  # older than every round contract
        (15, (13, 14)),  # no pack grading policy at v15
        # A scorer whose round mode advertises no versions runs only v13.
        (14, (13,)),
    ],
)
async def test_a_round_job_outside_the_round_contracts_is_refused(
    bench_version: int,
    scorer_round_versions: tuple[int, ...],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import ditto.validator.worker as worker_mod

    monkeypatch.setattr(
        worker_mod, "SUPPORTED_BENCH_VERSIONS", frozenset({12, 13, 14, 15})
    )
    job = _job(bench_version=bench_version)
    dittobench = MagicMock()
    dittobench.run_generator_round = AsyncMock()
    worker, platform = _worker(job, dittobench)
    worker._scorer_round_bench_versions = scorer_round_versions

    assert await worker._run_generator_round_lane() is True

    dittobench.run_generator_round.assert_not_awaited()
    assert platform.fail_generator_round_job.await_args.kwargs["detail"] == (
        "round_job_not_executable"
    )


async def test_an_artifact_at_another_bench_version_is_refused() -> None:
    job = _job()
    dittobench = MagicMock()
    dittobench.run_generator_round = AsyncMock()
    worker, platform = _worker(job, dittobench)
    platform.get_artifact = AsyncMock(
        return_value=_artifact(job).model_copy(update={"bench_version": 12})
    )

    await worker._run_generator_round_lane()

    dittobench.run_generator_round.assert_not_awaited()
    assert (
        platform.fail_generator_round_job.await_args.kwargs["reason"] == "scoring_error"
    )


def test_signing_messages_bind_every_field() -> None:
    agent = uuid4()
    request = GeneratorRoundJobRequest(
        validator_hotkey="5GrwvaEF5zXb26Fz9rcQpDWS57CtERHpNehXCPcNoHGKutQY",
        slot_id="slot-1",
        nonce=uuid4(),
        requested_at=datetime(2026, 10, 24, tzinfo=UTC),
    )
    assert request.signing_message().startswith(
        b"validator-generator-round-job:v1:5GrwvaEF5zXb26Fz9rcQpDWS57CtERHpNehXCPcNoHGKutQY:slot-1:"
    )
    results = [GeneratorRoundCaseResult(case_id="c0/a", score=0.5)]
    score = GeneratorRoundScoreRequest(
        validator_hotkey=request.validator_hotkey,
        round_index=3,
        ticket_deadline=datetime(2026, 10, 24, tzinfo=UTC),
        dataset_sha256="ef" * 32,
        run_id="r",
        results=results,
    )
    message = score.signing_message(agent)
    assert str(agent).encode() in message
    assert round_results_digest(results).encode() in message
    tampered = score.model_copy(
        update={"results": [GeneratorRoundCaseResult(case_id="c0/a", score=0.6)]}
    )
    assert tampered.signing_message(agent) != message


async def test_dittobench_round_submission_uses_the_round_mode(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = DittobenchClient.__new__(DittobenchClient)
    client._config = MagicMock(dittobench_mock=False)  # type: ignore[attr-defined]
    submitted: dict[str, object] = {}

    async def _submit(**kwargs: object) -> str:
        submitted.update(kwargs)
        return "run-9"

    async def _poll_run(*_args: object, **kwargs: object) -> dict[str, object]:
        assert kwargs["raw"] is True and kwargs["expected_bench_version"] == 13
        return {"run_id": "run-9", "per_case": [{"case_id": "c0/a", "score": 1.0}]}

    monkeypatch.setattr(client, "_submit", _submit)
    monkeypatch.setattr(client, "_poll_run", _poll_run)
    deadline = datetime.now(UTC) + timedelta(minutes=30)
    run_id, per_case = await client.run_generator_round(
        tarball_url="https://x",
        tarball_sha256="ab" * 32,
        dataset_bytes=_DATASET,
        dataset_sha256=hashlib.sha256(_DATASET).hexdigest(),
        seed=5,
        screened_image_url="https://i",
        screened_image_sha256="12" * 32,
        screened_image_size_bytes=1,
        screened_image_id="sha256:" + "34" * 32,
        screened_image_ref="r",
        inference_session_id=None,
        inference_grant_id=None,
        inference_agent_id=None,
        inference_slot_id=None,
        inference_ticket_deadline=None,
        ticket_deadline=deadline,
    )
    assert (run_id, per_case) == ("run-9", [{"case_id": "c0/a", "score": 1.0}])
    assert submitted["private_dataset_mode"] == "generator-round-v1"
    assert submitted["bench_version"] == 13


# --- frontier oracle runs ----------------------------------------------------


def _oracle_job(**overrides: object) -> GeneratorRoundJobResponse:
    return _job(
        dataset_mode="generator-frontier-oracle-v1",
        **{
            "oracle_case_ids": ["c0/a", "c1/b"],
            "builtin_oracle_version": BUILTIN_ORACLE_VERSION,
            **overrides,
        },
    )


def test_oracle_cases_bind_to_the_oracle_mode() -> None:
    with pytest.raises(ValueError):
        _job(oracle_case_ids=["c0/a", "c1/b"])  # a panel run never carries them
    with pytest.raises(ValueError):
        _job(dataset_mode="generator-frontier-oracle-v1")  # an oracle run needs them
    with pytest.raises(ValueError):
        _oracle_job(case_count=3)  # case_count is the oracle case count
    with pytest.raises(ValueError):
        _oracle_job(oracle_case_ids=["c0/a", "c0/a"])
    with pytest.raises(ValueError):
        _oracle_job(builtin_oracle_version=None)  # no uploaded agent is an oracle
    with pytest.raises(ValueError):
        _job(builtin_oracle_version=BUILTIN_ORACLE_VERSION)


async def test_an_oracle_run_answers_exactly_its_cases() -> None:
    job = _oracle_job()
    dittobench = MagicMock()
    dittobench.run_generator_round = AsyncMock(
        return_value=(
            "run-o",
            [
                {"case_id": "c1/b", "score": 1.0, "category": "generator_round"},
                {"case_id": "c0/a", "score": 0.0, "category": "generator_round"},
            ],
        )
    )
    worker, platform = _worker(job, dittobench)
    worker._scorer_builtin_oracle = BUILTIN_ORACLE_VERSION

    assert await worker._run_generator_round_lane() is True

    kwargs = dittobench.run_generator_round.await_args.kwargs
    assert kwargs["oracle_case_ids"] == ["c0/a", "c1/b"]
    # The oracle is in the scorer: no artifact is ever asked for.
    assert kwargs["builtin_oracle_version"] == BUILTIN_ORACLE_VERSION
    assert kwargs["tarball_url"] is kwargs["screened_image_url"] is None
    platform.get_artifact.assert_not_awaited()
    platform.submit_generator_round_score.assert_awaited_once()
    platform.fail_generator_round_job.assert_not_awaited()


async def test_an_oracle_run_answering_other_cases_is_never_posted() -> None:
    job = _oracle_job()
    dittobench = MagicMock()
    # An older scorer ignored the oracle cases and ran the whole dataset.
    dittobench.run_generator_round = AsyncMock(
        return_value=(
            "run-o",
            [
                {"case_id": "c0/a", "score": 1.0, "category": "generator_round"},
                {"case_id": "c0/z", "score": 1.0, "category": "generator_round"},
                {"case_id": "c1/b", "score": 1.0, "category": "generator_round"},
            ],
        )
    )
    worker, platform = _worker(job, dittobench)
    worker._scorer_builtin_oracle = BUILTIN_ORACLE_VERSION

    assert await worker._run_generator_round_lane() is True

    platform.submit_generator_round_score.assert_not_awaited()
    platform.fail_generator_round_job.assert_awaited_once()
    assert platform.fail_generator_round_job.await_args.kwargs["reason"] == (
        "scoring_error"
    )


@pytest.mark.parametrize("scorer", [None, BUILTIN_ORACLE_VERSION + 1])
async def test_an_oracle_job_the_scorer_has_no_oracle_for_is_handed_back(
    scorer: int | None,
) -> None:
    job = _oracle_job()
    dittobench = MagicMock()
    dittobench.run_generator_round = AsyncMock()
    worker, platform = _worker(job, dittobench)
    worker._scorer_builtin_oracle = scorer

    assert await worker._run_generator_round_lane() is True

    dittobench.run_generator_round.assert_not_awaited()
    assert platform.fail_generator_round_job.await_args.kwargs["detail"] == (
        "round_job_not_executable"
    )


async def test_dittobench_oracle_submission_names_the_oracle_and_no_artifact(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sent: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        sent.update(json.loads(request.content))
        return httpx.Response(202, json={"run_id": "run-o"})

    async def _poll_run(*_args: object, **_kwargs: object) -> dict[str, object]:
        return {"run_id": "run-o", "per_case": [{"case_id": "c0/a", "score": 1.0}]}

    async def run(**overrides: object) -> None:
        artifact = dict.fromkeys(
            (
                "tarball_url",
                "tarball_sha256",
                "screened_image_url",
                "screened_image_sha256",
                "screened_image_size_bytes",
                "screened_image_id",
                "screened_image_ref",
            )
        )
        await client.run_generator_round(
            **{
                **artifact,
                "dataset_bytes": _DATASET,
                "dataset_sha256": hashlib.sha256(_DATASET).hexdigest(),
                "seed": 5,
                "inference_session_id": "s",
                "inference_grant_id": uuid4(),
                "inference_agent_id": uuid4(),
                "inference_slot_id": "slot-0",
                "inference_ticket_deadline": datetime.now(UTC) + timedelta(minutes=30),
                "ticket_deadline": datetime.now(UTC) + timedelta(minutes=30),
                "oracle_case_ids": ["c0/a"],
                "builtin_oracle_version": BUILTIN_ORACLE_VERSION,
                **overrides,
            }  # type: ignore[arg-type]
        )

    config = _config()
    config.dittobench_mock = False
    config.dittobench_api_url = "http://dittobench.test"
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        client = DittobenchClient(config, http)
        monkeypatch.setattr(client, "_poll_run", _poll_run)
        await run()
        assert sent["private_dataset_mode"] == "generator-frontier-oracle-v1"
        assert sent["oracle_case_ids"] == ["c0/a"]
        assert sent["builtin_oracle_version"] == BUILTIN_ORACLE_VERSION
        assert not {k for k in sent if k.startswith(("screened_image", "tarball"))}
        with pytest.raises(DittobenchError):
            await run(builtin_oracle_version=None)
        with pytest.raises(DittobenchError):
            await run(screened_image_url="https://i")
