"""End-to-end lease runs against a mock Cathedral and Platform.

The fake hotel signs real receipts (``ditto_cathedral_attestation.testing``),
so the happy-path bundle verifies with the production verifier.
"""

from __future__ import annotations

import asyncio
import base64
import datetime as dt
import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs

import httpx
import pytest

from ditto_cathedral_attestation import (
    LEASE_PATH,
    PER_CASE_PATH,
    STATEMENT_PATH,
    LeasePublic,
    RunnerPolicy,
    encode_per_case,
    encode_statement,
    verify_bundle,
)
from ditto_cathedral_attestation.canonical import canonical_json
from ditto_cathedral_attestation.testing import (
    T0,
    FakeCathedral,
    per_case_rows,
    receipt_statements,
    statement_for,
)
from ditto_cathedral_attestation.testing import test_lease as make_lease
from ditto_cathedral_attestation.testing import test_policy as make_policy
from ditto_cathedral_eval.cathedral import EVIDENCE_SCHEMA, CathedralClient
from ditto_cathedral_eval.config import ConfigError, WorkerConfig, load_config
from ditto_cathedral_eval.platform import (
    LeaseInvalid,
    PlatformClient,
    parse_lease,
)
from ditto_cathedral_eval.runner import LeaseRunner, lease_loop

CATHEDRAL = "https://cathedral.test"
PLATFORM = "https://platform.test"
API_KEY = "cathedral-secret-key-value-0123456789"
SBX = "sbx_test"


@dataclass
class World:
    """One fake hotel, its room, and Platform."""

    hotel: FakeCathedral = field(default_factory=FakeCathedral)
    create_status: int = 200
    exec_exit: int = 0
    deletes_confirm: bool = True
    terminal_delete: bool = True
    deleted: bool = False
    requests: list[tuple[str, str]] = field(default_factory=list)
    create_body: dict[str, Any] = field(default_factory=dict)
    put: tuple[str, bytes] | None = None
    exec_command: list[str] | None = None
    evidence_fetches: int = 0
    results: list[dict[str, Any]] = field(default_factory=list)
    failures: list[dict[str, Any]] = field(default_factory=list)
    leases_left: int = 1

    def __post_init__(self) -> None:
        self.policy: RunnerPolicy = make_policy(self.hotel)
        self.lease: LeasePublic = make_lease(self.policy)
        self.room_input = canonical_json(
            {
                **self.lease.to_json(),
                "room_input_schema": "ditto.sn118.cathedral_room_input.v1",
                "inference_exchange": {"token": "private"},
            }
        )
        self.per_case = encode_per_case(per_case_rows())
        self.statement = encode_statement(
            statement_for(self.lease, self.policy, self.per_case, self.room_input)
        )

    def lease_body(self) -> dict[str, Any]:
        return {
            "lease": self.lease.to_json(),
            "runner_policy": self.policy.to_json(),
            "room_input_b64": base64.b64encode(self.room_input).decode(),
        }

    def evidence(self) -> dict[str, Any]:
        receipts = receipt_statements(
            self.policy, self.room_input, self.statement, self.per_case
        )
        if not self.terminal_delete:
            receipts = receipts[:-1]
        evidence = self.hotel.evidence(receipts)
        evidence.update(
            {
                "schema": EVIDENCE_SCHEMA,
                "sandbox_id": SBX,
                "cathedral_receipts": {
                    "receipts": [
                        {"n": 1, "action": "sandbox.create"},
                        {"n": 2, "action": "sandbox.delete"},
                    ],
                    "next_after": None,
                },
            }
        )
        return evidence

    def handler(self, request: httpx.Request) -> httpx.Response:
        url = request.url
        self.requests.append((request.method, url.path))
        if url.host == "platform.test":
            return self._platform(request)
        assert request.headers["Authorization"] == f"Bearer {API_KEY}"
        if request.method in {"POST", "PUT", "DELETE"}:
            assert request.headers.get("Idempotency-Key")
        query = parse_qs(url.query.decode())
        path = url.path
        if path == "/v1/sandboxes" and request.method == "POST":
            if self.create_status != 200:
                return httpx.Response(self.create_status)
            self.create_body = json.loads(request.content)
            return httpx.Response(200, json={"id": SBX})
        if path == f"/v1/sandboxes/{SBX}" and request.method == "GET":
            state = "deleted" if self.deleted else "running"
            return httpx.Response(
                200,
                json={"state": state, "image_digest": self.policy.room_image_digest},
            )
        if path == f"/v1/sandboxes/{SBX}" and request.method == "DELETE":
            self.deleted = self.deletes_confirm
            return httpx.Response(202, json={})
        if path == f"/v1/sandboxes/{SBX}/files" and request.method == "PUT":
            assert query["mode"] == ["384"]
            assert int(query["mode"][0]) == 0o600 <= 0o777
            self.put = (query["path"][0], request.content)
            return httpx.Response(200, json={})
        if path == f"/v1/sandboxes/{SBX}/files" and request.method == "GET":
            body = {
                STATEMENT_PATH: self.statement,
                PER_CASE_PATH: self.per_case,
            }[query["path"][0]]
            return httpx.Response(200, content=body)
        if path == f"/v1/sandboxes/{SBX}/execs":
            self.exec_command = json.loads(request.content)["command"]
            return httpx.Response(200, json={"exec_id": "ex1"})
        if path == f"/v1/sandboxes/{SBX}/execs/ex1":
            payload: dict[str, Any] = {"state": "exited", "stdout": "log"}
            if self.exec_exit is not None:
                payload["exit_code"] = self.exec_exit
            return httpx.Response(200, json=payload)
        if path == f"/v1/sandboxes/{SBX}/evidence":
            self.evidence_fetches += 1
            return httpx.Response(200, json=self.evidence())
        return httpx.Response(404)

    def _platform(self, request: httpx.Request) -> httpx.Response:
        assert request.headers["Authorization"] == "Bearer platform-token-0123456789"
        path = request.url.path
        if path == "/api/v1/cathedral-eval/lease":
            if self.leases_left <= 0:
                return httpx.Response(204)
            self.leases_left -= 1
            return httpx.Response(200, json=self.lease_body())
        body = json.loads(request.content)
        if path.endswith("/result"):
            self.results.append(body)
        elif path.endswith("/failure"):
            self.failures.append(body)
        else:
            return httpx.Response(404)
        return httpx.Response(200, json={"ok": True})


def _config(hotel: str | None = "dedicated-1") -> WorkerConfig:
    return WorkerConfig(
        platform_url=PLATFORM,
        platform_token_file="/unused",
        cathedral_api_url=CATHEDRAL,
        cathedral_api_key_file="/unused",
        hotel_id=hotel,
    )


async def _noop_sleep(_seconds: float) -> None:
    return None


def _clients(http: httpx.AsyncClient) -> tuple[CathedralClient, PlatformClient]:
    cathedral = CathedralClient(
        CATHEDRAL,
        lambda: API_KEY,
        http,
        retry_delay=0.0,
        poll_interval=0.0,
        delete_timeout=0.0,
        sleep=_noop_sleep,
    )
    platform = PlatformClient(
        PLATFORM, lambda: "platform-token-0123456789", http, worker_id="w1"
    )
    return cathedral, platform


async def _run(world: World, *, hotel: str | None = "dedicated-1") -> None:
    async with httpx.AsyncClient(transport=httpx.MockTransport(world.handler)) as http:
        cathedral, platform = _clients(http)
        runner = LeaseRunner(
            _config(hotel), cathedral, platform, clock=lambda: T0 + 1000
        )
        await runner.run(parse_lease(world.lease_body()))


async def test_happy_path_submits_a_bundle_that_verifies() -> None:
    world = World()
    await _run(world)

    assert world.failures == []
    assert len(world.results) == 1
    bundle = world.results[0]["bundle"]
    verdict = verify_bundle(
        bundle,
        world.lease,
        world.policy,
        now=dt.datetime.fromtimestamp(T0 + 3600, dt.UTC),
    )
    assert verdict.statement["lease_id"] == world.lease.lease_id
    assert base64.b64decode(bundle["per_case_b64"]) == world.per_case

    # Exactly the receipt shape the verifier accepts, in order.
    room_calls = [
        (m, p)
        for m, p in world.requests
        if p.startswith("/v1/sandboxes")
        and not (m == "GET" and p == f"/v1/sandboxes/{SBX}")
    ]
    assert room_calls == [
        ("POST", "/v1/sandboxes"),
        ("PUT", f"/v1/sandboxes/{SBX}/files"),
        ("POST", f"/v1/sandboxes/{SBX}/execs"),
        ("GET", f"/v1/sandboxes/{SBX}/execs/ex1"),
        ("GET", f"/v1/sandboxes/{SBX}/files"),
        ("GET", f"/v1/sandboxes/{SBX}/files"),
        ("DELETE", f"/v1/sandboxes/{SBX}"),
        ("GET", f"/v1/sandboxes/{SBX}/evidence"),
    ]
    assert world.put == (LEASE_PATH, world.room_input)
    assert world.exec_command == world.policy.room_command()
    assert world.create_body["tenancy"] == "dedicated"
    assert world.create_body["dedicated_hotel"] == "dedicated-1"
    assert world.create_body["template"] == world.policy.template
    assert world.create_body["image"] == "docker:27-dind"
    assert world.create_body["network"] == "internet"
    assert world.create_body["lifetime_seconds"] >= world.lease.deadline - (T0 + 1000)


async def test_shared_tenancy_when_no_hotel_is_configured() -> None:
    world = World(hotel=FakeCathedral(tenancy="shared"))
    await _run(world, hotel=None)
    assert "tenancy" not in world.create_body
    # The policy requires dedicated tenancy, so the self-check rejects it, but
    # the bundle still goes to Platform, which records the code.
    assert len(world.results) == 1


async def test_cathedral_5xx_reports_unavailable() -> None:
    world = World(create_status=503)
    await _run(world)
    assert world.results == []
    assert [f["code"] for f in world.failures] == ["cathedral_unavailable"]
    assert API_KEY not in world.failures[0]["detail"]
    # Create is idempotent and retried before giving up.
    assert world.requests.count(("POST", "/v1/sandboxes")) == 4


async def test_evidence_without_terminal_delete_retries_then_fails() -> None:
    world = World(terminal_delete=False)
    await _run(world)
    assert world.results == []
    assert [f["code"] for f in world.failures] == ["cathedral_evidence_incomplete"]
    assert world.evidence_fetches == 5


async def test_unconfirmed_delete_never_submits_a_bundle() -> None:
    world = World(deletes_confirm=False)
    await _run(world)
    assert world.results == []
    assert [f["code"] for f in world.failures] == ["cathedral_room_not_deleted"]
    assert world.evidence_fetches == 0


async def test_failed_exec_reports_and_still_deletes_the_room() -> None:
    world = World(exec_exit=3)
    await _run(world)
    assert world.results == []
    assert [f["code"] for f in world.failures] == ["room_exec_failed"]
    assert "exit 3" in world.failures[0]["detail"]
    assert ("DELETE", f"/v1/sandboxes/{SBX}") in world.requests
    # No output was read from a failed room.
    assert ("GET", f"/v1/sandboxes/{SBX}/files") not in world.requests


async def test_expired_lease_is_not_started() -> None:
    world = World()
    async with httpx.AsyncClient(transport=httpx.MockTransport(world.handler)) as http:
        cathedral, platform = _clients(http)
        runner = LeaseRunner(
            _config(),
            cathedral,
            platform,
            clock=lambda: world.lease.deadline - 60,
        )
        await runner.run(parse_lease(world.lease_body()))
    assert [f["code"] for f in world.failures] == ["lease_expired"]
    assert ("POST", "/v1/sandboxes") not in world.requests


async def test_lease_loop_runs_one_lease_then_idles_until_stopped() -> None:
    world = World()
    stop = asyncio.Event()
    async with httpx.AsyncClient(transport=httpx.MockTransport(world.handler)) as http:
        cathedral, platform = _clients(http)
        runner = LeaseRunner(_config(), cathedral, platform, clock=lambda: T0 + 1000)

        async def stopper() -> None:
            while not world.results:
                await asyncio.sleep(0.01)
            stop.set()

        await asyncio.wait_for(
            asyncio.gather(
                lease_loop(platform, runner, max_rooms=1, poll_seconds=0.01, stop=stop),
                stopper(),
            ),
            timeout=10,
        )
    assert len(world.results) == 1
    assert world.requests.count(("POST", "/api/v1/cathedral-eval/lease")) >= 1


def test_lease_with_mismatched_room_input_is_invalid() -> None:
    world = World()
    body = world.lease_body()
    other = json.loads(world.room_input)
    other["seed"] = 7
    body["room_input_b64"] = base64.b64encode(canonical_json(other)).decode()
    with pytest.raises(LeaseInvalid, match="another lease"):
        parse_lease(body)


def test_lease_under_another_policy_is_invalid() -> None:
    world = World()
    body = world.lease_body()
    body["runner_policy"] = {**body["runner_policy"], "template": "sealed-2x4"}
    with pytest.raises(LeaseInvalid, match="digest"):
        parse_lease(body)


def _env(tmp_path: Path, mode: int = 0o600) -> dict[str, str]:
    key = tmp_path / "cathedral-api-key"
    token = tmp_path / "platform-token"
    for path in (key, token):
        path.write_text("value\n")
        os.chmod(path, mode)
    return {
        "CATHEDRAL_EVAL_PLATFORM_URL": PLATFORM,
        "CATHEDRAL_EVAL_PLATFORM_TOKEN_FILE": str(token),
        "CATHEDRAL_API_KEY_FILE": str(key),
        "CATHEDRAL_EVAL_HOTEL_ID": "dedicated-1",
    }


def test_config_defaults_and_private_key_file(tmp_path: Path) -> None:
    config = load_config(_env(tmp_path))
    assert config.max_rooms == 1
    assert config.tenancy == "dedicated"
    assert config.cathedral_api_url == "https://api.polaris.computer"
    assert "value" not in repr(config)


def test_config_rejects_an_open_key_file(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="600"):
        load_config(_env(tmp_path, mode=0o644))


def test_config_rejects_a_plain_http_platform(tmp_path: Path) -> None:
    env = _env(tmp_path)
    env["CATHEDRAL_EVAL_PLATFORM_URL"] = "http://platform.test"
    with pytest.raises(ConfigError, match="https"):
        load_config(env)


async def test_exec_status_without_exit_code_is_cathedral_unavailable() -> None:
    world = World(exec_exit=None)  # type: ignore[arg-type]
    await _run(world)
    assert world.results == []
    assert [f["code"] for f in world.failures] == ["cathedral_unavailable"]
    assert "usable exit code" in world.failures[0]["detail"]
    assert ("DELETE", f"/v1/sandboxes/{SBX}") in world.requests


async def test_cancel_during_exec_deletes_room_and_resolves_lease() -> None:
    world = World()
    exec_started = asyncio.Event()
    async with httpx.AsyncClient(transport=httpx.MockTransport(world.handler)) as http:
        cathedral, platform = _clients(http)
        orig_exec = cathedral.run_exec

        async def slow_exec(*args: Any, **kwargs: Any) -> Any:
            exec_started.set()
            await asyncio.sleep(60)
            return await orig_exec(*args, **kwargs)

        cathedral.run_exec = slow_exec  # type: ignore[method-assign]
        runner = LeaseRunner(_config(), cathedral, platform, clock=lambda: T0 + 1000)
        task = asyncio.create_task(runner.run(parse_lease(world.lease_body())))
        await exec_started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert world.results == []
    assert [f["code"] for f in world.failures] == ["cathedral_unavailable"]
    assert world.requests.count(("DELETE", f"/v1/sandboxes/{SBX}")) == 1


@pytest.mark.parametrize(
    ("deletes_confirm", "expected_code"),
    [
        (True, "cathedral_unavailable"),
        (False, "cathedral_room_not_deleted"),
    ],
)
async def test_cancel_during_delete_waits_once_and_resolves_lease(
    deletes_confirm: bool, expected_code: str
) -> None:
    world = World(deletes_confirm=deletes_confirm)
    delete_started = asyncio.Event()
    allow_delete_finish = asyncio.Event()
    delete_calls = 0

    async with httpx.AsyncClient(transport=httpx.MockTransport(world.handler)) as http:
        cathedral, platform = _clients(http)
        orig_delete = cathedral.delete_room

        async def slow_delete(sandbox_id: str, *, key: str) -> bool:
            nonlocal delete_calls
            delete_calls += 1
            delete_started.set()
            await allow_delete_finish.wait()
            return await orig_delete(sandbox_id, key=key)

        cathedral.delete_room = slow_delete  # type: ignore[method-assign]
        runner = LeaseRunner(_config(), cathedral, platform, clock=lambda: T0 + 1000)
        task = asyncio.create_task(runner.run(parse_lease(world.lease_body())))
        await delete_started.wait()
        task.cancel()
        # Give the cancellation a tick to hit the shielded await, then let delete finish.
        await asyncio.sleep(0)
        allow_delete_finish.set()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert delete_calls == 1
    assert world.results == []
    assert [f["code"] for f in world.failures] == [expected_code]


async def test_cathedral_team_header_sent_when_configured_and_validated(
    tmp_path: Path,
) -> None:
    team_id = "23e1cf5e-63c6-4963-9dda-c28c00c61fe6"
    seen_headers: list[str | None] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_headers.append(request.headers.get("X-Cathedral-Team"))
        return httpx.Response(200, json={"id": "sbx-1", "state": "running"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        client_with_team = CathedralClient(
            "https://cathedral.test",
            lambda: "secret",
            http,
            team_id=team_id,
            retry_delay=0.0,
            poll_interval=0.0,
        )
        await client_with_team._call("GET", "/v1/sandboxes/sbx-1")

        client_without_team = CathedralClient(
            "https://cathedral.test",
            lambda: "secret",
            http,
            retry_delay=0.0,
            poll_interval=0.0,
        )
        await client_without_team._call("GET", "/v1/sandboxes/sbx-1")

    assert seen_headers == [team_id, None]

    # Config accepts valid UUID and rejects slugs.
    token = tmp_path / "token"
    token.write_text("tok")
    token.chmod(0o600)
    key = tmp_path / "key"
    key.write_text("key")
    key.chmod(0o600)
    base_env = {
        "CATHEDRAL_EVAL_PLATFORM_URL": "https://platform.test",
        "CATHEDRAL_EVAL_PLATFORM_TOKEN_FILE": str(token),
        "CATHEDRAL_API_KEY_FILE": str(key),
    }
    assert load_config(base_env).cathedral_team_id is None
    assert (
        load_config({**base_env, "CATHEDRAL_TEAM_ID": team_id}).cathedral_team_id
        == team_id
    )
    with pytest.raises(ConfigError, match="CATHEDRAL_TEAM_ID"):
        load_config({**base_env, "CATHEDRAL_TEAM_ID": "omni-aura"})

    # CATHEDRAL_EVAL_MAX_ROOMS accepts up to 32 concurrent rooms and rejects 33.
    assert load_config({**base_env, "CATHEDRAL_EVAL_MAX_ROOMS": "32"}).max_rooms == 32
    with pytest.raises(ConfigError, match="CATHEDRAL_EVAL_MAX_ROOMS"):
        load_config({**base_env, "CATHEDRAL_EVAL_MAX_ROOMS": "33"})


async def test_put_file_sends_decimal_384_for_octal_0600() -> None:
    seen_modes: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        query = parse_qs(request.url.query.decode())
        mode = query["mode"][0]
        seen_modes.append(mode)
        if int(mode) > 0o777:
            return httpx.Response(422, json={"detail": "mode must be <= 511"})
        return httpx.Response(200, json={})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        client = CathedralClient(
            CATHEDRAL, lambda: API_KEY, http, retry_delay=0.0, sleep=_noop_sleep
        )
        await client.put_file(SBX, LEASE_PATH, b"{}", key="put-key")

    assert seen_modes == [str(0o600)]
    assert seen_modes == ["384"]


async def test_post_execs_retries_on_502_503_504_with_same_idempotency_key() -> None:
    world = World()
    exec_statuses = [502, 503, 504, 200]
    exec_keys: list[str | None] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if (
            request.method == "POST"
            and request.url.path == f"/v1/sandboxes/{SBX}/execs"
        ):
            exec_keys.append(request.headers.get("Idempotency-Key"))
            status = exec_statuses.pop(0)
            if status != 200:
                return httpx.Response(status)
        return world.handler(request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        cathedral, platform = _clients(http)
        runner = LeaseRunner(_config(), cathedral, platform, clock=lambda: T0 + 1000)
        await runner.run(parse_lease(world.lease_body()))

    assert world.failures == []
    assert len(world.results) == 1
    assert len(exec_keys) == 4
    assert exec_keys[0] is not None and len(set(exec_keys)) == 1


async def test_post_execs_does_not_retry_non_retryable_422() -> None:
    world = World()
    exec_attempts = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal exec_attempts
        if (
            request.method == "POST"
            and request.url.path == f"/v1/sandboxes/{SBX}/execs"
        ):
            exec_attempts += 1
            return httpx.Response(422)
        return world.handler(request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        cathedral, platform = _clients(http)
        runner = LeaseRunner(_config(), cathedral, platform, clock=lambda: T0 + 1000)
        await runner.run(parse_lease(world.lease_body()))

    assert exec_attempts == 1
    assert [f["code"] for f in world.failures] == ["cathedral_unavailable"]
    assert ("DELETE", f"/v1/sandboxes/{SBX}") in world.requests


@pytest.mark.parametrize(
    ("delete_status", "get_status"),
    [(404, 404), (202, 404), (404, 200)],
)
async def test_delete_room_treats_404_as_deleted_without_waiting(
    delete_status: int, get_status: int
) -> None:
    sleeps: list[float] = []

    async def record_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "DELETE":
            return httpx.Response(delete_status)
        if request.method == "GET":
            if get_status == 200:
                return httpx.Response(200, json={"state": "deleted"})
            return httpx.Response(get_status)
        return httpx.Response(500)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        client = CathedralClient(
            CATHEDRAL,
            lambda: API_KEY,
            http,
            retry_delay=0.0,
            poll_interval=3.0,
            delete_timeout=180.0,
            sleep=record_sleep,
        )
        assert await client.delete_room(SBX, key="del-key") is True

    assert sleeps == []


async def test_resolve_does_not_sleep_after_final_failed_attempt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from ditto_cathedral_eval import runner as runner_mod
    from ditto_cathedral_eval.platform import PlatformError

    sleeps: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)

    attempts = 0

    async def always_fail() -> None:
        nonlocal attempts
        attempts += 1
        raise PlatformError("boom")

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _req: httpx.Response(200))
    ) as http:
        cathedral, platform = _clients(http)
        runner = LeaseRunner(_config(), cathedral, platform, clock=lambda: T0 + 1000)
        await runner._resolve(always_fail, "lease-1")

    assert attempts == runner_mod._SUBMIT_ATTEMPTS
    assert len(sleeps) == runner_mod._SUBMIT_ATTEMPTS - 1


def test_config_lifetime_slack_seconds_env(tmp_path: Path) -> None:
    env = _env(tmp_path)
    assert load_config(env).lifetime_slack_seconds == 900
    assert (
        load_config(
            {**env, "CATHEDRAL_EVAL_LIFETIME_SLACK_SECONDS": "1200"}
        ).lifetime_slack_seconds
        == 1200
    )
    assert (
        load_config(
            {**env, "CATHEDRAL_EVAL_LIFETIME_SLACK_SECONDS": "0"}
        ).lifetime_slack_seconds
        == 0
    )
    with pytest.raises(ConfigError, match="CATHEDRAL_EVAL_LIFETIME_SLACK_SECONDS"):
        load_config({**env, "CATHEDRAL_EVAL_LIFETIME_SLACK_SECONDS": "-1"})
    with pytest.raises(ConfigError, match="CATHEDRAL_EVAL_LIFETIME_SLACK_SECONDS"):
        load_config({**env, "CATHEDRAL_EVAL_LIFETIME_SLACK_SECONDS": "86401"})


@pytest.mark.parametrize("bad_room_input", [None, "", 123, ["not-a-str"]])
def test_parse_lease_rejects_missing_or_non_string_room_input_b64(
    bad_room_input: Any,
) -> None:
    world = World()
    body = world.lease_body()
    body["room_input_b64"] = bad_room_input
    with pytest.raises(LeaseInvalid, match="room_input_b64"):
        parse_lease(body)


def test_per_case_max_bytes_fits_under_result_max_bytes_after_base64() -> None:
    from ditto_cathedral_eval.runner import (
        PER_CASE_MAX_BYTES,
        RESULT_MAX_BYTES,
        STATEMENT_MAX_BYTES,
    )

    per_case_b64 = ((PER_CASE_MAX_BYTES + 2) // 3) * 4
    statement_b64 = ((STATEMENT_MAX_BYTES + 2) // 3) * 4
    # Leave >= 1 MiB for evidence JSON + wrapper fields under Platform's 8 MiB cap.
    assert per_case_b64 + statement_b64 + (1 << 20) <= RESULT_MAX_BYTES


async def test_oversized_result_bundle_fails_as_room_output_invalid(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from ditto_cathedral_eval import runner as runner_mod

    monkeypatch.setattr(runner_mod, "RESULT_MAX_BYTES", 1024)
    world = World()
    await _run(world)
    assert world.results == []
    assert [f["code"] for f in world.failures] == ["room_output_invalid"]
    assert "cap 1024" in world.failures[0]["detail"]
