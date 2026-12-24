"""Tests for the validator's dittobench-api request contract."""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID

import httpx
import pytest

from ditto.api_models.validator import (
    BenchmarkRuntimeSettings,
    V9BaseEvidence,
)
from ditto.api_models.validator_capabilities import (
    ScorerBenchmarkCapability,
    ValidatorComponentIdentity,
    ValidatorStackComponents,
    ValidatorStackIdentity,
)
from ditto.validator import dittobench
from ditto.validator.dittobench import (
    SUPPORTED_BENCH_VERSIONS,
    DittobenchClient,
    DittobenchProgressSnapshot,
    DuelingSlice,
    InferenceBrokerSession,
    safe_progress_snapshot,
)
from ditto.validator.errors import (
    CONTAINER_LOG_TAIL_MAX_LENGTH,
    DittobenchError,
    SandboxOomError,
    ValidatorInfrastructureError,
    container_log_tail,
    failure_detail,
    harness_memory_of,
)

# The next epoch after the ceiling is the canonical *unsupported* version. It
# moves with the shared derivation instead of being retyped each bump, which
# is how ``12`` sat here as "the invalid version" while v12 shipped.
_UNSHIPPED_BENCH_VERSION = max(SUPPORTED_BENCH_VERSIONS) + 1

_REVISION = "ab" * 20
_V9_CONTRACT_VECTOR = (
    Path(__file__).resolve().parents[3]
    / "services/dittobench-api/testdata/v9_base_contract_vectors.json"
)
_SCORER_COMMAND = Path(__file__).resolve().parents[3] / (
    "services/dittobench-api/cmd/dittobench-api"
)


@pytest.mark.asyncio
async def test_activate_inference_session_binds_dynamic_route_to_trusted_broker() -> (
    None
):
    captured: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured.update(json.loads(request.content))
        return httpx.Response(200, json={"active": True})

    config = SimpleNamespace(dittobench_api_url="http://dittobench.test")
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        client = DittobenchClient(config, http)  # type: ignore[arg-type]
        await client.activate_inference_session(
            InferenceBrokerSession(
                session_id="session",
                activation_secret="activation",
                broker_public_key="public",
            ),
            grant_id=UUID("00000000-0000-0000-0000-000000000001"),
            agent_id=UUID("00000000-0000-0000-0000-000000000002"),
            slot_id="slot-3",
            ticket_deadline=datetime(2026, 7, 21, 22, 0, tzinfo=UTC),
            bearer="platform-bearer-never-forwarded",
            proxy_url="https://platform.example/api/v1/inference/chat/completions",
            generation=1,
            expires_at=datetime.now(UTC) + timedelta(minutes=1),
            provider="WandB",
            profile_revision="openrouter-route-wandb-v1",
            model="openai/gpt-oss-20b",
            request_budget=8192,
            token_budget=75_000_000,
            embedding_request_budget=100_000,
            embedding_token_budget=1_000_000_000,
            max_output_tokens=8192,
            cost_ceiling_microusd=2_500_000,
            cost_ceiling_mode="shadow",
        )

    assert captured["cost_ceiling_microusd"] == 2_500_000
    assert captured["cost_ceiling_mode"] == "shadow"
    assert captured["provider"] == "WandB"
    assert captured["profile_revision"] == "openrouter-route-wandb-v1"
    assert captured["model"] == "openai/gpt-oss-20b"
    assert captured["agent_id"] == "00000000-0000-0000-0000-000000000002"
    assert captured["slot_id"] == "slot-3"
    assert captured["ticket_deadline"] == "2026-07-21T22:00:00+00:00"
    assert captured["request_budget"] == 8192
    assert captured["token_budget"] == 75_000_000
    assert captured["embedding_request_budget"] == 100_000
    assert captured["embedding_token_budget"] == 1_000_000_000
    assert captured["max_output_tokens"] == 8192


def _control_plane_handler(
    expected_token: str, seen: list[tuple[str, str, str | None]]
) -> object:
    """Emulate the scorer's ``controlAuthorized`` for a non-loopback peer.

    dittobench-api admits ``/v1/inference/session*`` when the peer is loopback
    OR presents the configured bearer. The scorer joins sandbox-docker's
    network namespace while the validator stays on the Compose bridge, so in
    production the peer is never loopback: the bearer is the only path. This
    handler therefore refuses loopback outright and answers 401 exactly like
    the scorer does.
    """

    def handler(request: httpx.Request) -> httpx.Response:
        authorization = request.headers.get("Authorization")
        seen.append((request.method, request.url.path, authorization))
        if authorization != f"Bearer {expected_token}":
            return httpx.Response(
                401, json={"error": "inference control plane unavailable"}
            )
        if request.url.path.endswith("/activate"):
            return httpx.Response(200, json={"active": True})
        if request.method == "DELETE":
            return httpx.Response(204)
        return httpx.Response(
            201,
            json={
                "session_id": "session",
                "activation_secret": "activation",
                "broker_public_key": "public",
            },
        )

    return handler


@pytest.mark.asyncio
async def test_inference_control_plane_authorizes_with_the_scorer_token() -> None:
    """Every control-plane call must carry the shared scorer control token.

    Without it the v7 activation path dies at ``prepare`` with the scorer's 401
    and the ticket is reported failed with ``reason=infrastructure`` — the
    v0.29.5 rollout outage. The regression case below is that exact shape.
    """
    seen: list[tuple[str, str, str | None]] = []
    config = SimpleNamespace(
        dittobench_api_url="http://dittobench.test",
        dittobench_control_token="stack-control-token",
    )
    transport = httpx.MockTransport(
        cast(Any, _control_plane_handler("stack-control-token", seen))
    )
    async with httpx.AsyncClient(transport=transport) as http:
        client = DittobenchClient(config, http)  # type: ignore[arg-type]
        session = await client.prepare_inference_session()
        await client.activate_inference_session(
            session,
            grant_id=UUID("00000000-0000-0000-0000-000000000001"),
            agent_id=UUID("00000000-0000-0000-0000-000000000002"),
            slot_id="slot-3",
            ticket_deadline=datetime(2026, 7, 21, 22, 0, tzinfo=UTC),
            bearer="platform-bearer-never-forwarded",
            proxy_url="https://platform.example/api/v1/inference/chat/completions",
            generation=1,
            expires_at=datetime.now(UTC) + timedelta(minutes=1),
            provider="WandB",
            profile_revision="openrouter-route-wandb-v1",
            model="openai/gpt-oss-20b",
        )
        await client.cancel_inference_session(session.session_id)

    assert session.session_id == "session"
    assert [(method, path) for method, path, _ in seen] == [
        ("POST", "/v1/inference/session"),
        ("POST", "/v1/inference/session/session/activate"),
        ("DELETE", "/v1/inference/session/session"),
    ]
    assert {authorization for _, _, authorization in seen} == {
        "Bearer stack-control-token"
    }


@pytest.mark.asyncio
async def test_unconfigured_control_token_is_rejected_by_the_scorer() -> None:
    seen: list[tuple[str, str, str | None]] = []
    config = SimpleNamespace(dittobench_api_url="http://dittobench.test")
    transport = httpx.MockTransport(
        cast(Any, _control_plane_handler("stack-control-token", seen))
    )
    async with httpx.AsyncClient(transport=transport) as http:
        client = DittobenchClient(config, http)  # type: ignore[arg-type]
        with pytest.raises(
            ValidatorInfrastructureError, match="inference broker preparation rejected"
        ):
            await client.prepare_inference_session()

    assert seen == [("POST", "/v1/inference/session", None)]


def _stack(revision: str = _REVISION) -> ValidatorStackIdentity:
    component = lambda rev=None: ValidatorComponentIdentity(  # noqa: E731
        source_revision=rev or _REVISION,
        version="source-build",
        provenance="committed_pin",
    )
    return ValidatorStackIdentity(
        mode="source",
        compose_schema=1,
        components=ValidatorStackComponents(
            ditto_subnet=component(),
            dittobench_api=component(revision),
            sandbox_docker=component(),
            model_relay=component(),
            pylon=component(),
            ollama=component(),
        ),
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    (
        "status_code",
        "source_revision",
        "advertised",
        "expected_status",
        "expected_versions",
    ),
    [
        # Retired-only scorers remain readable transition input but advertise no
        # runnable work to the validator.
        (200, _REVISION, [2, 3], "unreachable", ()),
        (200, _REVISION, [2, 3, 4], "unreachable", ()),
        (200, _REVISION, [4], "unreachable", ()),
        (200, _REVISION, [2, 3, 4, 5, 6], "unreachable", ()),
        (200, _REVISION, [5], "unreachable", ()),
        (200, _REVISION, [6], "unreachable", ()),
        (200, _REVISION, [2, 3, 4, 5, 6, 7], "unreachable", ()),
        # Rolling upgrades negotiate the common v8 contract without reviving
        # any retired scoring path.
        (
            200,
            _REVISION,
            [2, 3, 4, 5, 6, 7, 8],
            "fresh_verified",
            (8,),
        ),
        # Unknown historical/gap versions remain malformed.
        (200, _REVISION, [1, 2, 3, 4, 5, 6], "unreachable", ()),
        (200, _REVISION, [8], "fresh_verified", (8,)),
        (200, "cd" * 20, [8], "identity_mismatch", ()),
        (404, _REVISION, [2, 3], "unreachable", ()),
        (503, _REVISION, [2, 3], "unreachable", ()),
    ],
)
async def test_secretless_scorer_capability_is_provenance_bound(
    status_code: int,
    source_revision: str,
    advertised: list[int],
    expected_status: str,
    expected_versions: tuple[int, ...],
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert "Authorization" not in request.headers
        return httpx.Response(
            status_code,
            json={
                "software_version": "1.2.3",
                "source_revision": source_revision,
                "supported_bench_versions": advertised,
            },
        )

    config = SimpleNamespace(
        dittobench_api_url="http://dittobench.test",
        dittobench_mock=False,
        dittobench_capabilities_timeout_seconds=1,
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        observed = await DittobenchClient(config, http).scorer_benchmark_capability(  # type: ignore[arg-type]
            _stack()
        )
    assert observed.status == expected_status
    assert observed.supported_bench_versions == expected_versions


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "features,private,deterministic",
    [
        ([], False, False),
        (["platform-private-v1"], True, False),
        (["platform-fact-world-v1"], False, False),
        (["platform-private-v1", "platform-fact-world-v1"], True, False),
        (["v13-deterministic-enterprise-v1"], False, True),
        (["screened-image-source-free-v1"], False, False),
    ],
)
async def test_current_scorer_preserves_versions_and_run_capacity(
    features, private, deterministic
) -> None:
    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "software_version": "0.22.0",
                "source_revision": _REVISION,
                "supported_bench_versions": list(SUPPORTED_BENCH_VERSIONS),
                "full_run_capacity": 2,
                "features": features,
            },
        )

    config = SimpleNamespace(
        dittobench_api_url="http://dittobench.test",
        dittobench_mock=False,
        dittobench_capabilities_timeout_seconds=1,
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        client = DittobenchClient(config, http)  # type: ignore[arg-type]
        observed = await client.scorer_benchmark_capability(_stack())

    assert observed.status == "fresh_verified"
    assert observed.private_datasets is private
    assert observed.deterministic_v13_datasets is deterministic
    # Only a scorer that runs images without source lets Platform withhold it.
    assert observed.source_free_screened_images is (
        "screened-image-source-free-v1" in features
    )
    # The validator keeps the scorer's advertised set in the intersection: a
    # current scorer advertising v12 must reach the signed heartbeat, or the
    # Platform counts zero v12-capable validators (regression when
    # SUPPORTED_BENCH_VERSIONS lagged the scorer).
    assert observed.supported_bench_versions == SUPPORTED_BENCH_VERSIONS
    assert client.full_run_capacity == 2


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "features,rounds,max_cases",
    [
        # A scorer that predates the column-size feature: Platform assumes 32.
        (["generator-round-v1"], True, None),
        (["generator-round-v1", "generator-round-max-cases-80"], True, 80),
        # Never above what this validator's own job model accepts.
        (["generator-round-v1", "generator-round-max-cases-120"], True, 80),
        (["generator-round-v1", "generator-round-max-cases-64"], True, 64),
        # Malformed sizes and a size without round support are ignored.
        (["generator-round-v1", "generator-round-max-cases-08"], True, None),
        (["generator-round-v1", "generator-round-max-cases-x"], True, None),
        (["generator-round-max-cases-80"], False, None),
    ],
)
async def test_scorer_round_column_size_is_forwarded(
    features, rounds, max_cases
) -> None:
    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "software_version": "0.22.0",
                "source_revision": _REVISION,
                "supported_bench_versions": list(SUPPORTED_BENCH_VERSIONS),
                "full_run_capacity": 2,
                "features": features,
            },
        )

    config = SimpleNamespace(
        dittobench_api_url="http://dittobench.test",
        dittobench_mock=False,
        dittobench_capabilities_timeout_seconds=1,
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        client = DittobenchClient(config, http)  # type: ignore[arg-type]
        observed = await client.scorer_benchmark_capability(_stack())

    assert observed.status == "fresh_verified"
    assert observed.generator_rounds is rounds
    assert observed.generator_round_max_cases == max_cases
    # Absent from the signed bytes unless advertised, so an older validator's
    # heartbeat keeps its exact encoding.
    dumped = observed.model_dump(mode="json")
    assert ("generator_round_max_cases" in dumped) is (max_cases is not None)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "features,oracle",
    [
        (["generator-round-v1"], False),
        (["generator-round-v1", "generator-frontier-oracle-v1"], True),
        # The oracle runs a round dataset, so it needs the round mode.
        (["generator-frontier-oracle-v1"], False),
    ],
)
async def test_scorer_frontier_oracle_mode_is_forwarded(features, oracle) -> None:
    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "software_version": "0.22.0",
                "source_revision": _REVISION,
                "supported_bench_versions": list(SUPPORTED_BENCH_VERSIONS),
                "full_run_capacity": 2,
                "features": features,
            },
        )

    config = SimpleNamespace(
        dittobench_api_url="http://dittobench.test",
        dittobench_mock=False,
        dittobench_capabilities_timeout_seconds=1,
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        client = DittobenchClient(config, http)  # type: ignore[arg-type]
        observed = await client.scorer_benchmark_capability(_stack())

    assert observed.generator_frontier_oracle is oracle
    # Absent from the signed bytes unless advertised.
    assert ("generator_frontier_oracle" in observed.model_dump(mode="json")) is oracle


_FULL_MEMORY = "generator-frontier-oracle-full-memory-v1"


async def _observed_capability(features):  # type: ignore[no-untyped-def]
    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "software_version": "0.22.0",
                "source_revision": _REVISION,
                "supported_bench_versions": list(SUPPORTED_BENCH_VERSIONS),
                "full_run_capacity": 2,
                "features": features,
            },
        )

    config = SimpleNamespace(
        dittobench_api_url="http://dittobench.test",
        dittobench_mock=False,
        dittobench_capabilities_timeout_seconds=1,
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        client = DittobenchClient(config, http)  # type: ignore[arg-type]
        return await client.scorer_benchmark_capability(_stack())


_ORACLE = ["generator-round-v1", "generator-frontier-oracle-v1", _FULL_MEMORY]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "features,version",
    [
        # A scorer from before the built-in oracle signs what it always did,
        # and Platform leases it no oracle job.
        (_ORACLE, None),
        ([*_ORACLE, "generator-frontier-oracle-builtin-1"], 1),
        ([*_ORACLE, "generator-frontier-oracle-builtin-12"], 12),
        # Two versions, a malformed one, or one without the oracle mode: none.
        ([*_ORACLE, *(f"generator-frontier-oracle-builtin-{n}" for n in (1, 2))], None),
        ([*_ORACLE, "generator-frontier-oracle-builtin-01"], None),
        (["generator-round-v1", "generator-frontier-oracle-builtin-1"], None),
    ],
)
async def test_scorer_builtin_oracle_version_is_forwarded(features, version) -> None:
    observed = await _observed_capability(features)
    assert observed.generator_frontier_oracle_builtin == version
    dumped = observed.model_dump(mode="json")
    assert ("generator_frontier_oracle_builtin" in dumped) is (version is not None)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "features,full_memory",
    [
        # A scorer on the retired v1 oracle window forwards no full-memory flag,
        # so Platform leases it no oracle job.
        (["generator-round-v1", "generator-frontier-oracle-v1"], False),
        (["generator-round-v1", "generator-frontier-oracle-v1", _FULL_MEMORY], True),
        # The flag means nothing without the oracle mode and the round mode.
        (["generator-round-v1", _FULL_MEMORY], False),
        (["generator-frontier-oracle-v1", _FULL_MEMORY], False),
    ],
)
async def test_scorer_full_memory_oracle_is_forwarded(features, full_memory) -> None:
    observed = await _observed_capability(features)
    assert observed.generator_frontier_oracle_full_memory is full_memory
    dumped = observed.model_dump(mode="json")
    assert ("generator_frontier_oracle_full_memory" in dumped) is full_memory


_ORACLE_MODEL = "generator-frontier-oracle-model:z-ai/glm-5.3-flash"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "features,models",
    [
        # A scorer that predates the feature runs the oracle on the contract
        # model only.
        (["generator-round-v1", "generator-frontier-oracle-v1"], None),
        (
            ["generator-round-v1", "generator-frontier-oracle-v1", _ORACLE_MODEL],
            ("z-ai/glm-5.3-flash",),
        ),
        # An oracle model without the oracle mode is never forwarded.
        (["generator-round-v1", _ORACLE_MODEL], None),
        # The capability's limit is carried whole.
        (
            [
                "generator-round-v1",
                "generator-frontier-oracle-v1",
                *(f"generator-frontier-oracle-model:z-ai/m{i}" for i in range(4)),
            ],
            tuple(f"z-ai/m{i}" for i in range(4)),
        ),
        # Past it nothing is forwarded, never a partial list.
        (
            [
                "generator-round-v1",
                "generator-frontier-oracle-v1",
                *(f"generator-frontier-oracle-model:z-ai/m{i}" for i in range(5)),
            ],
            None,
        ),
        # Malformed ids are dropped, duplicates collapse.
        (
            [
                "generator-round-v1",
                "generator-frontier-oracle-v1",
                _ORACLE_MODEL,
                _ORACLE_MODEL,
                "generator-frontier-oracle-model:Bad Model",
            ],
            ("z-ai/glm-5.3-flash",),
        ),
    ],
)
async def test_scorer_frontier_oracle_models_are_forwarded(features, models) -> None:
    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "software_version": "0.22.0",
                "source_revision": _REVISION,
                "supported_bench_versions": list(SUPPORTED_BENCH_VERSIONS),
                "full_run_capacity": 2,
                "features": features,
            },
        )

    config = SimpleNamespace(
        dittobench_api_url="http://dittobench.test",
        dittobench_mock=False,
        dittobench_capabilities_timeout_seconds=1,
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        client = DittobenchClient(config, http)  # type: ignore[arg-type]
        observed = await client.scorer_benchmark_capability(_stack())

    assert observed.generator_frontier_oracle_models == models
    # Absent from the signed bytes unless advertised.
    dumped = observed.model_dump(mode="json")
    assert ("generator_frontier_oracle_models" in dumped) is (models is not None)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "features,advertised,round_versions",
    [
        # A scorer that predates the feature: Platform assumes v13-only rounds.
        (["generator-round-v1"], None, None),
        (
            [
                "generator-round-v1",
                "generator-round-bench-13",
                "generator-round-bench-14",
            ],
            None,
            (13, 14),
        ),
        # Only versions the scorer is verified for and this validator runs.
        (
            [
                "generator-round-v1",
                "generator-round-bench-13",
                "generator-round-bench-14",
            ],
            [13],
            (13,),
        ),
        (
            [
                "generator-round-v1",
                "generator-round-bench-13",
                "generator-round-bench-99",
            ],
            None,
            (13,),
        ),
        (["generator-round-v1", "generator-round-bench-x"], None, None),
        # No round mode, no round versions.
        (["generator-round-bench-13"], None, None),
    ],
)
async def test_scorer_round_bench_versions_are_forwarded(
    features, advertised, round_versions
) -> None:
    versions = advertised if advertised is not None else list(SUPPORTED_BENCH_VERSIONS)

    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "software_version": "0.22.0",
                "source_revision": _REVISION,
                "supported_bench_versions": versions,
                "full_run_capacity": 2,
                "features": features,
            },
        )

    config = SimpleNamespace(
        dittobench_api_url="http://dittobench.test",
        dittobench_mock=False,
        dittobench_capabilities_timeout_seconds=1,
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        client = DittobenchClient(config, http)  # type: ignore[arg-type]
        observed = await client.scorer_benchmark_capability(_stack())

    assert observed.status == "fresh_verified"
    assert observed.generator_round_bench_versions == round_versions
    dumped = observed.model_dump(mode="json")
    assert ("generator_round_bench_versions" in dumped) is (round_versions is not None)


# A still-supported v8-only scorer capability shape used for rolling-upgrade tests.
_LIVE_CAPABILITIES: dict[str, Any] = {
    "software_version": "0.29.4",
    "source_revision": "ecfac4cf15fbf46a5965677eaf0a9393d0f06cd8",
    "supported_bench_versions": [8],
    "full_run_capacity": 1,
    "memory_phase_capacity": 1,
    "source_revision_origin": "binary",
    "source_revision_mismatch": False,
    "software_version_origin": "binary",
}


# --- Scorer liveness probe (heartbeat protocol v15) -------------------------
#
# The status above is the conclusion the validator drew. These cover the
# evidence behind it, because the conclusion alone could not tell a dead
# sidecar from an old one, or a narrowed advertisement from a clean success.


def _probe_config() -> SimpleNamespace:
    return SimpleNamespace(
        dittobench_api_url="http://dittobench.test",
        dittobench_mock=False,
        dittobench_capabilities_timeout_seconds=1,
        scorer_require_binary_provenance=True,
    )


async def _observe(
    handler: object, *, revision: str | None = None, times: int = 1
) -> ScorerBenchmarkCapability:
    """Run the capability probe ``times`` times against one handler."""
    revision = revision or cast(str, _LIVE_CAPABILITIES["source_revision"])
    transport = httpx.MockTransport(cast(Any, handler))
    async with httpx.AsyncClient(transport=transport) as http:
        client = DittobenchClient(_probe_config(), http)  # type: ignore[arg-type]
        for _ in range(times):
            observed = await client.scorer_benchmark_capability(_stack(revision))
    return observed


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("error", "outcome"),
    [
        pytest.param(
            httpx.ConnectError("connection refused"), "connect_error", id="refused"
        ),
        pytest.param(
            httpx.ReadTimeout("deadline exceeded"), "timeout", id="wedged-and-silent"
        ),
    ],
)
async def test_no_answer_at_all_says_which_kind_of_no_answer(
    error: httpx.HTTPError, outcome: str
) -> None:
    """Different faults, different fixes: nothing listening vs. wedged."""

    def handler(_: httpx.Request) -> httpx.Response:
        raise error

    observed = await _observe(handler)

    assert observed.status == "unreachable"
    assert observed.probe is not None
    assert observed.probe.outcome == outcome
    assert observed.probe.http_status is None
    assert observed.probe.consecutive_failures == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("body", "reason"),
    [
        pytest.param("not json at all", "invalid_json", id="not-json"),
        pytest.param("[]", "malformed_capabilities", id="json-but-not-a-document"),
        pytest.param(
            json.dumps({**_LIVE_CAPABILITIES, "source_revision": "nope"}),
            "malformed_capabilities",
            id="off-pattern-identity",
        ),
        pytest.param(
            json.dumps({**_LIVE_CAPABILITIES, "supported_bench_versions": [1, 2, 3]}),
            "unsupported_bench_version",
            id="unknown-version-in-range",
        ),
        pytest.param(
            json.dumps({**_LIVE_CAPABILITIES, "supported_bench_versions": [0, 8]}),
            "malformed_capabilities",
            id="non-positive-version",
        ),
    ],
)
async def test_an_answer_this_validator_cannot_use_says_why(
    body: str, reason: str
) -> None:
    """A 200 is not evidence of service; being able to read it is."""

    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=body.encode())

    observed = await _observe(handler)

    assert observed.status == "unreachable"
    assert observed.probe is not None
    assert observed.probe.outcome == "unreadable"
    assert observed.probe.http_status == 200
    assert observed.probe.reason == reason


@pytest.mark.asyncio
async def test_recovery_clears_the_failure_run_and_records_the_service() -> None:
    """An operator watching for the fix needs to see the counter reset."""
    replies = iter([404, 404, 200])

    def handler(_: httpx.Request) -> httpx.Response:
        status = next(replies)
        if status != 200:
            return httpx.Response(status, json={"detail": "Not Found"})
        return httpx.Response(200, json=_LIVE_CAPABILITIES)

    observed = await _observe(handler, times=3)

    assert observed.status == "fresh_verified"
    assert observed.probe is not None
    assert observed.probe.outcome == "served"
    assert observed.probe.consecutive_failures == 0
    assert observed.probe.last_served_at == observed.probe.observed_at


@pytest.mark.asyncio
async def test_mock_mode_reports_that_it_observed_nothing() -> None:
    """Plumbing mode must never manufacture evidence of a healthy scorer."""
    config = SimpleNamespace(
        dittobench_api_url="http://dittobench.test",
        dittobench_mock=True,
        dittobench_capabilities_timeout_seconds=1,
    )
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(cast(Any, lambda _: httpx.Response(500)))
    ) as http:
        client = DittobenchClient(config, http)  # type: ignore[arg-type]
        observed = await client.scorer_benchmark_capability(_stack())

    assert observed.status == "unreachable"
    assert observed.probe is not None
    assert observed.probe.outcome == "not_probed"
    assert observed.probe.http_status is None
    assert observed.probe.last_served_at is None
    assert observed.probe.consecutive_failures == 0


_V7_CALIBRATION = {
    "manifest_sha256": "12" * 32,
    "supported_routes": [
        {
            "provider": "wandb",
            "profile_revision": "openrouter-wandb-gpt-oss-20b-v1",
            "model": "openai/gpt-oss-20b",
        }
    ],
}

# What a correctly built scorer at the pinned revision answers: the revision is
# compiled in, and it says so.
_STAMPED = {
    "software_version": "0.29.4",
    "source_revision": _REVISION,
    "source_revision_origin": "binary",
    "source_revision_mismatch": False,
    "supported_bench_versions": [8],
    "v7_calibration": _V7_CALIBRATION,
}


def _capability_client(
    payload: dict[str, Any], *, require_binary_provenance: bool = True
) -> tuple[DittobenchClient, httpx.AsyncClient]:
    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=payload)

    config = SimpleNamespace(
        dittobench_api_url="http://dittobench.test",
        dittobench_mock=False,
        dittobench_capabilities_timeout_seconds=1,
        scorer_require_binary_provenance=require_binary_provenance,
    )
    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return DittobenchClient(config, http), http  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_binary_derived_revision_matching_the_pin_is_verified() -> None:
    client, http = _capability_client({**_STAMPED, "full_run_capacity": 2})
    async with http:
        observed = await client.scorer_benchmark_capability(_stack())

    assert observed.status == "fresh_verified"
    assert observed.supported_bench_versions == (8,)
    assert observed.v7_calibration is None
    assert client.scorer_identity_fault is None
    assert client.full_run_capacity == 2


@pytest.mark.asyncio
async def test_verified_v14_scorer_packet_is_separate_from_v13() -> None:
    keys = ["DITTOBENCH_DB", "DITTOBENCH_MODEL"]
    packet = {
        "bench_version": 14,
        "scope": "scorer-injected-env-only",
        "source_revision": _REVISION,
        "injected_keys": keys,
        "sha256": hashlib.sha256(
            (
                "scored-runtime-env-v1\n14\n" + _REVISION + "\n" + "\n".join(keys)
            ).encode()
        ).hexdigest(),
    }
    client, http = _capability_client(
        {
            **_STAMPED,
            "supported_bench_versions": [13, 14],
            "features": ["v13-deterministic-enterprise-v1"],
            "v14_scored_runtime_env": packet,
        }
    )
    async with http:
        observed = await client.scorer_benchmark_capability(_stack())
    assert observed.status == "fresh_verified"
    assert observed.supported_bench_versions == (13, 14)
    assert observed.v14_scored_runtime_env is not None
    assert observed.v14_scored_runtime_env.sha256 == packet["sha256"]
    assert observed.scored_runtime_env is None
    bad = {**packet, "sha256": "0" * 64}
    client, http = _capability_client(
        {
            **_STAMPED,
            "supported_bench_versions": [13, 14],
            "v14_scored_runtime_env": bad,
        }
    )
    async with http:
        observed = await client.scorer_benchmark_capability(_stack())
    assert observed.v14_scored_runtime_env is None


@pytest.mark.asyncio
async def test_verified_v13_scorer_packet_enters_signed_capability() -> None:
    keys = ["DITTOBENCH_DB", "DITTOBENCH_MODEL"]
    material = "scored-runtime-env-v1\n13\n" + _REVISION + "\n" + "\n".join(keys)
    packet = {
        "bench_version": 13,
        "scope": "scorer-injected-env-only",
        "source_revision": _REVISION,
        "injected_keys": keys,
        "sha256": hashlib.sha256(material.encode()).hexdigest(),
    }
    client, http = _capability_client(
        {
            **_STAMPED,
            "supported_bench_versions": [13],
            "features": ["v13-deterministic-enterprise-v1"],
            "scored_runtime_env": packet,
        }
    )
    async with http:
        observed = await client.scorer_benchmark_capability(_stack())
    assert observed.status == "fresh_verified"
    assert observed.scored_runtime_env is not None
    assert observed.scored_runtime_env.sha256 == packet["sha256"]
    assert (
        observed.model_dump(mode="json")["scored_runtime_env"]["injected_keys"] == keys
    )

    bad = {**packet, "sha256": "0" * 64}
    client, http = _capability_client(
        {**_STAMPED, "supported_bench_versions": [13], "scored_runtime_env": bad}
    )
    async with http:
        observed = await client.scorer_benchmark_capability(_stack())
    assert observed.status == "fresh_verified"
    assert observed.scored_runtime_env is None


@pytest.mark.asyncio
async def test_self_reported_binary_environment_disagreement_is_stale() -> None:
    """The scorer reports that its binary and its environment disagreed.

    A stale deployment by the scorer's own admission, even though the compiled
    revision it reports matches the pin. ``source_revision_mismatch`` is always
    emitted by a scorer new enough to have an opinion, so ``False`` is never
    ambiguous with an older scorer that omits it.
    """
    client, http = _capability_client({**_STAMPED, "source_revision_mismatch": True})
    async with http:
        observed = await client.scorer_benchmark_capability(_stack())

    assert observed.status == "identity_mismatch"
    assert observed.supported_bench_versions == ()
    assert client.scorer_identity_fault == "scorer_image_stale"


@pytest.mark.asyncio
async def test_plain_revision_disagreement_is_reported_separately() -> None:
    client, http = _capability_client({**_STAMPED, "source_revision": "cd" * 20})
    async with http:
        observed = await client.scorer_benchmark_capability(_stack())

    assert observed.status == "identity_mismatch"
    assert client.scorer_identity_fault == "scorer_revision_mismatch"


@pytest.mark.asyncio
async def test_recovered_scorer_clears_the_reported_fault() -> None:
    """An operator watching for the fix must see the fault clear, not latch."""
    client, stale_http = _capability_client(
        {
            "software_version": "0.29.3",
            "source_revision": _REVISION,
            "supported_bench_versions": [8],
            "v7_calibration": _V7_CALIBRATION,
        }
    )
    async with stale_http:
        stale = await client.scorer_benchmark_capability(_stack())
    assert stale.status == "identity_mismatch"
    assert client.scorer_identity_fault == "scorer_image_stale"

    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=_STAMPED)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as rebuilt:
        client._client = rebuilt
        observed = await client.scorer_benchmark_capability(_stack())

    assert observed.status == "fresh_verified"
    assert client.scorer_identity_fault is None


@pytest.mark.asyncio
async def test_v10_submit_forwards_platform_stamped_runtime_policy() -> None:
    seen: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen.update(json.loads(request.content))
        return httpx.Response(202, json={"run_id": "run-v10"})

    config = SimpleNamespace(
        dittobench_api_url="http://dittobench.test", run_size="full"
    )
    runtime = BenchmarkRuntimeSettings(
        case_concurrency=4,
        relay_delay_fingerprint_mode="shadow",
        relay_delay_fingerprint_min_ms=40,
        relay_delay_fingerprint_max_ms=160,
        # SN-500: the lease's memory-factor policy must reach the scorer.
        memory_factor_posture="enforce",
        memory_factor_free_mib=256,
        memory_factor_floor_bps=9_500,
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        await DittobenchClient(config, http)._submit(  # type: ignore[arg-type]
            tarball_url="https://example.test/agent.tgz",
            dataset_sha256="12" * 32,
            bench_version=10,
            screened_image_url="https://example.test/image.tar",
            screened_image_sha256="34" * 32,
            screened_image_size_bytes=123,
            screened_image_id="sha256:" + "56" * 32,
            screened_image_ref="ditto-screen/agent:latest",
            benchmark_runtime=runtime,
        )

    assert seen["benchmark_runtime"] == runtime.model_dump(mode="json")
    forwarded = seen["benchmark_runtime"]
    assert isinstance(forwarded, dict)
    assert forwarded["memory_factor_posture"] == "enforce"
    assert forwarded["memory_factor_free_mib"] == 256
    assert forwarded["memory_factor_floor_bps"] == 9_500


@pytest.mark.asyncio
@pytest.mark.parametrize("bench_version", [None, 0, 1, 6, _UNSHIPPED_BENCH_VERSION])
async def test_submit_rejects_missing_or_unsupported_benchmark_version(
    bench_version: int | None,
) -> None:
    config = SimpleNamespace(
        dittobench_api_url="http://dittobench.test", run_size="full"
    )
    async with httpx.AsyncClient() as http:
        client = DittobenchClient(config, http)  # type: ignore[arg-type]
        with pytest.raises(DittobenchError, match="unsupported benchmark version"):
            await client._submit(
                tarball_url="https://example.test/agent.tgz",
                bench_version=bench_version,
            )


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [429, 503])
async def test_submit_admission_failure_is_validator_infrastructure(
    status: int,
) -> None:
    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(status, text="unavailable")

    config = SimpleNamespace(
        dittobench_api_url="http://dittobench.test", run_size="full"
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        with pytest.raises(
            ValidatorInfrastructureError,
            match=rf"scorer admission unavailable \({status}\)",
        ):
            await DittobenchClient(config, http)._submit(  # type: ignore[arg-type]
                tarball_url="https://example.test/agent.tgz",
                bench_version=8,
                dataset_sha256="12" * 32,
                screened_image_url="https://example.test/image.tar",
                screened_image_sha256="34" * 32,
                screened_image_size_bytes=123,
                screened_image_id="sha256:" + "56" * 32,
                screened_image_ref=(
                    "ditto-screen/550e8400-e29b-41d4-a716-446655440000:latest"
                ),
            )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("respond", "code"),
    [
        (lambda: httpx.Response(500, text="panic"), "scorer_submit_unavailable"),
        (lambda: httpx.Response(502, text="bad gateway"), "scorer_submit_unavailable"),
        (
            lambda: (_ for _ in ()).throw(httpx.ConnectError("connection refused")),
            "scorer_unreachable",
        ),
    ],
    ids=["500", "502", "transport-error"],
)
async def test_submit_scorer_fault_is_infrastructure_not_miner_fault(
    respond: Callable[[], httpx.Response], code: str
) -> None:
    """A down or crashing local scorer is ours, not the miner's (SN-445)."""

    def handler(_: httpx.Request) -> httpx.Response:
        return respond()

    config = SimpleNamespace(
        dittobench_api_url="http://dittobench.test", run_size="full"
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        with pytest.raises(ValidatorInfrastructureError) as caught:
            await DittobenchClient(config, http)._submit(  # type: ignore[arg-type]
                tarball_url="https://example.test/agent.tgz",
                bench_version=8,
                dataset_sha256="12" * 32,
                screened_image_url="https://example.test/image.tar",
                screened_image_sha256="34" * 32,
                screened_image_size_bytes=123,
                screened_image_id="sha256:" + "56" * 32,
                screened_image_ref=(
                    "ditto-screen/550e8400-e29b-41d4-a716-446655440000:latest"
                ),
            )
    assert caught.value.code == code


@pytest.mark.parametrize(
    ("completed", "total"),
    [
        (float("nan"), 114),
        (True, 114),
        (115, 114),
    ],
)
def test_malformed_source_counts_degrade_to_unknown(
    completed: object, total: object
) -> None:
    snapshot = safe_progress_snapshot(
        {"status": "running", "progress": {"done": completed, "total": total}}
    )
    assert snapshot is not None
    assert snapshot.stage == "running_benchmark"
    assert snapshot.completed is None
    assert snapshot.total is None


@pytest.mark.asyncio
async def test_submit_does_not_forward_model_provider_credentials() -> None:
    request_body: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        request_body.update(json.loads(request.content))
        return httpx.Response(202, json={"run_id": "run-1"})

    config = SimpleNamespace(
        dittobench_api_url="http://dittobench.test",
        run_size="full",
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        client = DittobenchClient(config, http)  # type: ignore[arg-type]
        source_free_run = await client._submit(
            tarball_url=None,
            bench_version=8,
            dataset_sha256="12" * 32,
            screened_image_url="https://example.test/image.tar",
            screened_image_sha256="34" * 32,
            screened_image_size_bytes=123,
            screened_image_id="sha256:" + "56" * 32,
            screened_image_ref=(
                "ditto-screen/550e8400-e29b-41d4-a716-446655440000:latest"
            ),
        )
        assert source_free_run == "run-1"
        assert "tarball_url" not in request_body
        request_body.clear()
        run_id = await client._submit(
            tarball_url="https://example.test/agent.tgz",
            bench_version=8,
            dataset_sha256="12" * 32,
            screened_image_url="https://example.test/image.tar",
            screened_image_sha256="34" * 32,
            screened_image_size_bytes=123,
            screened_image_id="sha256:" + "56" * 32,
            screened_image_ref=(
                "ditto-screen/550e8400-e29b-41d4-a716-446655440000:latest"
            ),
        )

    assert run_id == "run-1"
    assert request_body == {
        "tarball_url": "https://example.test/agent.tgz",
        "run_size": "full",
        "screened_image_url": "https://example.test/image.tar",
        "screened_image_sha256": "34" * 32,
        "screened_image_size_bytes": 123,
        "screened_image_id": "sha256:" + "56" * 32,
        "screened_image_ref": (
            "ditto-screen/550e8400-e29b-41d4-a716-446655440000:latest"
        ),
        "dataset_sha256": "12" * 32,
        "bench_version": 8,
    }


@pytest.mark.asyncio
async def test_v7_submit_echoes_exact_ticket_inference_identity() -> None:
    request_body: dict[str, object] = {}
    request_path = ""
    grant_id = UUID("00000000-0000-0000-0000-000000000001")
    agent_id = UUID("00000000-0000-0000-0000-000000000002")
    deadline = datetime(2026, 7, 21, 22, 0, tzinfo=UTC)

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal request_path
        request_path = request.url.path
        request_body.update(json.loads(request.content))
        return httpx.Response(202, json={"run_id": "run-v7"})

    config = SimpleNamespace(
        dittobench_api_url="http://dittobench.test",
        run_size="full",
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        client = DittobenchClient(config, http)  # type: ignore[arg-type]
        await client._submit(
            tarball_url="https://example.test/agent.tgz",
            bench_version=8,
            seed=1,
            dataset_sha256="12" * 32,
            screened_image_url="https://example.test/image.tar",
            screened_image_sha256="34" * 32,
            screened_image_size_bytes=123,
            screened_image_id="sha256:" + "56" * 32,
            screened_image_ref=(
                "ditto-screen/550e8400-e29b-41d4-a716-446655440000:latest"
            ),
            inference_session_id="session-v7",
            inference_grant_id=grant_id,
            inference_agent_id=agent_id,
            inference_slot_id="slot-3",
            inference_ticket_deadline=deadline,
        )

    assert request_path == "/v2/score"
    assert request_body["inference_session_id"] == "session-v7"
    assert request_body["inference_grant_id"] == str(grant_id)
    assert request_body["inference_agent_id"] == str(agent_id)
    assert request_body["inference_slot_id"] == "slot-3"
    assert request_body["inference_ticket_deadline"] == deadline.isoformat()


@pytest.mark.asyncio
async def test_v7_submit_rejects_incomplete_ticket_inference_identity() -> None:
    config = SimpleNamespace(
        dittobench_api_url="http://dittobench.test",
        run_size="full",
    )
    async with httpx.AsyncClient() as http:
        client = DittobenchClient(config, http)  # type: ignore[arg-type]
        with pytest.raises(DittobenchError, match="identity must be complete"):
            await client._submit(
                tarball_url="https://example.test/agent.tgz",
                bench_version=8,
                dataset_sha256="12" * 32,
                screened_image_url="https://example.test/image.tar",
                screened_image_sha256="34" * 32,
                screened_image_size_bytes=123,
                screened_image_id="sha256:" + "56" * 32,
                screened_image_ref=(
                    "ditto-screen/550e8400-e29b-41d4-a716-446655440000:latest"
                ),
                inference_session_id="session-v7",
                inference_grant_id=UUID("00000000-0000-0000-0000-000000000001"),
            )


@pytest.mark.asyncio
async def test_submit_forwards_verified_screened_image_contract() -> None:
    request_body: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        request_body.update(json.loads(request.content))
        return httpx.Response(202, json={"run_id": "run-image"})

    config = SimpleNamespace(
        dittobench_api_url="http://dittobench.test",
        run_size="full",
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        client = DittobenchClient(config, http)  # type: ignore[arg-type]
        await client._submit(
            tarball_url="https://example.test/agent.tgz",
            bench_version=8,
            tarball_sha256="ab" * 32,
            dataset_sha256="56" * 32,
            screened_image_url="https://example.test/image.tar",
            screened_image_sha256="12" * 32,
            screened_image_size_bytes=123,
            screened_image_id="sha256:" + "34" * 32,
            screened_image_ref=(
                "ditto-screen/550e8400-e29b-41d4-a716-446655440000:latest"
            ),
        )

    assert request_body["screened_image_url"] == "https://example.test/image.tar"
    assert request_body["screened_image_sha256"] == "12" * 32
    assert request_body["screened_image_size_bytes"] == 123
    assert request_body["screened_image_id"] == "sha256:" + "34" * 32
    assert request_body["screened_image_ref"] == (
        "ditto-screen/550e8400-e29b-41d4-a716-446655440000:latest"
    )


@pytest.mark.asyncio
async def test_submit_rejects_partial_screened_image_contract_before_request() -> None:
    requested = False

    def handler(_: httpx.Request) -> httpx.Response:
        nonlocal requested
        requested = True
        return httpx.Response(202, json={"run_id": "should-not-run"})

    config = SimpleNamespace(
        dittobench_api_url="http://dittobench.test",
        run_size="full",
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        client = DittobenchClient(config, http)  # type: ignore[arg-type]
        with pytest.raises(DittobenchError, match="must be complete"):
            await client._submit(
                tarball_url="https://example.test/agent.tgz",
                bench_version=8,
                screened_image_url="https://example.test/image.tar",
            )

    assert requested is False


@pytest.mark.asyncio
@pytest.mark.parametrize("empty_field", ["url", "sha256", "id", "ref"])
async def test_submit_rejects_empty_screened_image_identity(empty_field: str) -> None:
    requested = False

    def handler(_: httpx.Request) -> httpx.Response:
        nonlocal requested
        requested = True
        return httpx.Response(202, json={"run_id": "should-not-run"})

    config = SimpleNamespace(
        dittobench_api_url="http://dittobench.test",
        run_size="full",
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        client = DittobenchClient(config, http)  # type: ignore[arg-type]
        with pytest.raises(DittobenchError, match="cannot be empty"):
            await client._submit(
                tarball_url="https://example.test/agent.tgz",
                bench_version=8,
                screened_image_url=(
                    "" if empty_field == "url" else "https://example.test/image.tar"
                ),
                screened_image_sha256="" if empty_field == "sha256" else "12" * 32,
                screened_image_size_bytes=123,
                screened_image_id=(
                    "" if empty_field == "id" else "sha256:" + "34" * 32
                ),
                screened_image_ref=(
                    ""
                    if empty_field == "ref"
                    else "ditto-screen/550e8400-e29b-41d4-a716-446655440000:latest"
                ),
            )

    assert requested is False


@pytest.mark.asyncio
async def test_timeout_tolerates_older_scorer_without_cancel_route() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "DELETE":
            return httpx.Response(405)
        return httpx.Response(200, json={"run_id": "run-1", "status": "running"})

    config = SimpleNamespace(
        dittobench_api_url="http://dittobench.test",
        dittobench_timeout_seconds=0.01,
        dittobench_poll_seconds=0.02,
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        client = DittobenchClient(config, http)  # type: ignore[arg-type]
        with pytest.raises(DittobenchError, match="did not finish"):
            await client._poll("run-1", expected_bench_version=8)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("poll", "match"),
    [
        (lambda: httpx.Response(400, text="bad run id"), "poll rejected"),
        (lambda: httpx.Response(200, json=["running"]), "not a JSON object"),
        (lambda: httpx.Response(200, text="<html>bad gateway"), "not a JSON object"),
    ],
    ids=["non-200", "non-object", "invalid-json"],
)
async def test_unreadable_poll_cancels_background_run(
    poll: Callable[[], httpx.Response], match: str
) -> None:
    methods: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        methods.append(request.method)
        if request.method == "DELETE":
            return httpx.Response(202, json={"status": "failed"})
        return poll()

    config = SimpleNamespace(
        dittobench_api_url="http://dittobench.test",
        dittobench_timeout_seconds=60,
        dittobench_poll_seconds=0.01,
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        client = DittobenchClient(config, http)  # type: ignore[arg-type]
        with pytest.raises(DittobenchError, match=match):
            await client._poll("run-1", expected_bench_version=8)

    assert methods == ["GET", "DELETE"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "poll",
    [
        lambda: httpx.Response(503, text="scorer restarting"),
        lambda: httpx.Response(502, text="bad gateway"),
        lambda: httpx.Response(404, text="run not found"),
        lambda: (_ for _ in ()).throw(httpx.ConnectError("connection reset")),
    ],
    ids=["503", "502", "lost-run-404", "transport-error"],
)
async def test_unavailable_scorer_poll_is_infrastructure_not_miner_fault(
    poll: Callable[[], httpx.Response],
) -> None:
    """Our scorer restarting must not spend the miner's attempt (SN-445)."""
    methods: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        methods.append(request.method)
        if request.method == "DELETE":
            return httpx.Response(202, json={"status": "failed"})
        return poll()

    config = SimpleNamespace(
        dittobench_api_url="http://dittobench.test",
        dittobench_timeout_seconds=60,
        dittobench_poll_seconds=0.01,
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        client = DittobenchClient(config, http)  # type: ignore[arg-type]
        with pytest.raises(ValidatorInfrastructureError) as caught:
            await client._poll("run-1", expected_bench_version=8)

    assert caught.value.code == "scorer_poll_unavailable"
    assert methods == ["GET", "GET", "GET", "DELETE"]


@pytest.mark.asyncio
async def test_scorer_outage_that_outlasts_the_budget_is_infrastructure() -> None:
    """An unreadable scorer at budget expiry is ours, not a miner timeout."""
    methods: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        methods.append(request.method)
        if request.method == "DELETE":
            return httpx.Response(202, json={"status": "failed"})
        return httpx.Response(503, text="scorer restarting")

    config = SimpleNamespace(
        dittobench_api_url="http://dittobench.test",
        dittobench_timeout_seconds=0.05,
        dittobench_poll_seconds=0.2,
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        client = DittobenchClient(config, http)  # type: ignore[arg-type]
        with pytest.raises(ValidatorInfrastructureError) as caught:
            await client._poll("run-1", expected_bench_version=8)

    assert caught.value.code == "scorer_poll_unavailable"
    assert "last 503: scorer restarting" in str(caught.value)
    assert methods[-1] == "DELETE"
    assert methods.count("GET") < 3


@pytest.mark.asyncio
async def test_terminal_failed_run_is_not_cancelled() -> None:
    methods: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        methods.append(request.method)
        return httpx.Response(
            200, json={"run_id": "run-1", "status": "failed", "error": "boom"}
        )

    config = SimpleNamespace(
        dittobench_api_url="http://dittobench.test",
        dittobench_timeout_seconds=60,
        dittobench_poll_seconds=0.01,
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        client = DittobenchClient(config, http)  # type: ignore[arg-type]
        with pytest.raises(DittobenchError, match="failed: boom"):
            await client._poll("run-1", expected_bench_version=8)

    assert methods == ["GET"]


def _done_job() -> dict[str, object]:
    return {
        "status": "done",
        "bench_version": 8,
        "run_id": "private-run-id",
        "seed": 42,
        "error": "private error body",
        "partial": [{"case_id": "private-case", "expected": ["private-tool"]}],
        "progress": {"stage": "scoring", "done": 114, "total": 114},
        "report": {
            "run_id": "private-run-id",
            "composite": 0.9,
            "tool_mean": 0.9,
            "memory_mean": 0.9,
            "median_ms": 100,
            "n": 114,
            "generated_at": "2026-07-14T12:00:00Z",
            "per_case": [],
            "details": {"bench_version": 8},
        },
    }


def _poll_config() -> SimpleNamespace:
    return SimpleNamespace(
        dittobench_api_url="http://dittobench.test",
        dittobench_timeout_seconds=1.0,
        dittobench_poll_seconds=0.0,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("expected", "job_version", "report_version"),
    [(8, 7, 8), (8, 8, 7)],
)
async def test_current_poll_rejects_job_or_report_version_mismatch(
    expected: int, job_version: int, report_version: int
) -> None:
    payload = _done_job()
    payload["bench_version"] = job_version
    report = cast(dict[str, object], payload["report"])
    report["details"] = {"bench_version": report_version}

    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=payload)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        client = DittobenchClient(cast(Any, _poll_config()), http)
        with pytest.raises(DittobenchError, match="benchmark version mismatch"):
            await client._poll("run-v3", expected_bench_version=expected)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "expected_bench_version", [None, 0, 1, 6, _UNSHIPPED_BENCH_VERSION]
)
async def test_poll_rejects_missing_or_unsupported_expected_version(
    expected_bench_version: int | None,
) -> None:
    async with httpx.AsyncClient() as http:
        client = DittobenchClient(cast(Any, _poll_config()), http)
        with pytest.raises(DittobenchError, match="unsupported benchmark version"):
            await client._poll(
                "run-unknown", expected_bench_version=expected_bench_version
            )


@pytest.mark.asyncio
async def test_relay_recovery_exhaustion_reaches_failure_detail() -> None:
    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "status": "failed",
                "error": "private relay error",
                "failure": {
                    "kind": "validator_infrastructure",
                    "code": "model_relay_unavailable",
                    "retryable": True,
                    "diagnostics": {"relay_cause": "provider_recovery_exhausted"},
                },
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        with pytest.raises(ValidatorInfrastructureError) as caught:
            await DittobenchClient(cast(Any, _poll_config()), http)._poll(
                "run-1", expected_bench_version=8
            )
    assert caught.value.code == ("model_relay_unavailable:provider_recovery_exhausted")
    assert failure_detail(caught.value) == caught.value.code


@pytest.mark.asyncio
async def test_unchanged_progress_watchdog_cancels_despite_heartbeats(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = 0.0
    methods: list[str] = []
    heartbeats: list[DittobenchProgressSnapshot] = []

    async def advance(_seconds: float) -> None:
        nonlocal clock
        clock += 300.0

    async def heartbeat(snapshot: DittobenchProgressSnapshot) -> None:
        heartbeats.append(snapshot)

    def handler(request: httpx.Request) -> httpx.Response:
        methods.append(request.method)
        if request.method == "DELETE":
            return httpx.Response(202)
        return httpx.Response(
            200,
            json={
                "status": "running",
                "progress": {"done": 12, "total": 114},
            },
        )

    monkeypatch.setattr("ditto.validator.dittobench.time.monotonic", lambda: clock)
    monkeypatch.setattr("ditto.validator.dittobench.asyncio.sleep", advance)
    config = SimpleNamespace(
        dittobench_api_url="http://dittobench.test",
        dittobench_timeout_seconds=5_000.0,
        dittobench_poll_seconds=300.0,
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        with pytest.raises(ValidatorInfrastructureError) as caught:
            await DittobenchClient(cast(Any, config), http)._poll(
                "stalled-run",
                expected_bench_version=8,
                progress_callback=heartbeat,
            )

    assert caught.value.code == "scorer_progress_stalled"
    assert len(heartbeats) == 4
    assert methods == ["GET", "GET", "GET", "GET", "DELETE"]


def _fail_job_body(detail: str) -> dict[str, str]:
    return {
        "validator_hotkey": "5" + "A" * 47,
        "agent_id": "550e8400-e29b-41d4-a716-446655440000",
        "ticket_deadline": "2026-07-14T12:30:00Z",
        "reason": "scoring_error",
        "failure_detail": detail,
        "nonce": "550e8400-e29b-41d4-a716-446655440001",
        "requested_at": "2026-07-14T12:00:00Z",
        "signature": "ab" * 64,
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "failure",
    [
        # What dittobench-api actually sends for an agent-attributable decline.
        {
            "kind": "sandbox_failure",
            "code": "inference_allowance_exhausted",
            "retryable": False,
        },
        # A healthy broker observed no authoritative chat request at all.
        {
            "kind": "sandbox_failure",
            "code": "model_inference_required",
            "retryable": False,
        },
        # Pre-reservation 4xx is the agent's bytes, but not a spent grant.
        {
            "kind": "sandbox_failure",
            "code": "inference_request_rejected",
            "retryable": False,
        },
        # The same code smuggled under the no-fault KIND. Rejected because the
        # code is not in the allowlist.
        {
            "kind": "validator_infrastructure",
            "code": "inference_allowance_exhausted",
            "retryable": True,
        },
    ],
)
async def test_agent_attributable_inference_failures_stay_the_agents(
    failure: dict[str, object],
) -> None:
    """Terminal agent inference outcomes never become no-fault retries.

    ``inference_allowance_exhausted`` means the harness spent the request-count
    or token allowance its own ticket granted, or sent one request too large to
    reserve (platform decline codes 4102/4104/4109). The lease was alive and the
    platform healthy throughout. ``inference_request_rejected`` means the
    platform refused the request bytes before reserving capacity -- still the
    agent's, but not a spent grant. ``model_inference_required`` means the broker
    was healthy, the harness made no authoritative chat request, AND the scorer
    could not prove the harness was able to reach the broker at all -- a PROVEN
    zero-inference run is not a failure and never reaches this path (see
    ``test_proven_zero_inference_polls_back_as_an_ordinary_score``).

    ``infrastructure`` mints a retry grant, RAISES the attempt cap, and
    re-leases, so an agent that reliably exhausts its own allowance would
    re-lease itself forever -- the mnemox loop, arriving through the inference
    lane instead of the sandbox. Both spellings below must land on
    ``scoring_error``, so the guarantee holds even if a future scorer sends the
    wrong envelope for this code.
    """

    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "status": "failed",
                "error": "harness exhausted its inference allowance",
                "failure": failure,
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        with pytest.raises(DittobenchError) as raised:
            await DittobenchClient(cast(Any, _poll_config()), http)._poll(
                "run-1", expected_bench_version=8
            )
        assert not isinstance(raised.value, ValidatorInfrastructureError)
        expected_code = (
            str(failure["code"]) if failure["kind"] == "sandbox_failure" else None
        )
        assert raised.value.code == expected_code
        if expected_code is not None:
            assert failure_detail(raised.value) == expected_code
        if expected_code == "model_inference_required":
            assert "made no authoritative model call" in str(raised.value)
            assert "exhausted" not in str(raised.value)
        if expected_code == "inference_request_rejected":
            assert "rejected before reservation" in str(raised.value)
            assert "exhausted" not in str(raised.value)


@pytest.mark.asyncio
async def test_pre_reservation_413_is_request_too_large() -> None:
    failure = {
        "kind": "sandbox_failure",
        "code": "inference_request_rejected",
        "retryable": False,
        "diagnostics": {
            "admission_taxonomy": {
                "request_too_large": {
                    "count": 2,
                    "http_status": 413,
                    "first": "2026-09-24T00:00:00Z",
                    "last": "2026-09-24T00:00:02Z",
                }
            }
        },
    }

    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "status": "failed",
                "error": "harness inference request rejected",
                "failure": failure,
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        with pytest.raises(DittobenchError) as raised:
            await DittobenchClient(cast(Any, _poll_config()), http)._poll(
                "run-1", expected_bench_version=8
            )
    assert raised.value.code == "inference_request_rejected:request_too_large"
    assert failure_detail(raised.value) == raised.value.code
    assert "exhausted" not in str(raised.value)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "non_agent_code",
    [
        "stale_session",
        "grant_not_servable",
        "grant_rate_denied",
        "platform_capacity",
        "provider_failure",
    ],
)
async def test_mixed_admission_taxonomy_preserves_non_agent_code(
    non_agent_code: str,
) -> None:
    failure = {
        "kind": "sandbox_failure",
        "code": "inference_request_rejected",
        "retryable": False,
        "diagnostics": {
            "admission_taxonomy": {
                "request_too_large": {"count": 3},
                non_agent_code: {"count": 1},
            }
        },
    }

    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"status": "failed", "failure": failure})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        with pytest.raises(DittobenchError) as raised:
            await DittobenchClient(cast(Any, _poll_config()), http)._poll(
                "run-1", expected_bench_version=8
            )
    assert raised.value.code == f"inference_request_rejected:{non_agent_code}"


@pytest.mark.asyncio
async def test_progress_callback_failure_cannot_abort_completed_report() -> None:
    responses = [
        {"status": "queued"},
        {"status": "building"},
        {"status": "generating"},
        {"status": "running", "progress": {"done": 51, "total": 114}},
        {"status": "scoring", "progress": {"done": 114, "total": 114}},
        _done_job(),
    ]

    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=responses.pop(0))

    attempts = 0

    async def broken_callback(_: DittobenchProgressSnapshot) -> None:
        nonlocal attempts
        attempts += 1
        raise RuntimeError("telemetry sink unavailable")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        report = await DittobenchClient(cast(Any, _poll_config()), http)._poll(
            "private-run-id",
            progress_callback=broken_callback,
            expected_bench_version=8,
        )

    assert report.run_id == "private-run-id"
    assert report.composite == 0.9
    assert attempts == 6


_TRANSCRIPT = b'{"run_id":"private-run-id","cases":[{"case_id":"a","response":{}}]}'


def _done_job_with_transcript(declared: str) -> dict[str, object]:
    job = _done_job()
    job["transcript_sha256"] = declared
    return job


def _done_v9_job(*, declare_transcript: bool = True) -> dict[str, object]:
    declared = hashlib.sha256(_TRANSCRIPT).hexdigest()
    vector = json.loads(_V9_CONTRACT_VECTOR.read_text())["vectors"][0]
    evidence = vector["details"]
    evidence["run_id"] = "private-run-id"
    evidence["transcript_sha256"] = declared
    validated = V9BaseEvidence.model_validate(evidence)

    job = _done_job()
    job["bench_version"] = 9
    if declare_transcript:
        job["transcript_sha256"] = declared
    report = cast(dict[str, object], job["report"])
    report.update(
        {
            "composite": validated.effective_composite_micros / 1_000_000,
            "composite_stderr": (validated.effective_stderr_micros / 1_000_000),
            "base_evidence_sha256": validated.digest_hex(),
            "details": {
                "bench_version": 9,
                "dataset_sha256": validated.dataset_sha256,
                "transcript_sha256": declared,
                "v9_base": evidence,
            },
        }
    )
    return job


def _done_zero_inference_job(bench_version: int) -> dict[str, object]:
    """The signed report a PROVEN zero-inference run now returns on v9+.

    The model-use gate reads ``zero_inference`` with factor ``0``, the enforce
    multiplier collapses the effective composite to ``0``, and the root is
    signed exactly like any other score. v12 also binds model_dependence.
    """
    from ditto_screening_protocol.bench_v9 import V9ScoreGateEvidence

    declared = hashlib.sha256(_TRANSCRIPT).hexdigest()
    evidence = json.loads(_V9_CONTRACT_VECTOR.read_text())["vectors"][0]["details"]
    evidence["run_id"] = "private-run-id"
    evidence["transcript_sha256"] = declared
    evidence["bench_version"] = bench_version
    evidence["score_gates"]["bench_version"] = bench_version
    if bench_version >= 12:
        evidence["score_gates"]["model_dependence"] = {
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
    if bench_version >= 13:
        evidence["score_gates"]["claim_provenance"] = {
            "administered_cases": 0,
            "eligible_cases": 0,
            "not_model_emitted_cases": 0,
            "answer_in_prompt_cases": 0,
            "flagged_cases": 0,
            "unattributed_call_cases": 0,
            "unsettled_cases": 0,
            "zeroed_cases": 0,
            "attribution_complete": True,
            "posture": "shadow",
            "flagged_bps": 0,
            "result": "not_applicable",
            "factor_bps": 10000,
        }
    model_use = evidence["score_gates"]["model_use"]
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
    evidence["score_gates_sha256"] = V9ScoreGateEvidence.model_validate(
        evidence["score_gates"]
    ).digest_hex()
    evidence["semantic_gate_factor_bps"] = 0
    evidence["applied_gate_factor_bps"] = 0
    evidence["effective_composite_micros"] = 0
    evidence["effective_stderr_micros"] = 0
    validated = V9BaseEvidence.model_validate(evidence)

    job = _done_job()
    job["bench_version"] = bench_version
    job["transcript_sha256"] = declared
    report = cast(dict[str, object], job["report"])
    report.update(
        {
            "composite": 0.0,
            "composite_stderr": 0.0,
            "tool_mean": 0.0,
            "memory_mean": 0.0,
            "base_evidence_sha256": validated.digest_hex(),
            "details": {
                "bench_version": bench_version,
                "dataset_sha256": validated.dataset_sha256,
                "transcript_sha256": declared,
                "v9_base": evidence,
            },
        }
    )
    return job


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "bench_version",
    [version for version in SUPPORTED_BENCH_VERSIONS if version >= 9],
)
async def test_proven_zero_inference_polls_back_as_an_ordinary_score(
    bench_version: int,
) -> None:
    """A composite of exactly 0.00 is a score, and the validator submits it.

    The scorer used to terminate a v10/v11 zero-inference run as
    ``model_inference_required`` because its proven-zero branch was pinned to
    ``== 9``. The submission then produced no row at that version, and the
    single-version ledger went on ranking the agent on its saturated v10
    composite -- so the anti-template-fitting bench could never touch it.

    Now the run comes back ``done`` with a signed composite of ``0.0``. There
    must be no zero-composite special case anywhere on this path: no error, no
    retry, no infrastructure reclassification. Just a score.
    """
    job = _done_zero_inference_job(bench_version)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/transcript"):
            return httpx.Response(200, content=_TRANSCRIPT)
        return httpx.Response(200, json=job)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        client = DittobenchClient(cast(Any, _poll_config()), http)
        report = await client._poll(
            "private-run-id", expected_bench_version=bench_version
        )

    assert report.composite == 0.0
    assert report.bench_version == bench_version
    assert report.base_evidence_sha256
    v9_base = cast(dict[str, Any], (report.details or {})["v9_base"])
    assert v9_base["score_gates"]["model_use"]["result"] == "zero_inference"
    assert v9_base["applied_gate_factor_bps"] == 0


def _transcript_handler(declared: str, body: bytes) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/transcript"):
            return httpx.Response(200, content=body)
        return httpx.Response(200, json=_done_job_with_transcript(declared))

    return httpx.MockTransport(handler)


@pytest.mark.asyncio
async def test_poll_without_transcript_keeps_legacy_shape() -> None:
    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=_done_job())

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        client = DittobenchClient(cast(Any, _poll_config()), http)
        report = await client._poll("private-run-id", expected_bench_version=8)

    assert report.details == {"bench_version": 8}
    assert client.last_transcript is None


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["undeclared", "rejected", "mismatch"])
async def test_v9_poll_rejects_unavailable_transcript_evidence(failure: str) -> None:
    payload = _done_v9_job(declare_transcript=failure != "undeclared")

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/transcript"):
            if failure == "rejected":
                return httpx.Response(503)
            body = b"tampered" if failure == "mismatch" else _TRANSCRIPT
            return httpx.Response(200, content=body)
        return httpx.Response(200, json=payload)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        client = DittobenchClient(cast(Any, _poll_config()), http)
        with pytest.raises(
            ValidatorInfrastructureError,
            match="benchmark v9\\+ transcript evidence unavailable",
        ):
            await client._poll("private-run-id", expected_bench_version=9)

    assert client.last_transcript is None
    assert client.take_transcript("private-run-id") is None


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["missing", "digest_mismatch"])
async def test_v9_poll_rejects_invalid_base_evidence(failure: str) -> None:
    payload = _done_v9_job()
    report = cast(dict[str, object], payload["report"])
    details = cast(dict[str, object], report["details"])
    if failure == "missing":
        report.pop("base_evidence_sha256")
        details.pop("v9_base")
    else:
        report["base_evidence_sha256"] = "00" * 32

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/transcript"):
            return httpx.Response(200, content=_TRANSCRIPT)
        return httpx.Response(200, json=payload)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        client = DittobenchClient(cast(Any, _poll_config()), http)
        with pytest.raises(
            ValidatorInfrastructureError,
            match="benchmark v9 base evidence unavailable",
        ):
            await client._poll("private-run-id", expected_bench_version=9)

    assert client.last_transcript is None
    assert client.take_transcript("private-run-id") is None


class TestPlatformRouteProofGap:
    """An unfinished platform route challenge is not the agent's failure.

    It must retry inside the ordinary attempt budget: recoverable, because the
    next run challenges the route again, but never no-fault, because a grant
    would raise the attempt cap and re-lease without bound.
    """

    def _payload(self, code: str, kind: str, retryable: bool) -> dict[str, object]:
        return {"failure": {"kind": kind, "code": code, "retryable": retryable}}


class TestSeedDeadlineExceeded:
    """A ``/seed`` that outlives the scorer's deadline is named, not no-fault.

    ditto-subnet#2921: one validator's stalled seeds arrived as anonymous
    ``scoring_error`` while the same artifacts seeded in minutes elsewhere. The
    code must reach ``failure_detail``, but a harness that really embeds too
    slowly must still run out of ordinary attempts.
    """

    _FAILURE = {
        "kind": "validator_infrastructure",
        "code": "seed_deadline_exceeded",
        "retryable": True,
    }

    def test_never_mints_a_no_fault_grant(self) -> None:
        assert "seed_deadline_exceeded" in dittobench._BOUNDED_RETRY_CODES
        assert "seed_deadline_exceeded" not in dittobench._SANDBOX_INFRASTRUCTURE_CODES
        payload: dict[str, object] = {"failure": self._FAILURE}
        assert dittobench._sandbox_infrastructure_failure_code(payload) is None
        assert dittobench._agent_attributable_failure_code(payload) is None
        assert dittobench._platform_route_proof_gap(payload) is False

    def test_requires_the_retryable_infrastructure_shape(self) -> None:
        for kind, retryable in (
            ("sandbox_failure", True),
            ("validator_infrastructure", False),
        ):
            payload: dict[str, object] = {
                "failure": {**self._FAILURE, "kind": kind, "retryable": retryable}
            }
            assert dittobench._bounded_retry_failure_code(payload) is None

    @pytest.mark.asyncio
    async def test_poll_hands_back_the_named_code(self) -> None:
        def handler(_: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                json={
                    "status": "failed",
                    "error": "seeding v8 tool routing state failed: "
                    "seed deadline exceeded",
                    "failure": self._FAILURE,
                },
            )

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            with pytest.raises(DittobenchError) as raised:
                await DittobenchClient(cast(Any, _poll_config()), http)._poll(
                    "run-1", expected_bench_version=13
                )
        assert type(raised.value) is DittobenchError
        assert raised.value.code == "seed_deadline_exceeded"
        assert failure_detail(raised.value) == "seed_deadline_exceeded"


# --- container log tail ----------------------------------------------------
#
# The failure this whole path exists for: agent 5fdadd33 burned four validator
# leases in 82-108s each and every one handed back a bare `scoring_error`. The
# scorer had the harness's own output the entire time -- bounded, redacted, and
# attached to the failure envelope -- and nothing downstream read it.

_TAIL = "thread 'main' panicked at src/main.rs:42: cannot open /data/index"


def _failed_run(
    *,
    failure: dict[str, object] | None = None,
    error: str = "private scorer message",
) -> httpx.MockTransport:
    body: dict[str, object] = {"status": "failed", "error": error}
    if failure is not None:
        body["failure"] = failure
    return httpx.MockTransport(lambda _: httpx.Response(200, json=body))


@pytest.mark.asyncio
async def test_container_log_tail_rides_the_unclassified_scoring_error() -> None:
    """The 5fdadd33 shape: no agent code, no infrastructure code, just a death.

    This is the branch that produced an unreadable `scoring_error`, so it is the
    one that most needs the tail. The tail must reach the exception without
    being folded into the message, which is what `failure_detail` is derived
    from -- mixing them would turn the one machine-groupable field into prose.
    """
    async with httpx.AsyncClient(
        transport=_failed_run(
            failure={
                "kind": "sandbox_failure",
                "code": "",
                "retryable": False,
                "diagnostics": {"container_log_tail": _TAIL},
            },
        )
    ) as http:
        with pytest.raises(DittobenchError) as caught:
            await DittobenchClient(cast(Any, _poll_config()), http)._poll(
                "run-1", expected_bench_version=8
            )

    assert caught.value.container_log_tail == _TAIL
    assert container_log_tail(caught.value) == _TAIL
    # The tail travels beside the detail, never inside it.
    assert _TAIL not in failure_detail(caught.value)


@pytest.mark.asyncio
async def test_container_log_tail_survives_infrastructure_classification() -> None:
    """A classified fault keeps its code AND gains the tail.

    The scorer attaches the tail to every failed sandbox run, so binding it to
    one branch would lose it on exactly the failures hardest to read remotely.
    The existing privacy invariant still holds: the scorer's own error prose
    must not reach the exception message.
    """
    private_marker = "private-container-id-and-miner-output"
    async with httpx.AsyncClient(
        transport=_failed_run(
            error=private_marker,
            failure={
                "kind": "validator_infrastructure",
                "code": "embedding_provider_unavailable",
                "retryable": True,
                "diagnostics": {"container_log_tail": _TAIL},
            },
        )
    ) as http:
        with pytest.raises(ValidatorInfrastructureError) as caught:
            await DittobenchClient(cast(Any, _poll_config()), http)._poll(
                "run-1", expected_bench_version=8
            )

    assert caught.value.code == "embedding_provider_unavailable"
    assert caught.value.container_log_tail == _TAIL
    assert private_marker not in str(caught.value)


def test_overlong_container_log_tail_announces_its_cut() -> None:
    """An over-long tail is truncated visibly, and within the wire bound.

    Enforced on the sending side for the same reason `failure_detail` is: an
    overlong field is rejected 422 and loses the whole hand-back, turning a
    diagnosis into the silent expiry this field exists to prevent.
    """
    error = DittobenchError("boom", container_log_tail="x" * 9000)
    bounded = container_log_tail(error)

    assert bounded is not None
    assert len(bounded) <= CONTAINER_LOG_TAIL_MAX_LENGTH
    assert bounded.endswith("chars]")
    assert "9000" in bounded


@pytest.mark.asyncio
async def test_confirmation_progress_poll_accepts_counts_and_skips_malformed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[tuple[int, int]] = []
    responses: list[object] = [
        httpx.ConnectError("control plane unreachable"),
        httpx.Response(500),
        httpx.Response(200, json={"ready": False}),
        httpx.Response(200, content=b"{"),
        httpx.Response(200, json={"ready": True, "done": "3", "total": 48}),
        httpx.Response(200, json={"ready": True, "done": 7, "total": 3}),
        httpx.Response(200, json={"ready": True, "done": 7, "total": 48}),
    ]
    sleeps = 0

    def handler(_: httpx.Request) -> httpx.Response:
        if not responses:
            return httpx.Response(200, json={"ready": False})
        item = responses.pop(0)
        if isinstance(item, Exception):
            raise item
        assert isinstance(item, httpx.Response)
        return item

    async def fake_sleep(_: float) -> None:
        nonlocal sleeps
        sleeps += 1
        if sleeps > 20:
            raise asyncio.CancelledError

    async def record(done: int, total: int) -> None:
        seen.append((done, total))

    monkeypatch.setattr("ditto.validator.dittobench.asyncio.sleep", fake_sleep)
    config = SimpleNamespace(
        dittobench_api_url="http://dittobench.test",
        dittobench_control_token="control-token",
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        client = DittobenchClient(cast(Any, config), http)
        with pytest.raises(asyncio.CancelledError):
            await client._poll_confirmation_progress(record)

    assert seen == [(7, 48)]


@pytest.mark.asyncio
async def test_confirmation_progress_callback_failure_does_not_stop_polling(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[tuple[int, int]] = []
    sleeps = 0

    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"ready": True, "done": 3, "total": 48})

    async def fake_sleep(_: float) -> None:
        nonlocal sleeps
        sleeps += 1
        if sleeps > 3:
            raise asyncio.CancelledError

    async def broken(done: int, total: int) -> None:
        seen.append((done, total))
        raise RuntimeError("telemetry sink unavailable")

    monkeypatch.setattr("ditto.validator.dittobench.asyncio.sleep", fake_sleep)
    config = SimpleNamespace(
        dittobench_api_url="http://dittobench.test",
        dittobench_control_token="control-token",
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        client = DittobenchClient(cast(Any, config), http)
        with pytest.raises(asyncio.CancelledError):
            await client._poll_confirmation_progress(broken)

    assert seen == [(3, 48), (3, 48), (3, 48)]


@pytest.mark.asyncio
async def test_confirmation_progress_cancel_during_poll_cleanup_stays_cancelled() -> (
    None
):
    started = asyncio.Event()

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(200, json={"ready": True, "done": 1, "total": 48})
        return httpx.Response(200, json={"purpose": "v9_confirmation_bundle"})

    async def hang_callback(_done: int, _total: int) -> None:
        started.set()
        await asyncio.Event().wait()

    config = SimpleNamespace(
        dittobench_api_url="http://dittobench.test",
        dittobench_control_token="control-token",
    )

    async def run() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            client = DittobenchClient(cast(Any, config), http)
            poll_task = asyncio.create_task(
                client._poll_confirmation_progress(hang_callback)
            )
            await started.wait()
            try:
                await asyncio.sleep(3600)
            finally:
                poll_task.cancel()
                await asyncio.wait({poll_task})

    task = asyncio.create_task(run())
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


_SCORER_INFRASTRUCTURE_CODE = re.compile(
    r'(?:Kind:\s*|"kind":\s*)"validator_infrastructure",\s*'
    r'(?:Code:\s*|"code":\s*)"([a-z0-9_]+)"'
)


def _scorer_infrastructure_codes() -> set[str]:
    """Every validator_infrastructure code literal the scored-run scorer emits."""
    return {
        code
        for path in _SCORER_COMMAND.glob("*.go")
        if not path.name.endswith("_test.go")
        for code in _SCORER_INFRASTRUCTURE_CODE.findall(path.read_text())
    }


_HARNESS_MEMORY_BLOCK = {
    "peak_bytes": 1900 << 20,
    "p50_bytes": 600 << 20,
    "p95_bytes": 1700 << 20,
    "samples": 812,
    "sampled_seconds": 1624.0,
    "limit_bytes": 2048 << 20,
}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("failure", "error_type"),
    [
        (
            {"kind": "sandbox_failure", "code": "harness_oom", "retryable": False},
            SandboxOomError,
        ),
        (
            {
                "kind": "validator_infrastructure",
                "code": "host_memory_pressure",
                "retryable": True,
            },
            ValidatorInfrastructureError,
        ),
    ],
)
async def test_failed_run_carries_its_harness_memory_on_the_error(
    failure: dict[str, object], error_type: type[Exception]
) -> None:
    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "status": "failed",
                "error": "private",
                "failure": failure,
                "harness_memory": dict(_HARNESS_MEMORY_BLOCK),
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        client = DittobenchClient(cast(Any, _poll_config()), http)
        with pytest.raises(error_type) as caught:
            await client._poll_attaching_memory("run-1", expected_bench_version=8)
    memory = harness_memory_of(caught.value)
    assert memory is not None and memory.peak_bytes == 1900 << 20
    assert client.take_harness_memory("run-1") is None


@pytest.mark.asyncio
async def test_generator_round_polls_never_cache_harness_memory() -> None:
    """Raw polls have no consumer, so their memory must not crowd the cache."""
    payload = _done_job()
    payload["harness_memory"] = dict(_HARNESS_MEMORY_BLOCK)

    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=payload)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        client = DittobenchClient(cast(Any, _poll_config()), http)
        await client._poll_run(
            "run-1",
            progress_callback=None,
            expected_bench_version=8,
            ticket_deadline=None,
            raw=True,
        )
        assert client.take_harness_memory("run-1") is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "inverted",
    [
        {"p50_bytes": 800 << 20, "p95_bytes": 600 << 20},
        {"p95_bytes": 1950 << 20, "peak_bytes": 1900 << 20},
    ],
)
async def test_inconsistent_harness_memory_is_dropped_not_forwarded(
    inverted: dict[str, int],
) -> None:
    payload = _done_job()
    payload["harness_memory"] = {**_HARNESS_MEMORY_BLOCK, **inverted}

    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=payload)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        client = DittobenchClient(cast(Any, _poll_config()), http)
        await client._poll_attaching_memory("run-1", expected_bench_version=8)
        assert client.take_harness_memory("run-1") is None


@pytest.mark.asyncio
async def test_refused_dueling_report_still_carries_its_harness_memory() -> None:
    """A done run whose report fails dueling verification was still measured."""
    payload = _done_job()  # its report has no details.dueling block
    payload["harness_memory"] = dict(_HARNESS_MEMORY_BLOCK)

    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=payload)

    dueling = DuelingSlice(
        slice_bytes=b"slice",
        expected_slice_sha256="a" * 64,
        owner_key="coldkey:a",
        season_id="s16-0001",
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        client = DittobenchClient(cast(Any, _poll_config()), http)
        with pytest.raises(ValidatorInfrastructureError) as refused:
            await client._poll_attaching_memory(
                "run-1", expected_bench_version=8, dueling_slice=dueling
            )
    assert refused.value.code == "dueling_report_invalid"
    memory = harness_memory_of(refused.value)
    assert memory is not None and memory.p95_bytes == 1700 << 20
    assert client.take_harness_memory("run-1") is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "block", [None, "not-an-object", {"peak_bytes": -1}, {"p50_bytes": 1}]
)
async def test_missing_or_malformed_harness_memory_is_simply_absent(
    block: object,
) -> None:
    payload = _done_job()
    if block is not None:
        payload["harness_memory"] = block

    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=payload)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        client = DittobenchClient(cast(Any, _poll_config()), http)
        await client._poll_attaching_memory("run-1", expected_bench_version=8)
        assert client.take_harness_memory("run-1") is None
