"""In-room Cathedral eval driver (``ditto.validator.cathedral_room``).

The scorer and Platform are an ``httpx.MockTransport``; the container runtime
is a fake. The real :class:`DittobenchClient` runs, so the room exercises the
validator's own prepare/activate/score path.
"""

from __future__ import annotations

import json
import re
import shlex
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import httpx
import pytest
import yaml

from ditto.validator import cathedral_room
from ditto.validator.cathedral_room import (
    EXIT_INFRASTRUCTURE,
    EXIT_INPUT,
    EXIT_OK,
    EXIT_SCORING,
    RoomInputError,
    go_round,
    nearest_rank,
    parse_room_input,
    run_room,
    to_micros,
)
from ditto_cathedral_attestation import (
    ROOM_EGRESS_SCRIPT,
    LeasePublic,
    RunnerPolicy,
    parse_statement,
    per_case_lines,
    sha256_hex,
)
from ditto_cathedral_attestation.canonical import canonical_json
from ditto_cathedral_attestation.testing import FakeCathedral
from ditto_cathedral_attestation.testing import test_lease as make_lease
from ditto_cathedral_attestation.testing import test_policy as make_policy

_REPO = Path(__file__).resolve().parents[3]
AGENT_ID = UUID("550e8400-e29b-41d4-a716-446655440000")
GRANT_ID = UUID("00000000-0000-0000-0000-0000000000aa")
PROXY_URL = "https://dittobench.ai/api/v1/inference/chat/completions"
EXCHANGE_TOKEN = "x" * 40
SCORER = "http://127.0.0.1:8000"


def _policy() -> RunnerPolicy:
    return make_policy(FakeCathedral())


def _deadline() -> datetime:
    return (datetime.now(UTC) + timedelta(hours=3)).replace(microsecond=0)


def _lease(policy: RunnerPolicy, deadline: datetime) -> LeasePublic:
    return make_lease(
        policy,
        agent_id=str(AGENT_ID),
        miner_hotkey="5Fminer",
        screened_image_sha256="34" * 32,
        bench_version=8,
        seed=12345,
        seed_scope="agent",
        dataset_sha256="cd" * 32,
        dueling_season_id=None,
        dueling_slice_sha256=None,
        issued_at=int(datetime.now(UTC).timestamp()) - 60,
        deadline=int(deadline.timestamp()) + 60,
    )


def _room_json(
    *, policy: RunnerPolicy | None = None, edit: Any = None
) -> tuple[bytes, RunnerPolicy, LeasePublic]:
    policy = policy or _policy()
    deadline = _deadline()
    lease = _lease(policy, deadline)
    obj: dict[str, Any] = {
        **lease.to_json(),
        "room_input_schema": cathedral_room.ROOM_INPUT_SCHEMA,
        "runner_policy": policy.to_json(),
        "job": {
            "agent_id": str(AGENT_ID),
            "miner_hotkey": "5Fminer",
            "sha256": "ab" * 32,
            "deadline": deadline.isoformat(),
            "slot_id": "slot-0",
            "seed": 12345,
            "seed_scope": "agent",
            "dataset_sha256": "cd" * 32,
            "run_size": "full",
            "bench_version": 8,
            "minimum_screening_policy_version": 9,
            "requires_screened_image": True,
            "inference": {
                "grant_id": str(GRANT_ID),
                "exchange_url": "https://dittobench.ai/api/v1/inference/exchange",
                "proxy_url": PROXY_URL,
                "allowed_models": ["model-a"],
                "request_budget": 100,
                "token_budget": 100000,
                "expires_at": deadline.isoformat(),
                "provider": "openrouter",
                "profile_revision": "rev-1",
            },
        },
        "artifact": {
            "screened_image_url": "https://storage.test/image.tar",
            "screened_image_sha256": "34" * 32,
            "screened_image_size_bytes": 123,
            "screened_image_id": "sha256:" + "56" * 32,
            "screened_image_ref": f"ditto-screen/{AGENT_ID}:latest",
            "tarball_sha256": "ab" * 32,
        },
        "inference_exchange": {
            "url": (
                "https://platform.test/api/v1/cathedral-eval/leases/"
                f"{lease.lease_id}/inference/exchange"
            ),
            "token": EXCHANGE_TOKEN,
        },
    }
    if edit is not None:
        edit(obj)
    return canonical_json(obj), policy, lease


def _report() -> dict[str, Any]:
    cases: list[dict[str, Any]] = [
        {
            "case_id": f"case-{i}",
            "category": "web_search",
            "kind": "tool" if i % 2 == 0 else "memory",
            "score": [0.5, 0.25, 1.0, 0.1234565][i],
            "tool_score": 0.5,
            "latency_ms": [100, 400, 300, 200][i],
            "called": [],
            "expected": [],
            "inference_cost": (
                {"class": "x", "output_tokens": 50, "factor_bps": 9000}
                if i == 0
                else None
            ),
            "budget_exhausted": i == 3 or None,
        }
        for i in range(4)
    ]
    return {
        "run_id": "run-1",
        "bench_version": 8,
        "composite": 0.4558641234567,
        "composite_stderr": 0.0123455,
        "tool_mean": 0.75,
        "memory_mean": 0.1617,
        "median_ms": 250,
        "n": 4,
        "generated_at": "2026-12-15T12:00:00Z",
        "per_case": cases,
        "details": {
            "bench_version": 8,
            "dataset_sha256": "cd" * 32,
            "token_usage": {
                "prompt_tokens": 1000,
                "completion_tokens": 200,
                "requests": 12,
            },
            "priced_cost": {"cost_nano_usd": 460_000_000},
        },
    }


class FakeRuntime:
    def __init__(self) -> None:
        self.env: Mapping[str, str] | None = None
        self.stopped = False

    async def start(self, env: Mapping[str, str]) -> None:
        self.env = dict(env)

    async def stop(self) -> None:
        self.stopped = True


class Scorer:
    """Scorer control plane + Platform exchange, as one mock transport."""

    def __init__(self, *, run_status: str = "done") -> None:
        self.calls: list[tuple[str, str]] = []
        self.score_body: dict[str, Any] = {}
        self.exchange_body: dict[str, Any] = {}
        self.run_status = run_status
        self.exchange_overrides: dict[str, Any] = {}

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        self.calls.append((request.method, path))
        if path == "/health":
            return httpx.Response(200, json={"ok": True})
        if path == "/v1/capabilities":
            return httpx.Response(200, json={"source_revision": "ab" * 20})
        if path == "/v1/inference/session" and request.method == "POST":
            return httpx.Response(
                201,
                json={
                    "session_id": "sess-1",
                    "activation_secret": "act",
                    "broker_public_key": "A" * 43,
                },
            )
        if path.endswith("/activate"):
            return httpx.Response(200, json={"active": True})
        if path.startswith("/v1/inference/session/") and request.method == "DELETE":
            return httpx.Response(204)
        if path.endswith("/inference/exchange"):
            assert request.headers["Authorization"] == f"Bearer {EXCHANGE_TOKEN}"
            self.exchange_body = json.loads(request.content)
            body = {
                "grant_id": str(GRANT_ID),
                "bearer": "b" * 40,
                "proxy_url": PROXY_URL,
                "expires_at": (datetime.now(UTC) + timedelta(hours=1)).isoformat(),
                "generation": 1,
                "provider": "openrouter",
                "profile_revision": "rev-1",
                "model": "model-a",
                "request_budget": 100,
                "token_budget": 100000,
                **self.exchange_overrides,
            }
            return httpx.Response(200, json=body)
        if path == "/v2/score":
            self.score_body = json.loads(request.content)
            return httpx.Response(202, json={"run_id": "run-1"})
        if path == "/v1/runs/run-1":
            if self.run_status == "failed":
                return httpx.Response(
                    200,
                    json={"status": "failed", "bench_version": 8, "error": "boom"},
                )
            return httpx.Response(
                200,
                json={
                    "status": "done",
                    "bench_version": 8,
                    "seed": 12345,
                    "report": _report(),
                },
            )
        return httpx.Response(404)


async def _run(
    tmp_path: Path,
    raw: bytes,
    policy: RunnerPolicy,
    scorer: Scorer,
    runtime: FakeRuntime | None = None,
) -> FakeRuntime:
    lease_path = tmp_path / "lease.json"
    lease_path.write_bytes(raw)
    runtime = runtime or FakeRuntime()
    ticks = iter([1_000_000, 1_600_000])
    async with httpx.AsyncClient(transport=httpx.MockTransport(scorer)) as http:
        await run_room(
            lease_path,
            tmp_path / "out",
            scorer_image=policy.scorer_image,
            runner_image=policy.runner_image,
            runtime=runtime,
            http=http,
            clock_ms=lambda: next(ticks),
        )
    return runtime


@pytest.mark.asyncio
async def test_room_scores_through_validator_path_and_writes_statement(
    tmp_path: Path,
) -> None:
    raw, policy, lease = _room_json()
    scorer = Scorer()
    runtime = await _run(tmp_path, raw, policy, scorer)

    statement_raw = (tmp_path / "out" / "statement.json").read_bytes()
    per_case_raw = (tmp_path / "out" / "per_case.jsonl").read_bytes()
    statement = parse_statement(statement_raw)
    rows = per_case_lines(per_case_raw)

    # Lease bindings and the exact lease bytes.
    assert statement["lease_id"] == lease.lease_id
    assert statement["lease_nonce_hex"] == lease.nonce_hex
    assert statement["lease_bundle_sha256"] == sha256_hex(raw)
    assert statement["runner_policy_digest"] == policy.digest()
    assert statement["scorer_image"] == policy.scorer_image
    assert statement["scorer_revision"] == "ab" * 20
    assert statement["dataset_sha256"] == "cd" * 32
    # Integer micros with Go's half-away-from-zero rounding.
    assert statement["composite_micros"] == 455864
    assert statement["composite_stderr_micros"] == 12346
    assert statement["tool_mean_micros"] == 750000
    assert statement["memory_mean_micros"] == 161700
    assert statement["cost_nano_usd"] == 460_000_000
    assert (statement["prompt_tokens"], statement["completion_tokens"]) == (1000, 200)
    assert statement["requests"] == 12
    assert statement["wall_ms"] == 600_000
    assert (statement["p50_case_ms"], statement["p95_case_ms"]) == (200, 400)
    assert statement["n_cases"] == 4
    assert statement["per_case_sha256"] == sha256_hex(per_case_raw)
    assert statement["run_id"] == "run-1"
    assert statement["egress_policy_sha256"] == sha256_hex(ROOM_EGRESS_SCRIPT.encode())

    assert rows[0] == {
        "case_id": "case-0",
        "category": "web_search",
        "gate_factors_bps": {"inference_cost": 9000},
        "kind": "tool",
        "latency_ms": 100,
        "output_tokens": 50,
        "reasoning_tokens": 0,
        "score_micros": 500000,
        "tool_score_micros": 500000,
    }
    assert rows[3]["score_micros"] == 123457
    assert rows[3]["flags"] == ["budget_exhausted"]

    # The validator's /v2/score body, with the screened image and grant.
    assert scorer.score_body["screened_image_sha256"] == "34" * 32
    assert scorer.score_body["dataset_sha256"] == "cd" * 32
    assert scorer.score_body["seed"] == 12345
    assert scorer.score_body["inference_session_id"] == "sess-1"
    assert scorer.score_body["inference_grant_id"] == str(GRANT_ID)
    assert scorer.exchange_body["broker_public_key"] == "A" * 43
    assert scorer.exchange_body["lease_id"] == lease.lease_id
    assert ("DELETE", "/v1/inference/session/sess-1") in scorer.calls
    assert runtime.stopped
    assert runtime.env is not None
    assert runtime.env["DITTOBENCH_PLATFORM_INFERENCE_PROXY_URL"] == PROXY_URL
    assert runtime.env["DITTOBENCH_CONTROL_AUTH_MODE"] == "enforce"
    # No stray temporary files.
    assert sorted(p.name for p in (tmp_path / "out").iterdir()) == [
        "per_case.jsonl",
        "statement.json",
    ]


@pytest.mark.asyncio
async def test_failed_run_writes_no_statement(tmp_path: Path) -> None:
    raw, policy, _ = _room_json()
    runtime = FakeRuntime()
    with pytest.raises(cathedral_room.DittobenchError):
        await _run(tmp_path, raw, policy, Scorer(run_status="failed"), runtime)
    assert not (tmp_path / "out" / "statement.json").exists()
    assert runtime.stopped


@pytest.mark.asyncio
async def test_exchange_outside_ticket_bounds_is_refused(tmp_path: Path) -> None:
    raw, policy, _ = _room_json()
    scorer = Scorer()
    scorer.exchange_overrides = {"model": "other-model"}
    with pytest.raises(cathedral_room.ValidatorInfrastructureError):
        await _run(tmp_path, raw, policy, scorer)
    assert not any(path == "/v2/score" for _, path in scorer.calls)
    assert ("DELETE", "/v1/inference/session/sess-1") in scorer.calls


def _set(path: str, value: Any) -> Any:
    def edit(obj: dict[str, Any]) -> None:
        target = obj
        *parents, leaf = path.split(".")
        for key in parents:
            target = target[key]
        target[leaf] = value

    return edit


@pytest.mark.parametrize(
    ("edit", "message"),
    [
        (_set("job.seed", 7), "seed"),
        (_set("job.agent_id", "550e8400-e29b-41d4-a716-446655440001"), "agent_id"),
        (_set("artifact.screened_image_sha256", "35" * 32), "screened_image"),
        (_set("job.dataset_sha256", "ce" * 32), "dataset_sha256"),
        (_set("job.seed_scope", "validator"), "validator"),
        (_set("job.requires_screened_image", False), "policy-9"),
        (_set("inference_exchange.url", "https://platform.test/x"), "exchange"),
        (_set("artifact.screened_image_url", "http://storage.test/i"), "https"),
        (_set("runner_policy.template", "other"), "runner_policy"),
        (_set("room_input_schema", "v0"), "room_input_schema"),
    ],
)
def test_inconsistent_lease_input_is_rejected(edit: Any, message: str) -> None:
    raw, policy, _ = _room_json(edit=edit)
    with pytest.raises(RoomInputError, match=message):
        parse_room_input(
            raw, scorer_image=policy.scorer_image, runner_image=policy.runner_image
        )


def test_images_must_match_the_policy() -> None:
    raw, policy, _ = _room_json()
    other = policy.scorer_image.replace("22", "33")
    with pytest.raises(RoomInputError, match="images"):
        parse_room_input(raw, scorer_image=other, runner_image=policy.runner_image)


def test_go_rounding_matches_math_round() -> None:
    assert go_round(0.5) == 1
    assert go_round(-0.5) == -1
    assert go_round(2.5) == 3
    assert go_round(0.49999999999999994) == 0
    assert to_micros(0.1234565) == 123457
    assert to_micros(1.0) == 1_000_000
    assert nearest_rank([5, 1, 3], 50) == 3
    assert nearest_rank([], 95) == 0


def test_main_exit_codes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    out = tmp_path / "out"
    out.mkdir()
    (out / "statement.json").write_bytes(b"stale")

    async def boom(*_a: Any, **_k: Any) -> None:
        raise RoomInputError("bad")

    monkeypatch.setattr(cathedral_room, "run_room", boom)
    assert cathedral_room.main([str(tmp_path / "l.json"), str(out)]) == EXIT_INPUT
    assert not (out / "statement.json").exists()

    async def infra(*_a: Any, **_k: Any) -> None:
        raise cathedral_room.ValidatorInfrastructureError("x")

    monkeypatch.setattr(cathedral_room, "run_room", infra)
    assert cathedral_room.main(["a", str(out)]) == EXIT_INFRASTRUCTURE

    async def scoring(*_a: Any, **_k: Any) -> None:
        raise cathedral_room.DittobenchError("x")

    monkeypatch.setattr(cathedral_room, "run_room", scoring)
    assert cathedral_room.main(["a", str(out)]) == EXIT_SCORING

    async def ok(*_a: Any, **_k: Any) -> None:
        return None

    monkeypatch.setattr(cathedral_room, "run_room", ok)
    assert cathedral_room.main(["a", str(out)]) == EXIT_OK
    assert cathedral_room.main(["only-one"]) == EXIT_INPUT


# --------------------------------------------------------------------------- #
# Parity with the validator Compose stack
# --------------------------------------------------------------------------- #


def test_room_egress_rules_equal_the_compose_sandbox_rules() -> None:
    wrapper = (_REPO / "scripts/sandbox-dockerd-wrapper.sh").read_text()
    want: list[list[str]] = []
    for table, rules in re.findall(
        r"^\*(filter|nat)\n(.*?)^COMMIT$", wrapper, re.M | re.S
    ):
        prefix = ["iptables"] + (["-t", "nat"] if table == "nat" else [])
        want += [
            prefix + shlex.split(line.replace("$openrouter_shim_port", "11437"))
            for line in rules.splitlines()
            if line.startswith("-A ")
        ]
    assert len(want) == 7

    room = [
        shlex.split(line.replace(" 2>/dev/null || true", ""))
        for line in ROOM_EGRESS_SCRIPT.splitlines()
        if line.startswith("iptables ") and " -D " not in line
    ]
    # Order decides what a chain allows, so compare it too.
    assert [rule for rule in room if "-A" in rule] == want

    # Both send the same two interface names through the same three hooks.
    egress, shim = "DITTO-SANDBOX-EGRESS", "DITTO-OPENROUTER-SHIM"
    assert "for bridge in 'dtj+' ditto-sandbox0; do" in wrapper
    assert re.findall(r"^  ensure_hooks_first (.*) \|\|", wrapper, re.M) == [
        f"filter DOCKER-USER {egress}",
        f"filter INPUT {egress}",
        f"nat PREROUTING {shim}",
    ]
    hooks = [
        f"iptables {hook} 1 -i {bridge} -j {chain}".split()
        for bridge in ("ditto-sandbox0", "dtj+")
        for hook, chain in (
            ("-I DOCKER-USER", egress),
            ("-I INPUT", egress),
            ("-t nat -I PREROUTING", shim),
        )
    ]
    chains = [["iptables", "-N", egress], ["iptables", "-t", "nat", "-N", shim]]
    assert sorted(r for r in room if "-A" not in r) == sorted(hooks + chains)


def test_scorer_environment_matches_compose_for_sandbox_settings() -> None:
    compose = yaml.safe_load((_REPO / "docker-compose.yml").read_text())
    env = compose["services"]["dittobench-api"]["environment"]
    raw, policy, _ = _room_json()
    room = parse_room_input(
        raw, scorer_image=policy.scorer_image, runner_image=policy.runner_image
    )
    ours = cathedral_room.scorer_environment(room, "t" * 40)
    for key in (
        "DITTOBENCH_SANDBOX_HARDEN",
        "DITTOBENCH_SANDBOX_EGRESS_NETWORK",
        "DITTOBENCH_ALLOW_SCREENED_IMAGES",
        "DITTOBENCH_REQUIRE_TICKET_INFERENCE",
        "DITTOBENCH_OPENROUTER_SHIM_PORT",
        "DITTOBENCH_OPENROUTER_SHIM_CA_BUNDLE_PATH",
        "DITTOBENCH_PRIVATE_ARTIFACT_DIR",
    ):
        assert ours[key] == str(env[key]), key


def test_lease_bundle_hash_covers_private_fields() -> None:
    raw, _, _ = _room_json()
    other, _, _ = _room_json(edit=_set("inference_exchange.token", "y" * 40))
    assert sha256_hex(raw) != sha256_hex(other)


@pytest.mark.asyncio
async def test_failed_runtime_start_still_calls_stop(tmp_path: Path) -> None:
    class FailingStartRuntime(FakeRuntime):
        async def start(self, env: Mapping[str, str]) -> None:
            self.env = dict(env)
            raise cathedral_room.ValidatorInfrastructureError(
                "scorer container start answered HTTP 500"
            )

    raw, policy, _ = _room_json()
    runtime = FailingStartRuntime()
    with pytest.raises(cathedral_room.ValidatorInfrastructureError):
        await _run(tmp_path, raw, policy, Scorer(), runtime)
    assert runtime.stopped


@pytest.mark.asyncio
async def test_docker_runtime_stop_still_deletes_when_stop_request_fails() -> None:
    calls: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, request.url.path))
        if request.url.path.endswith("/stop"):
            raise httpx.ReadTimeout("stop timed out")
        return httpx.Response(204)

    rt = cathedral_room.DockerScorerRuntime("scorer@sha256:" + "11" * 32)
    await rt._client.aclose()
    rt._client = httpx.AsyncClient(
        transport=httpx.MockTransport(handler), base_url="http://docker"
    )
    rt._container_id = "cid-123"
    await rt.stop()
    assert ("POST", "/containers/cid-123/stop") in calls
    assert ("DELETE", "/containers/cid-123") in calls


@pytest.mark.asyncio
async def test_docker_runtime_create_timeout_cleans_up_by_name() -> None:
    calls: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, request.url.path))
        if request.url.path == "/containers/create":
            raise httpx.ReadTimeout("create response lost")
        return httpx.Response(204)

    rt = cathedral_room.DockerScorerRuntime(
        "scorer@sha256:" + "11" * 32, socket_path="/dev/null"
    )
    await rt._client.aclose()
    rt._client = httpx.AsyncClient(
        transport=httpx.MockTransport(handler), base_url="http://docker"
    )
    with pytest.raises(httpx.ReadTimeout):
        await rt.start({"A": "1"})
    await rt.stop()
    assert ("DELETE", f"/containers/{cathedral_room._SCORER_CONTAINER}") in calls
