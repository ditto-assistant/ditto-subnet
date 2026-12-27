"""Unit tests for the validator score signer.

Locks the canonical signing-message format, which the platform's
``_score_signing_message`` must reproduce byte-for-byte to verify.
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import bittensor
import pytest

from ditto.api_models.agent_status import AgentStatus
from ditto.api_models.benchmark_capacity import BenchmarkCapacity
from ditto.api_models.confirmation_progress import ConfirmationProgress
from ditto.api_models.stack_health import (
    ValidatorStackHealth,
)
from ditto.api_models.system_health import DockerHealth, SystemMetrics
from ditto.api_models.validator import LedgerEntry, LedgerScoreProof
from ditto.api_models.validator_capabilities import (
    ScorerBenchmarkCapability,
    ValidatorCapabilities,
    ValidatorStackIdentity,
)
from ditto.api_models.validator_updater import ValidatorUpdaterStatus
from ditto.validator import signing
from ditto.validator.signing import (
    heartbeat_signing_message,
    score_payout_signing_message,
    score_signing_message,
    sign_heartbeat,
    sign_score,
    sign_score_payout,
    sign_top5_confirmation_job_request,
    top5_confirmation_job_signing_message,
    top5_confirmation_score_signing_message,
    verify_ledger_entry,
    verify_score_payout,
    verify_v9_confirmation_receipt,
)

_HOTKEY = "5GrwvaEF5zXb26Fz9rcQpDWS57CtERHpNehXCPcNoHGKutQY"
_AGENT = UUID("550e8400-e29b-41d4-a716-446655440000")
_DEADLINE = datetime(2026, 7, 9, 12, 30, tzinfo=UTC)
_V7_VECTOR = Path(__file__).parents[1] / "contract/validator_heartbeat_v7.json"
_V8_VECTOR = Path(__file__).parents[1] / "contract/validator_heartbeat_v8.json"
_V9_VECTOR = Path(__file__).parents[1] / "contract/validator_heartbeat_v9.json"
_CODING_CERTIFICATION_VECTOR = (
    Path(__file__).parents[3]
    / "packages/dittobench-coding-contract/testdata/coding_certification_v1.json"
)
_CODING_AUTHORING_FREEZE_VECTOR = (
    Path(__file__).parents[3]
    / "packages/dittobench-coding-contract/testdata/coding_authoring_freeze_v1.json"
)
_CODING_GRADING_LEASE_VECTOR = (
    Path(__file__).parents[3]
    / "packages/dittobench-coding-contract/testdata/coding_grading_lease_v1.json"
)
_CODING_SHADOW_RESULT_VECTOR = (
    Path(__file__).parents[3]
    / "packages"
    / "dittobench-coding-contract"
    / "testdata"
    / "coding_shadow_result_submission_v1.json"
)


def _v9_request(
    fixture: dict,
) -> tuple[dict, ValidatorCapabilities, ValidatorStackIdentity, ValidatorStackHealth]:
    """Split one v9 vector request into kwargs + validated models."""
    request = dict(fixture["request"])
    raw_capabilities = request.pop("capabilities")
    raw_capabilities = {
        **raw_capabilities,
        "scorer_benchmarks": {
            **raw_capabilities["scorer_benchmarks"],
            "supported_bench_versions": tuple(
                raw_capabilities["scorer_benchmarks"]["supported_bench_versions"]
            ),
        },
    }
    capabilities = ValidatorCapabilities.model_validate(raw_capabilities)
    stack = ValidatorStackIdentity.model_validate(request.pop("stack"))
    stack_health = ValidatorStackHealth.model_validate(request.pop("stack_health"))
    return request, capabilities, stack, stack_health


def test_top5_confirmation_score_binds_all_seed_composite_pairs() -> None:
    message = top5_confirmation_score_signing_message(
        validator_hotkey=_HOTKEY,
        agent_id=_AGENT,
        ticket_deadline=_DEADLINE,
        run_id="confirmation-run",
        bench_version=6,
        confirmation_seeds=[11, 22],
        confirmation_composites=[0.7, 0.8],
    )
    assert (
        message
        == (
            "validator-top5-confirmation-score:v1:"
            f"{_HOTKEY}:{_AGENT}:2026-07-09T12:30:00.000000+00:00:"
            "confirmation-run:6:[[11,0.7],[22,0.8]]"
        ).encode()
    )


def test_protocol_19_confirmation_score_binds_v9_cost_evidence() -> None:
    digest = "ab" * 32
    message = top5_confirmation_score_signing_message(
        validator_hotkey=_HOTKEY,
        agent_id=_AGENT,
        ticket_deadline=_DEADLINE,
        run_id="confirmation-run",
        bench_version=9,
        confirmation_seeds=[11],
        confirmation_composites=[0.997],
        base_evidence_sha256=digest,
    )

    assert (
        message
        == (
            "validator-top5-confirmation-score:v2:"
            f"{_HOTKEY}:{_AGENT}:2026-07-09T12:30:00.000000+00:00:"
            f"confirmation-run:9:[[11,0.997]]:{digest}"
        ).encode()
    )


def test_top5_confirmation_claim_binds_champion_and_member() -> None:
    keypair = bittensor.Keypair.create_from_uri("//Alice")
    member = UUID("c9bf9e57-1685-4c89-bafb-ff5af830be8a")
    nonce = UUID("7f4d1800-4cf1-4a24-8fd5-2e4cd59942ae")
    requested_at = datetime(2026, 7, 18, 12, 0, tzinfo=UTC)
    signature = sign_top5_confirmation_job_request(
        keypair,
        validator_hotkey=keypair.ss58_address,
        champion_agent_id=_AGENT,
        member_agent_id=member,
        nonce=nonce,
        requested_at=requested_at,
    )
    message = top5_confirmation_job_signing_message(
        validator_hotkey=keypair.ss58_address,
        champion_agent_id=_AGENT,
        member_agent_id=member,
        nonce=nonce,
        requested_at=requested_at,
    )
    assert keypair.verify(message, bytes.fromhex(signature))
    # A distinct domain tag from the single-leader claim, so a signature for one
    # lane cannot be replayed into the other, and champion/member are not swappable.
    assert message.startswith(b"validator-top5-confirmation-job:v1:")
    swapped = top5_confirmation_job_signing_message(
        validator_hotkey=keypair.ss58_address,
        champion_agent_id=member,
        member_agent_id=_AGENT,
        nonce=nonce,
        requested_at=requested_at,
    )
    assert not keypair.verify(swapped, bytes.fromhex(signature))


def test_score_signature_adds_benchmark_version_only_for_v3() -> None:
    def message(bench_version: int | None = None) -> bytes:
        return score_signing_message(
            validator_hotkey=_HOTKEY,
            agent_id=_AGENT,
            run_id="run-1",
            composite=0.9,
            seed=42,
            bench_version=bench_version,
        )

    legacy = message()
    assert message(None) == legacy
    assert message(3) == legacy + b":3"


@pytest.mark.parametrize(
    ("transcript", "base_evidence"),
    [(None, None), ("cd" * 32, None), (None, "ef" * 32)],
)
def test_v9_score_signature_requires_both_evidence_digests(
    transcript: str | None, base_evidence: str | None
) -> None:
    with pytest.raises(ValueError, match="require transcript and base evidence"):
        score_signing_message(
            validator_hotkey=_HOTKEY,
            agent_id=_AGENT,
            run_id="run-v9",
            composite=0.75,
            seed=42,
            bench_version=9,
            transcript_sha256=transcript,
            base_evidence_sha256=base_evidence,
        )


def test_pre_v9_score_signature_rejects_base_evidence_suffix() -> None:
    with pytest.raises(ValueError, match="only valid for benchmark v9"):
        score_signing_message(
            validator_hotkey=_HOTKEY,
            agent_id=_AGENT,
            run_id="run-v8",
            composite=0.75,
            seed=42,
            bench_version=8,
            transcript_sha256="cd" * 32,
            base_evidence_sha256="ef" * 32,
        )


@pytest.mark.parametrize(
    ("bench_version", "transcript", "base_evidence"),
    [
        (9, None, "ef" * 32),
        (9, "cd" * 32, None),
        (8, "cd" * 32, "ef" * 32),
    ],
)
def test_ledger_proof_rejects_invalid_v9_evidence_presence(
    bench_version: int, transcript: str | None, base_evidence: str | None
) -> None:
    with pytest.raises(ValueError):
        LedgerScoreProof(
            validator_hotkey=_HOTKEY,
            run_id="run",
            composite=0.5,
            seed=42,
            bench_version=bench_version,
            transcript_sha256=transcript,
            base_evidence_sha256=base_evidence,
        )


def test_protocol_v2_heartbeat_message_remains_backward_compatible() -> None:
    message = heartbeat_signing_message(
        validator_hotkey=_HOTKEY,
        software_version="0.4.2",
        protocol_version=2,
        code_digest="ab" * 32,
        state="idle",
        timestamp=1_752_443_200,
    )
    assert (
        message
        == (
            "ditto-validator-heartbeat:v2:"
            f"{_HOTKEY}:0.4.2:2:{'ab' * 32}:idle::1752443200"
        ).encode()
    )


def test_protocol_v1_heartbeat_message_remains_backward_compatible() -> None:
    message = heartbeat_signing_message(
        validator_hotkey=_HOTKEY,
        software_version="0.4.2",
        protocol_version=1,
        code_digest="ab" * 32,
        state="idle",
        timestamp=1_752_443_200,
    )
    assert (
        message
        == (
            "ditto-validator-heartbeat:v1:"
            f"{_HOTKEY}:0.4.2:1:{'ab' * 32}:idle:1752443200"
        ).encode()
    )


def test_protocol_v3_heartbeat_message_remains_backward_compatible() -> None:
    metrics = SystemMetrics(
        collected_at=1_752_443_200,
        cpu_percent=15,
        memory_percent=40,
        disk_percent=55,
        docker=DockerHealth(
            status="healthy", running_containers=4, unhealthy_containers=0
        ),
    )
    message = heartbeat_signing_message(
        validator_hotkey=_HOTKEY,
        software_version="0.4.2",
        protocol_version=3,
        code_digest="ab" * 32,
        state="idle",
        system_metrics=metrics,
        timestamp=1_752_443_200,
    )
    assert (
        message
        == (
            "ditto-validator-heartbeat:v3:"
            f"{_HOTKEY}:0.4.2:3:{'ab' * 32}:idle::"
            "1752443200,15,40,55,healthy,4,0:1752443200"
        ).encode()
    )


def test_protocol_v5_and_v6_messages_remain_backward_compatible() -> None:
    """v5/v6 changed updater coordination, not the signed heartbeat fields."""
    for protocol in (5, 6):
        actual = heartbeat_signing_message(
            validator_hotkey=_HOTKEY,
            software_version="1.2.3",
            protocol_version=protocol,
            code_digest="ab" * 32,
            state="idle",
            timestamp=1_784_020_800,
        )
        expected = (
            "ditto-validator-heartbeat:v4:"
            f"{_HOTKEY}:1.2.3:{protocol}:{'ab' * 32}:idle::-:-:1784020800"
        ).encode()
        assert actual == expected


def test_protocol_v7_heartbeat_cross_repository_vector() -> None:
    """Freeze the exact combined capability and stack signature bytes."""
    vector = json.loads(_V7_VECTOR.read_text())
    request = vector["request"]
    capabilities = ValidatorCapabilities.model_validate(request.pop("capabilities"))
    stack = ValidatorStackIdentity.model_validate(request.pop("stack"))

    actual = heartbeat_signing_message(
        **request, capabilities=capabilities, stack=stack
    )
    assert actual.decode() == vector["expected_message_utf8"]
    assert actual.hex() == vector["expected_message_hex"]


def test_protocol_v8_binds_verified_scorer_benchmark_capability() -> None:
    vector = json.loads(_V7_VECTOR.read_text())
    v8_vector = json.loads(_V8_VECTOR.read_text())
    request = vector["request"] | {"protocol_version": 8}
    capabilities = ValidatorCapabilities.model_validate(request.pop("capabilities"))
    stack = ValidatorStackIdentity.model_validate(request.pop("stack"))
    capabilities = capabilities.model_copy(
        update={
            "scorer_benchmarks": ScorerBenchmarkCapability.model_validate(
                {
                    **v8_vector["scorer_benchmarks"],
                    "supported_bench_versions": tuple(
                        v8_vector["scorer_benchmarks"]["supported_bench_versions"]
                    ),
                }
            )
        }
    )
    message = heartbeat_signing_message(
        **request, capabilities=capabilities, stack=stack
    )
    assert message == v8_vector["expected_message_utf8"].encode()
    assert hashlib.sha256(message).hexdigest() == v8_vector["expected_message_sha256"]


def test_protocol_v9_heartbeat_cross_repository_vectors() -> None:
    """Freeze the exact v9 bytes for both the managed and the source stack."""
    vectors = json.loads(_V9_VECTOR.read_text())
    for name in ("managed", "source"):
        request, capabilities, stack, stack_health = _v9_request(vectors[name])
        message = heartbeat_signing_message(
            **request,
            capabilities=capabilities,
            stack=stack,
            stack_health=stack_health,
        )
        assert message.decode() == vectors[name]["expected_message_utf8"], name
        assert (
            hashlib.sha256(message).hexdigest()
            == vectors[name]["expected_message_sha256"]
        ), name


def test_protocol_v9_requires_stack_health_and_v8_rejects_it() -> None:
    vectors = json.loads(_V9_VECTOR.read_text())
    request, capabilities, stack, stack_health = _v9_request(vectors["managed"])
    try:
        heartbeat_signing_message(**request, capabilities=capabilities, stack=stack)
        raise AssertionError("v9 without stack health must not sign")
    except ValueError as e:
        assert "stack health" in str(e)
    downgraded = request | {"protocol_version": 8}
    try:
        heartbeat_signing_message(
            **downgraded,
            capabilities=capabilities,
            stack=stack,
            stack_health=stack_health,
        )
        raise AssertionError("v8 with stack health must not sign")
    except ValueError as e:
        assert "v9" in str(e)


def test_protocol_v10_heartbeat_binds_all_slot_capacity() -> None:
    """Freeze the additive v10 suffix shared with the platform verifier."""
    vectors = json.loads(_V9_VECTOR.read_text())
    request, capabilities, stack, stack_health = _v9_request(vectors["managed"])
    request["protocol_version"] = 10
    capacity = BenchmarkCapacity(configured_slots=2, healthy_slots=["slot-0", "slot-1"])
    message = heartbeat_signing_message(
        **request,
        capabilities=capabilities,
        stack=stack,
        stack_health=stack_health,
        benchmark_capacity=capacity,
    )
    assert message.endswith(
        b':94:{"active":[],"admission":"accepting","configured_slots":2,'
        b'"healthy_slots":["slot-0","slot-1"]}:1784020800'
    )
    assert hashlib.sha256(message).hexdigest() == (
        "036a7cd3e541ab381635e6c497f4a788f86198ffa713dac205c052aec48f9d53"
    )

    try:
        heartbeat_signing_message(
            **(request | {"protocol_version": 9}),
            capabilities=capabilities,
            stack=stack,
            stack_health=stack_health,
            benchmark_capacity=capacity,
        )
        raise AssertionError("v9 must reject an unsigned capacity extension")
    except ValueError as error:
        assert "v10" in str(error)


def test_protocol_v22_heartbeat_binds_independent_confirmation_progress() -> None:
    vectors = json.loads(_V9_VECTOR.read_text())
    request, capabilities, stack, stack_health = _v9_request(vectors["managed"])
    request["protocol_version"] = 22
    capacity = BenchmarkCapacity(configured_slots=2, healthy_slots=["slot-0", "slot-1"])
    progress = ConfirmationProgress(
        bundle_id=UUID("11111111-2222-4333-8444-555555555555"),
        ticket_id=UUID("aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"),
        agent_id=_AGENT,
        slot_id="longmem-0",
        stage="running_confirmation",
        completed=17,
        total=500,
        ticket_deadline=_DEADLINE,
    )
    keypair = bittensor.Keypair.create_from_uri("//Alice")
    signature = sign_heartbeat(
        keypair,
        **request,
        capabilities=capabilities,
        stack=stack,
        stack_health=stack_health,
        benchmark_capacity=capacity,
        confirmation_progress=[progress],
    )
    original = heartbeat_signing_message(
        **request,
        capabilities=capabilities,
        stack=stack,
        stack_health=stack_health,
        benchmark_capacity=capacity,
        confirmation_progress=[progress],
    )

    assert original.startswith(b"ditto-validator-heartbeat:v22:")
    assert keypair.verify(original, bytes.fromhex(signature))
    for tampered in (
        progress.model_copy(update={"completed": 18}),
        progress.model_copy(update={"stage": "failed_retrying"}),
        progress.model_copy(update={"ticket_id": uuid4()}),
        progress.model_copy(update={"agent_id": uuid4()}),
    ):
        message = heartbeat_signing_message(
            **request,
            capabilities=capabilities,
            stack=stack,
            stack_health=stack_health,
            benchmark_capacity=capacity,
            confirmation_progress=[tampered],
        )
        assert not keypair.verify(message, bytes.fromhex(signature))


def test_protocol_v22_requires_progress_and_v21_rejects_the_extension() -> None:
    vectors = json.loads(_V9_VECTOR.read_text())
    request, capabilities, stack, stack_health = _v9_request(vectors["managed"])
    capacity = BenchmarkCapacity()
    shared = {
        **request,
        "capabilities": capabilities,
        "stack": stack,
        "stack_health": stack_health,
        "benchmark_capacity": capacity,
    }

    with pytest.raises(ValueError, match="v22 requires confirmation progress"):
        heartbeat_signing_message(**(shared | {"protocol_version": 22}))
    with pytest.raises(ValueError, match="requires heartbeat protocol v22"):
        heartbeat_signing_message(
            **(shared | {"protocol_version": 21}), confirmation_progress=[]
        )
    assert heartbeat_signing_message(**(shared | {"protocol_version": 21})).startswith(
        b"ditto-validator-heartbeat:v11:"
    )


def test_protocol_v23_requires_updater_and_v22_rejects_the_extension() -> None:
    vectors = json.loads(_V9_VECTOR.read_text())
    request, capabilities, stack, stack_health = _v9_request(vectors["managed"])
    shared = {
        **request,
        "capabilities": capabilities,
        "stack": stack,
        "stack_health": stack_health,
        "benchmark_capacity": BenchmarkCapacity(),
        "confirmation_progress": [],
    }

    with pytest.raises(ValueError, match="v23 requires updater status"):
        heartbeat_signing_message(**(shared | {"protocol_version": 23}))
    with pytest.raises(ValueError, match="requires heartbeat protocol v23"):
        heartbeat_signing_message(
            **(shared | {"protocol_version": 22}),
            updater_status=ValidatorUpdaterStatus(
                enabled=False,
                channel=None,
                state="not_managed",
                observed_at=1_784_020_800,
            ),
        )


def _signed_ledger_entry(
    *, bench_version: int = 7, tamper_median: bool = False
) -> LedgerEntry:
    keypairs = [bittensor.Keypair.create_from_uri(f"//Ledger{i}") for i in range(3)]
    composites = [0.4, 0.6, 0.8]
    proofs: list[LedgerScoreProof] = []
    for i, (keypair, composite) in enumerate(zip(keypairs, composites, strict=True)):
        run_id = f"run_{i}"
        signature = sign_score(
            keypair,
            validator_hotkey=keypair.ss58_address,
            agent_id=_AGENT,
            ticket_deadline=_DEADLINE,
            run_id=run_id,
            composite=composite,
            seed=i,
            bench_version=bench_version,
            transcript_sha256="cd" * 32,
            base_evidence_sha256="ef" * 32 if bench_version == 9 else None,
        )
        proofs.append(
            LedgerScoreProof(
                validator_hotkey=keypair.ss58_address,
                run_id=run_id,
                composite=composite,
                seed=i,
                bench_version=bench_version,
                ticket_deadline=_DEADLINE,
                transcript_sha256="cd" * 32,
                base_evidence_sha256="ef" * 32 if bench_version == 9 else None,
                signature=signature,
            )
        )
    median = proofs[1]
    return LedgerEntry(
        miner_hotkey=_HOTKEY,
        agent_id=_AGENT,
        composite=0.61 if tamper_median else median.composite,
        n=114,
        first_seen=_DEADLINE,
        sha256="ab" * 32,
        size_bytes=1024,
        run_id=median.run_id,
        seed=median.seed,
        validator_hotkey=median.validator_hotkey,
        bench_version=bench_version,
        signature=median.signature,
        score_proofs=proofs,
        status=AgentStatus.SCORED,
    )


def test_confirmation_receipt_guard_admits_every_confirmation_bench_version() -> None:
    """The receipt verifier itself must not early-return on a supported version."""

    from ditto_screening_protocol.bench_v9 import (
        CONFIRMATION_BENCH_VERSIONS,
        supports_confirmation,
    )

    assert supports_confirmation(12)
    for bench_version in CONFIRMATION_BENCH_VERSIONS:
        entry = _signed_ledger_entry(bench_version=bench_version).model_copy(
            update={"v9_confirmation": None}
        )
        # No receipt attached: the guard must still refuse, but for the missing
        # receipt rather than the version.
        assert not verify_v9_confirmation_receipt(entry)


# The payout receipt test vector (#2661). Platform's
# apps/platform/ditto/tests/api_server/endpoints/test_score_payout_signing.py pins
# the same bytes for its own ``_score_payout_signing_message``.
_PAYOUT_VECTOR_MESSAGE = (
    "ditto-score-payout:v1:118:5GrwvaEF5zXb26Fz9rcQpDWS57CtERHpNehXCPcNoHGKutQY:"
    "550e8400-e29b-41d4-a716-446655440000:2026-08-08T12:34:56.123456+00:00:"
    "run-payout-golden:5DhaT8U7LVwnnJNUU8VL1XEipicatoaDVVq7cHo227gogVZm:114"
)
_PAYOUT_MINER = "5DhaT8U7LVwnnJNUU8VL1XEipicatoaDVVq7cHo227gogVZm"


def test_payout_receipt_message_matches_the_pinned_vector() -> None:
    assert (
        score_payout_signing_message(
            netuid=118,
            validator_hotkey=_HOTKEY,
            agent_id=_AGENT,
            ticket_deadline=datetime.fromisoformat("2026-08-08T21:34:56.123456+09:00"),
            run_id="run-payout-golden",
            miner_hotkey=_PAYOUT_MINER,
            n=114,
        ).decode()
        == _PAYOUT_VECTOR_MESSAGE
    )


@pytest.mark.parametrize(
    "override",
    [
        {"ticket_deadline": None},
        {"n": -1},
        {"n": True},
        {"netuid": -1},
        {"miner_hotkey": ""},
        {"miner_hotkey": "a:b"},
    ],
)
def test_payout_receipt_refuses_an_unbindable_field(override: dict) -> None:
    kwargs: dict[str, Any] = {
        "netuid": 118,
        "validator_hotkey": _HOTKEY,
        "agent_id": _AGENT,
        "ticket_deadline": _DEADLINE,
        "run_id": "run_1",
        "miner_hotkey": _PAYOUT_MINER,
        "n": 30,
    }
    with pytest.raises(ValueError):
        score_payout_signing_message(**(kwargs | override))


def test_payout_receipt_is_separate_from_the_score_signature() -> None:
    """The receipt never touches the score message bytes old readers verify."""
    keypair = bittensor.Keypair.create_from_uri("//PayoutSigner")
    fields: dict[str, Any] = {
        "netuid": 118,
        "validator_hotkey": keypair.ss58_address,
        "agent_id": _AGENT,
        "ticket_deadline": _DEADLINE,
        "run_id": "run_1",
        "miner_hotkey": _PAYOUT_MINER,
        "n": 30,
    }
    receipt = sign_score_payout(keypair, **fields)
    assert verify_score_payout(**fields, signature=receipt)
    for override in (
        {"netuid": 117},
        {"miner_hotkey": _HOTKEY},
        {"n": 31},
        {"run_id": "run_2"},
        {"agent_id": uuid4()},
        {"ticket_deadline": _DEADLINE + timedelta(microseconds=1)},
        {"validator_hotkey": _HOTKEY},
        {"ticket_deadline": None},
        {"n": None},
    ):
        assert not verify_score_payout(**(fields | override), signature=receipt)
    assert not verify_score_payout(**fields, signature=None)
    assert not verify_score_payout(**fields, signature="zz")
    # A score signature over the same lease is not a payout receipt.
    score_signature = sign_score(
        keypair,
        validator_hotkey=keypair.ss58_address,
        agent_id=_AGENT,
        ticket_deadline=_DEADLINE,
        run_id="run_1",
        composite=0.5,
        seed=1,
    )
    assert not verify_score_payout(**fields, signature=score_signature)


_PAYOUT_NETUID = 118


def _payout_receipted_entry(
    *, bench_version: int = 12, ns: tuple[int, int, int] = (114, 114, 114)
) -> LedgerEntry:
    """A verified quorum whose every proof carries a payout receipt."""
    entry = _signed_ledger_entry(bench_version=bench_version)
    keypairs = {
        kp.ss58_address: kp
        for kp in (bittensor.Keypair.create_from_uri(f"//Ledger{i}") for i in range(3))
    }
    proofs = [
        proof.model_copy(
            update={
                "n": n,
                "payout_signature": sign_score_payout(
                    keypairs[proof.validator_hotkey],
                    netuid=_PAYOUT_NETUID,
                    validator_hotkey=proof.validator_hotkey,
                    agent_id=entry.agent_id,
                    ticket_deadline=_DEADLINE,
                    run_id=proof.run_id,
                    miner_hotkey=entry.miner_hotkey,
                    n=n,
                ),
            }
        )
        for proof, n in zip(entry.score_proofs, ns, strict=True)
    ]
    return entry.model_copy(update={"score_proofs": proofs, "n": proofs[1].n})


def test_payout_receipts_are_not_enforced_while_the_floor_is_unset() -> None:
    """Shipped unset: acceptance is exactly what it was before receipts."""
    assert signing.MIN_PAYOUT_RECEIPT_BENCH_VERSION is None
    entry = _payout_receipted_entry()
    assert verify_ledger_entry(_signed_ledger_entry(bench_version=12))
    rebound = entry.model_copy(update={"miner_hotkey": _PAYOUT_MINER, "n": 1})
    assert verify_ledger_entry(rebound)
    assert verify_ledger_entry(rebound, netuid=_PAYOUT_NETUID)


def test_enforced_floor_accepts_a_fully_receipted_quorum(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(signing, "MIN_PAYOUT_RECEIPT_BENCH_VERSION", 12)
    assert verify_ledger_entry(_payout_receipted_entry(), netuid=_PAYOUT_NETUID)


def test_enforced_floor_binds_each_proof_to_its_own_n(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Runs with different case counts stay valid; only the median row's n is
    compared with the served entry."""
    monkeypatch.setattr(signing, "MIN_PAYOUT_RECEIPT_BENCH_VERSION", 12)
    entry = _payout_receipted_entry(ns=(100, 114, 120))
    assert entry.n == 114
    assert verify_ledger_entry(entry, netuid=_PAYOUT_NETUID)
    assert not verify_ledger_entry(
        entry.model_copy(update={"n": 120}), netuid=_PAYOUT_NETUID
    )


@pytest.mark.parametrize(
    "tamper",
    [
        "rebound_miner",
        "missing_receipt",
        "missing_n",
        "relabelled_n",
        "wrong_netuid",
        "no_netuid",
        "receipt_from_another_proof",
    ],
)
def test_enforced_floor_refuses_an_unbound_payout(
    monkeypatch: pytest.MonkeyPatch, tamper: str
) -> None:
    monkeypatch.setattr(signing, "MIN_PAYOUT_RECEIPT_BENCH_VERSION", 12)
    entry = _payout_receipted_entry()
    proofs = list(entry.score_proofs)
    netuid: int | None = _PAYOUT_NETUID
    if tamper == "rebound_miner":
        entry = entry.model_copy(update={"miner_hotkey": _PAYOUT_MINER})
    elif tamper == "missing_receipt":
        proofs[0] = proofs[0].model_copy(update={"payout_signature": None})
    elif tamper == "missing_n":
        proofs[2] = proofs[2].model_copy(update={"n": None})
    elif tamper == "relabelled_n":
        proofs[0] = proofs[0].model_copy(update={"n": 113})
    elif tamper == "wrong_netuid":
        netuid = 1
    elif tamper == "no_netuid":
        netuid = None
    else:
        proofs[0] = proofs[0].model_copy(
            update={"payout_signature": proofs[1].payout_signature}
        )
    entry = entry.model_copy(update={"score_proofs": proofs})
    assert not verify_ledger_entry(entry, netuid=netuid)


def test_enforced_floor_leaves_older_bench_versions_alone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(signing, "MIN_PAYOUT_RECEIPT_BENCH_VERSION", 13)
    assert verify_ledger_entry(_signed_ledger_entry(bench_version=12))
    assert not signing.payout_receipts_required(12)
    assert signing.payout_receipts_required(13)
    assert not signing.payout_receipts_required(None)


def test_payout_receipt_coverage_counts_valid_receipts_only() -> None:
    receipted = _payout_receipted_entry()
    proofs = list(receipted.score_proofs)
    proofs[0] = proofs[0].model_copy(update={"n": 1})
    partial = receipted.model_copy(update={"score_proofs": proofs})
    bare = _signed_ledger_entry(bench_version=12)
    assert signing.ledger_payout_receipt_coverage(
        [receipted, partial, bare], netuid=_PAYOUT_NETUID
    ) == (5, 9)


def test_protocol_v27_heartbeat_binds_the_weights_fold_only_when_present() -> None:
    from ditto.api_models.validator_weights_fold import (
        WeightsFold,
        weights_vector_digest,
    )

    vectors = json.loads(_V9_VECTOR.read_text())
    request, capabilities, stack, stack_health = _v9_request(vectors["managed"])
    request["protocol_version"] = 27
    capacity = BenchmarkCapacity(configured_slots=2, healthy_slots=["slot-0", "slot-1"])
    updater = ValidatorUpdaterStatus(
        enabled=True,
        channel="compat-2",
        state="idle",
        current_descriptor=(
            "ghcr.io/ditto-assistant/ditto-subnet-stack@sha256:" + "a" * 64
        ),
        observed_at=1_784_020_800,
    )
    common = dict(
        **request,
        capabilities=capabilities,
        stack=stack,
        stack_health=stack_health,
        benchmark_capacity=capacity,
        confirmation_progress=[],
        updater_status=updater,
    )
    # No fold yet: byte-identical to the v23 domain, so a v27 validator and a
    # Platform that still verifies v23 agree until the first fold lands.
    assert heartbeat_signing_message(**common).startswith(
        b"ditto-validator-heartbeat:v23:"
    )

    weights = {"5" + "b" * 47: 0.35, "5" + "a" * 47: 0.65}
    fold = WeightsFold(
        epoch_index=25_028,
        ledger_digest="cd" * 32,
        vector_digest=weights_vector_digest(weights),
        folded_at=1_784_020_790,
    )
    message = heartbeat_signing_message(**common, weights_fold=fold)
    assert message.startswith(b"ditto-validator-heartbeat:v27:")
    tampered = fold.model_copy(update={"epoch_index": 25_029})
    assert message != heartbeat_signing_message(**common, weights_fold=tampered)
    # The vector digest is order-independent over the hotkeys.
    assert weights_vector_digest(dict(reversed(list(weights.items())))) == (
        fold.vector_digest
    )
    with pytest.raises(ValueError, match="requires heartbeat protocol v27"):
        heartbeat_signing_message(
            **{**common, "protocol_version": 26}, weights_fold=fold
        )


def test_protocol_v32_heartbeat_binds_host_specs_only_when_present() -> None:
    from ditto.api_models.system_health import HostSpecs
    from ditto.api_models.validator_weights_fold import WeightsFold

    vectors = json.loads(_V9_VECTOR.read_text())
    request, capabilities, stack, stack_health = _v9_request(vectors["managed"])
    request["protocol_version"] = 32
    common = dict(
        **request,
        capabilities=capabilities,
        stack=stack,
        stack_health=stack_health,
        benchmark_capacity=BenchmarkCapacity(
            configured_slots=2, healthy_slots=["slot-0", "slot-1"]
        ),
        confirmation_progress=[],
        updater_status=ValidatorUpdaterStatus(
            enabled=True, channel="compat-2", state="idle", observed_at=1_784_020_800
        ),
    )
    # A failed probe signs exactly what a v31 validator signs.
    assert heartbeat_signing_message(**common).startswith(
        b"ditto-validator-heartbeat:v23:"
    )
    specs = HostSpecs(
        cpu_count=16,
        cpu_physical_cores=8,
        memory_total_mib=64_000,
        disk_total_gib=500,
        architecture="x86_64",
    )
    message = heartbeat_signing_message(**common, host_specs=specs)
    assert message.startswith(b"ditto-validator-heartbeat:v32:")
    assert b":16,8,64000,500,x86_64:" in message
    shrunk = specs.model_copy(update={"memory_total_mib": 128_000})
    assert message != heartbeat_signing_message(**common, host_specs=shrunk)
    # The fold token keeps its position; an absent fold signs as empty.
    fold = WeightsFold(
        epoch_index=1,
        ledger_digest="cd" * 32,
        vector_digest="ab" * 32,
        folded_at=1_784_020_790,
    )
    assert message != heartbeat_signing_message(
        **common, host_specs=specs, weights_fold=fold
    )
    with pytest.raises(ValueError, match="require heartbeat protocol v32"):
        heartbeat_signing_message(
            **{**common, "protocol_version": 31}, host_specs=specs
        )


def test_heartbeat_signing_binds_optional_nonce_and_preserves_legacy_bytes() -> None:
    from uuid import uuid4

    import bittensor

    from ditto.validator.signing import sign_heartbeat

    keypair = bittensor.Keypair.create_from_uri("//Alice")
    kwargs: dict[str, Any] = {
        "validator_hotkey": keypair.ss58_address,
        "software_version": "0.1.0",
        "protocol_version": 1,
        "code_digest": "ab" * 32,
        "state": "polling",
        "timestamp": 1_784_020_800,
    }
    legacy = heartbeat_signing_message(**kwargs)
    assert (
        legacy
        == (
            f"ditto-validator-heartbeat:v1:{keypair.ss58_address}:0.1.0:1:"
            f"{'ab' * 32}:polling:1784020800"
        ).encode()
    )
    assert heartbeat_signing_message(**kwargs, nonce=None) == legacy

    nonce_a = uuid4()
    nonce_b = uuid4()
    with_nonce = heartbeat_signing_message(**kwargs, nonce=nonce_a)
    assert with_nonce == legacy + f":nonce={nonce_a}".encode()
    assert with_nonce != heartbeat_signing_message(**kwargs, nonce=nonce_b)

    signature = sign_heartbeat(keypair, **kwargs, nonce=nonce_a)
    assert keypair.verify(with_nonce, bytes.fromhex(signature))
    assert not keypair.verify(
        heartbeat_signing_message(**kwargs, nonce=nonce_b),
        bytes.fromhex(signature),
    )
    assert not keypair.verify(legacy, bytes.fromhex(signature))
