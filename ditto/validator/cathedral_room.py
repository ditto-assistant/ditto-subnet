"""Score one Cathedral eval lease inside a sealed room.

``docs/design/cathedral-eval-offload.md``. The room runs exactly one command,
``RunnerPolicy.room_command()`` (``packages/ditto-cathedral-attestation``). It
sets the validator's sandbox egress policy, pulls the pinned runner (this
validator image) and scorer (``dittobench-api``) images, and runs::

    /app/.venv/bin/python -m ditto.validator.cathedral_room LEASE OUT_DIR

with ``LEASE = /work/in/lease.json`` and ``OUT_DIR = /work/out``.

This module then does what a validator does for a leased job, through the same
code: :class:`DittobenchClient` prepares the inference broker, activates it
with the lease's grant, and calls ``score_tarball`` with the screened image,
seed, dataset pin and dueling slice, exactly as ``ValidatorWorker._score_job``
and ``_evaluate_artifact`` do. The scorer downloads the screened image archive
and refuses it unless its bytes hash to ``screened_image_sha256`` (the same
check it applies on validators), then loads it into the room's Docker daemon.

Differences from a validator, all forced by the room:

* There is no validator hotkey, so the inference grant is exchanged with a
  lease-scoped bearer at Platform's Cathedral exchange endpoint instead of a
  hotkey-signed ``/inference/exchange``. The broker key is still minted inside
  the scorer, so the grant binds to this room's broker only.
* The scorer runs as a sibling container on the room's daemon, with the
  Compose stack's settings (``docker-compose.yml`` ``dittobench-api``). The
  room itself is the isolation boundary, so the scorer does not require the
  release-owned ``io.heyditto.dittobench.isolated`` daemon label.
* No heartbeat, no score signature, no submission: the output is
  ``statement.json`` and ``per_case.jsonl``, which the guest receipt chain
  binds. ``statement.json`` is written last, atomically, and only on success.

Exit codes: 0 scored; 2 the lease input is invalid; 3 the scorer refused or
failed the run; 4 infrastructure. No statement is written on any non-zero exit.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import math
import os
import secrets
import sys
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final, Protocol, cast
from urllib.parse import urlsplit
from uuid import uuid4

import httpx
from pydantic import ValidationError

from ditto.api_models.inference import InferenceExchangeResponse
from ditto.api_models.validator import CaseScore, JobResponse, ScoreReport
from ditto.validator.config import ValidatorConfig, lease_budget_seconds
from ditto.validator.dittobench import (
    DittobenchClient,
    DuelingSlice,
    DuelingSliceError,
    InferenceBrokerSession,
    dueling_slice_from_lease,
)
from ditto.validator.errors import DittobenchError, ValidatorInfrastructureError
from ditto.validator.onchain_seed import seed_matches
from ditto.validator.worker import _season_seed_matches
from ditto_cathedral_attestation import (
    LeasePublic,
    RunnerPolicy,
    VerificationError,
    egress_policy_sha256,
    encode_per_case,
    encode_statement,
    sha256_hex,
)
from ditto_cathedral_attestation.canonical import canonical_json, is_lower_hex

ROOM_INPUT_SCHEMA: Final = "ditto.sn118.cathedral_room_input.v1"

EXIT_OK: Final = 0
EXIT_INPUT: Final = 2
EXIT_SCORING: Final = 3
EXIT_INFRASTRUCTURE: Final = 4

SCORER_API_URL: Final = "http://127.0.0.1:8000"
SCORER_BROKER_HEALTH_URL: Final = "http://127.0.0.1:11436/health"
DOCKER_SOCKET: Final = "/var/run/docker.sock"
OPENROUTER_SHIM_CA_DIR: Final = "/var/lib/dittobench-openrouter-shim"
PRIVATE_ARTIFACT_DIR: Final = "/var/lib/dittobench-private-artifacts"
# Docker 27 serves 1.24..1.47; 1.41 covers every field used here.
_DOCKER_API: Final = "/v1.41"
_SCORER_CONTAINER: Final = "ditto-cathedral-scorer"
_SCORER_READY_SECONDS: Final = 300.0
_EXCHANGE_PATH_SUFFIX: Final = "/inference/exchange"
_DEFAULT_TRANSPORT_URL: Final = (
    "https://platform-api.heyditto.ai/api/v1/inference/chat/completions"
)
_DEFAULT_EMBEDDING_URL: Final = "https://dittobench.ai/api/v1/inference/embeddings"
_MICROS: Final = 1_000_000


class RoomInputError(ValueError):
    """The lease input cannot be scored as given (exit 2)."""


# --------------------------------------------------------------------------- #
# Lease input
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class RoomArtifact:
    """The verified screened image the scorer pulls, as validators receive it."""

    screened_image_url: str
    screened_image_sha256: str
    screened_image_size_bytes: int
    screened_image_id: str
    screened_image_ref: str
    tarball_sha256: str
    tarball_url: str | None = None


@dataclass(frozen=True)
class RoomInferenceExchange:
    """Lease-scoped grant exchange: the room has no validator hotkey."""

    url: str
    token: str = field(repr=False)


@dataclass(frozen=True)
class RoomInput:
    raw: bytes
    lease: LeasePublic
    policy: RunnerPolicy
    job: JobResponse
    artifact: RoomArtifact
    exchange: RoomInferenceExchange
    transport_url: str
    embedding_url: str


def _require_str(obj: Mapping[str, Any], key: str, what: str) -> str:
    value = obj.get(key)
    if not isinstance(value, str) or not value:
        raise RoomInputError(f"{what}.{key} must be a non-empty string")
    return value


def _https_url(value: str, what: str) -> str:
    parts = urlsplit(value)
    if parts.scheme != "https" or not parts.netloc or parts.username:
        raise RoomInputError(f"{what} must be an https URL")
    return value


def parse_room_input(raw: bytes, *, scorer_image: str, runner_image: str) -> RoomInput:
    """Parse ``lease.json`` and cross-check every copy of each binding.

    ``lease.json`` is the Platform lease record (:class:`LeasePublic` fields at
    the top level, which validators later read from Platform) plus private
    fields only the room sees: ``runner_policy``, ``job`` (the same
    ``JobResponse`` a validator leases), ``artifact``, ``inference_exchange``
    and optional ``scorer`` endpoint overrides.
    """
    try:
        obj = json.loads(raw)
    except (ValueError, UnicodeDecodeError) as exc:
        raise RoomInputError("lease.json is not JSON") from exc
    if not isinstance(obj, dict):
        raise RoomInputError("lease.json is not an object")
    if obj.get("room_input_schema") != ROOM_INPUT_SCHEMA:
        raise RoomInputError("lease.json has an unknown room_input_schema")
    try:
        lease = LeasePublic.from_json(obj)
        policy = RunnerPolicy.from_json(obj.get("runner_policy") or {})
    except VerificationError as exc:
        raise RoomInputError(f"{exc.code}: {exc}") from exc
    if policy.digest() != lease.runner_policy_digest:
        raise RoomInputError("runner_policy does not match runner_policy_digest")
    if policy.scorer_image != scorer_image or policy.runner_image != runner_image:
        raise RoomInputError("room images differ from the runner policy")
    try:
        job = JobResponse.model_validate(obj.get("job"))
    except ValidationError as exc:
        raise RoomInputError(f"job is not a JobResponse: {exc}") from exc

    art = obj.get("artifact")
    if not isinstance(art, dict):
        raise RoomInputError("artifact is missing")
    size = art.get("screened_image_size_bytes")
    if type(size) is not int or size <= 0:
        raise RoomInputError("artifact.screened_image_size_bytes must be positive")
    tarball_url = art.get("tarball_url")
    if tarball_url is not None and not isinstance(tarball_url, str):
        raise RoomInputError("artifact.tarball_url must be a string")
    artifact = RoomArtifact(
        screened_image_url=_https_url(
            _require_str(art, "screened_image_url", "artifact"),
            "artifact.screened_image_url",
        ),
        screened_image_sha256=_require_str(art, "screened_image_sha256", "artifact"),
        screened_image_size_bytes=size,
        screened_image_id=_require_str(art, "screened_image_id", "artifact"),
        screened_image_ref=_require_str(art, "screened_image_ref", "artifact"),
        tarball_sha256=_require_str(art, "tarball_sha256", "artifact"),
        tarball_url=tarball_url or None,
    )

    exch = obj.get("inference_exchange")
    if not isinstance(exch, dict):
        raise RoomInputError("inference_exchange is missing")
    exchange = RoomInferenceExchange(
        url=_https_url(
            _require_str(exch, "url", "inference_exchange"), "inference_exchange.url"
        ),
        token=_require_str(exch, "token", "inference_exchange"),
    )
    if not urlsplit(exchange.url).path.endswith(
        f"/cathedral-eval/leases/{lease.lease_id}{_EXCHANGE_PATH_SUFFIX}"
    ):
        raise RoomInputError("inference_exchange.url is not this lease's exchange")
    if len(exchange.token) < 32:
        raise RoomInputError("inference_exchange.token is too short")

    scorer = obj.get("scorer") or {}
    if not isinstance(scorer, dict):
        raise RoomInputError("scorer must be an object")
    transport_url = _https_url(
        str(scorer.get("inference_transport_url") or _DEFAULT_TRANSPORT_URL),
        "scorer.inference_transport_url",
    )
    embedding_url = _https_url(
        str(scorer.get("embedding_upstream_url") or _DEFAULT_EMBEDDING_URL),
        "scorer.embedding_upstream_url",
    )

    room = RoomInput(
        raw=raw,
        lease=lease,
        policy=policy,
        job=job,
        artifact=artifact,
        exchange=exchange,
        transport_url=transport_url,
        embedding_url=embedding_url,
    )
    _check_bindings(room)
    return room


def _check_bindings(room: RoomInput) -> None:
    """Every value the statement binds must agree between lease, job and image."""
    lease, job, art = room.lease, room.job, room.artifact
    pairs: Sequence[tuple[str, object, object]] = (
        ("agent_id", str(job.agent_id), lease.agent_id),
        ("miner_hotkey", job.miner_hotkey, lease.miner_hotkey),
        ("bench_version", job.bench_version, lease.bench_version),
        ("seed", job.seed, lease.seed),
        (
            "screened_image_sha256",
            art.screened_image_sha256,
            lease.screened_image_sha256,
        ),
        ("tarball_sha256", art.tarball_sha256.lower(), job.sha256.lower()),
        ("dueling_season_id", job.dueling_season_id, lease.dueling_season_id),
        ("dueling_slice_sha256", job.expected_slice_sha256, lease.dueling_slice_sha256),
    )
    for name, got, want in pairs:
        if got != want:
            raise RoomInputError(f"{name} differs between the job and the lease")
    if lease.dataset_sha256 is not None and job.dataset_sha256 != lease.dataset_sha256:
        raise RoomInputError("dataset_sha256 differs between the job and the lease")
    if int(job.deadline.timestamp()) > lease.deadline:
        raise RoomInputError("job deadline is past the lease deadline")
    # The same refusals ``ValidatorWorker._score_job`` makes before scoring.
    if (
        job.minimum_screening_policy_version != 9
        or job.requires_screened_image is not True
    ):
        raise RoomInputError("job did not declare its policy-9 screened-image contract")
    if job.private_dataset_mode is not None:
        raise RoomInputError("private datasets are not scored in Cathedral rooms")
    if job.inference is None:
        raise RoomInputError("job carries no inference capability")
    if job.seed_scope == "validator":
        raise RoomInputError("validator-scoped seeds need a validator hotkey")
    if job.seed_scope == "season" and not _season_seed_matches(job):
        raise RoomInputError("season seed does not re-derive from its anchor")
    if (
        job.seed_scope == "agent"
        and job.seed is not None
        and job.dataset_seed_block_hash
        and not seed_matches(job.dataset_seed_block_hash, job.agent_id, job.seed)
    ):
        raise RoomInputError("seed does not re-derive from the pinned block hash")


# --------------------------------------------------------------------------- #
# Integer encodings (must match the Go scorer)
# --------------------------------------------------------------------------- #


def go_round(value: float) -> int:
    """Go's ``math.Round``: half away from zero, exact on float64 inputs."""
    whole = math.trunc(value)
    if abs(value - whole) >= 0.5:
        whole += 1 if value > 0 else -1
    return int(whole)


def to_micros(value: float) -> int:
    """``v9base.scoreMicros``: ``int64(math.Round(value * 1e6))``."""
    return go_round(value * float(_MICROS))


def nearest_rank(values: Sequence[int], percentile: int) -> int:
    if not values:
        return 0
    ordered = sorted(values)
    rank = max(1, math.ceil(percentile * len(ordered) / 100))
    return ordered[rank - 1]


def _uint(obj: object, key: str) -> int:
    if not isinstance(obj, Mapping):
        return 0
    value = obj.get(key)
    return value if type(value) is int and value >= 0 else 0


def per_case_row(case: CaseScore) -> dict[str, Any]:
    row: dict[str, Any] = {
        "case_id": case.case_id,
        "kind": case.kind,
        "category": case.category,
        "score_micros": to_micros(case.score),
        "tool_score_micros": to_micros(case.tool_score),
        "latency_ms": int(case.latency_ms),
    }
    gates: dict[str, int] = {}
    cost = case.inference_cost
    if cost is not None:
        gates["inference_cost"] = int(cost.factor_bps)
        row["output_tokens"] = int(cost.output_tokens)
        row["reasoning_tokens"] = int(cost.reasoning_tokens)
    if gates:
        row["gate_factors_bps"] = gates
    flags = [
        name
        for name in ("budget_exhausted", "undelivered", "validator_fault")
        if getattr(case, name, None)
    ]
    if flags:
        row["flags"] = flags
    return row


def build_outputs(
    room: RoomInput,
    report: ScoreReport,
    *,
    scorer_revision: str,
    started_at_ms: int,
    finished_at_ms: int,
) -> tuple[bytes, bytes]:
    """Encode ``(statement.json, per_case.jsonl)`` for a finished report."""
    lease, policy = room.lease, room.policy
    details = report.details if isinstance(report.details, dict) else {}
    dataset_sha256 = details.get("dataset_sha256")
    if not is_lower_hex(dataset_sha256):
        raise DittobenchError("score report carries no dataset_sha256")
    if lease.dataset_sha256 is not None and dataset_sha256 != lease.dataset_sha256:
        raise DittobenchError("score report scored another dataset")
    if report.bench_version is not None and report.bench_version != lease.bench_version:
        raise DittobenchError("score report is for another bench version")
    rows = [per_case_row(case) for case in report.per_case]
    if not rows:
        raise DittobenchError("score report carries no per-case results")
    if len({row["case_id"] for row in rows}) != len(rows):
        raise DittobenchError("score report repeats a case id")
    per_case = encode_per_case(rows)
    usage = details.get("token_usage")
    priced = details.get("priced_cost")
    transcript = details.get("transcript_sha256")
    latencies = [row["latency_ms"] for row in rows]
    statement = {
        "lease_id": lease.lease_id,
        "lease_nonce_hex": lease.nonce_hex,
        "lease_bundle_sha256": sha256_hex(room.raw),
        "runner_policy_digest": lease.runner_policy_digest,
        "agent_id": lease.agent_id,
        "miner_hotkey": lease.miner_hotkey,
        "screened_image_sha256": lease.screened_image_sha256,
        "bench_version": lease.bench_version,
        "seed": lease.seed,
        "seed_scope": lease.seed_scope,
        "replicate": lease.replicate,
        "dataset_sha256": dataset_sha256,
        "dueling_season_id": lease.dueling_season_id,
        "dueling_slice_sha256": lease.dueling_slice_sha256,
        "generator_round_id": lease.generator_round_id,
        "scorer_image": policy.scorer_image,
        "scorer_revision": scorer_revision,
        "per_case_sha256": sha256_hex(per_case),
        "n_cases": len(rows),
        "composite_micros": to_micros(report.composite),
        "composite_stderr_micros": to_micros(report.composite_stderr or 0.0),
        "tool_mean_micros": to_micros(report.tool_mean),
        "memory_mean_micros": to_micros(report.memory_mean),
        "cost_nano_usd": _uint(priced, "cost_nano_usd"),
        "prompt_tokens": _uint(usage, "prompt_tokens"),
        "completion_tokens": _uint(usage, "completion_tokens"),
        "requests": _uint(usage, "requests"),
        "wall_ms": max(0, finished_at_ms - started_at_ms),
        "p50_case_ms": nearest_rank(latencies, 50),
        "p95_case_ms": nearest_rank(latencies, 95),
        # The relay does not yet return a receipt set to the scorer.
        "relay_receipt_set_sha256": None,
        "egress_policy_sha256": egress_policy_sha256(),
        "score_report_sha256": sha256_hex(
            canonical_json(report.model_dump(mode="json"))
        ),
        "transcript_sha256": transcript if is_lower_hex(transcript) else None,
        "base_evidence_sha256": report.base_evidence_sha256,
        "started_at_ms": started_at_ms,
        "finished_at_ms": finished_at_ms,
        "run_id": report.run_id,
    }
    return encode_statement(statement), per_case


def write_outputs(out_dir: Path, statement: bytes, per_case: bytes) -> None:
    """Write ``per_case.jsonl`` then ``statement.json``, each tmp + rename."""
    out_dir.mkdir(parents=True, exist_ok=True)
    for name, body in (("per_case.jsonl", per_case), ("statement.json", statement)):
        final = out_dir / name
        temp = out_dir / f".{name}.tmp"
        with open(temp, "wb") as handle:
            handle.write(body)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, final)


# --------------------------------------------------------------------------- #
# Scorer container
# --------------------------------------------------------------------------- #


class ScorerRuntime(Protocol):
    async def start(self, env: Mapping[str, str]) -> None: ...

    async def stop(self) -> None: ...


def scorer_environment(room: RoomInput, control_token: str) -> dict[str, str]:
    """The Compose ``dittobench-api`` settings, adapted to the room's daemon."""
    assert room.job.inference is not None
    return {
        "DOCKER_HOST": f"unix://{DOCKER_SOCKET}",
        "DITTOBENCH_SANDBOX_HARDEN": "1",
        "DITTOBENCH_SANDBOX_EGRESS_NETWORK": "ditto-sandbox",
        # The sealed room is the isolation boundary; its Cathedral-managed
        # daemon does not carry the Compose stack's release label.
        "DITTOBENCH_REQUIRE_ISOLATED_DOCKER_DAEMON": "false",
        "DITTOBENCH_ALLOW_SCREENED_IMAGES": "1",
        "DITTOBENCH_MAX_CONCURRENT_RUNS": "1",
        "DITTOBENCH_REQUIRE_TICKET_INFERENCE": "true",
        "DITTOBENCH_OPENROUTER_SHIM_PORT": "11437",
        "DITTOBENCH_OPENROUTER_SHIM_CA_BUNDLE_PATH": (
            f"{OPENROUTER_SHIM_CA_DIR}/ca-bundle.pem"
        ),
        "DITTOBENCH_PRIVATE_ARTIFACT_DIR": PRIVATE_ARTIFACT_DIR,
        "DITTOBENCH_CODING_SHADOW_ENABLED": "false",
        "DITTOBENCH_CODING_CANARY_ENABLED": "false",
        "DITTOBENCH_BROKER_CONTROL_TOKEN": control_token,
        "DITTOBENCH_CONTROL_AUTH_MODE": "enforce",
        "DITTOBENCH_PLATFORM_INFERENCE_PROXY_URL": room.job.inference.proxy_url,
        "DITTOBENCH_PLATFORM_INFERENCE_TRANSPORT_URL": room.transport_url,
        "DITTOBENCH_EMBEDDING_UPSTREAM_URL": room.embedding_url,
    }


class DockerScorerRuntime:
    """Start the pinned scorer on the room's daemon through its Engine API."""

    def __init__(self, image: str, *, socket_path: str = DOCKER_SOCKET) -> None:
        self._image = image
        self._socket = socket_path
        self._container_id: str | None = None
        self._client = httpx.AsyncClient(
            transport=httpx.AsyncHTTPTransport(uds=socket_path),
            base_url="http://docker" + _DOCKER_API,
            timeout=httpx.Timeout(120.0, connect=10.0),
        )

    async def start(self, env: Mapping[str, str]) -> None:
        socket_gid = os.stat(self._socket).st_gid
        body = {
            "Image": self._image,
            "Env": [f"{key}={value}" for key, value in sorted(env.items())],
            "HostConfig": {
                # Compose shares the daemon's network namespace
                # (network_mode: service:sandbox-docker); in the room that is
                # the host namespace.
                "NetworkMode": "host",
                "ReadonlyRootfs": True,
                "Tmpfs": {"/tmp": ""},
                "SecurityOpt": ["no-new-privileges:true"],
                "CapDrop": ["ALL"],
                "GroupAdd": [str(socket_gid)],
                "Binds": [
                    f"{self._socket}:{DOCKER_SOCKET}",
                    f"{OPENROUTER_SHIM_CA_DIR}:{OPENROUTER_SHIM_CA_DIR}",
                    f"{PRIVATE_ARTIFACT_DIR}:{PRIVATE_ARTIFACT_DIR}",
                ],
            },
        }
        try:
            response = await self._client.post(
                "/containers/create", params={"name": _SCORER_CONTAINER}, json=body
            )
        except httpx.HTTPError:
            # The daemon may have created the container before the response was lost.
            with contextlib.suppress(httpx.HTTPError):
                await self._client.delete(
                    f"/containers/{_SCORER_CONTAINER}",
                    params={"force": "true", "v": "true"},
                )
            raise
        if response.status_code != 201:
            raise ValidatorInfrastructureError(
                f"scorer container create answered HTTP {response.status_code}"
            )
        self._container_id = str(response.json()["Id"])
        response = await self._client.post(f"/containers/{self._container_id}/start")
        if response.status_code not in (204, 304):
            raise ValidatorInfrastructureError(
                f"scorer container start answered HTTP {response.status_code}"
            )

    async def stop(self) -> None:
        try:
            if self._container_id is not None:
                with contextlib.suppress(httpx.HTTPError):
                    await self._client.post(
                        f"/containers/{self._container_id}/stop", params={"t": "30"}
                    )
                with contextlib.suppress(httpx.HTTPError):
                    await self._client.delete(
                        f"/containers/{self._container_id}",
                        params={"force": "true", "v": "true"},
                    )
        finally:
            await self._client.aclose()


async def wait_scorer_ready(
    http: httpx.AsyncClient,
    *,
    timeout: float = _SCORER_READY_SECONDS,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> None:
    """The Compose healthcheck: control API and the broker listener both answer."""
    give_up = time.monotonic() + timeout
    while True:
        ready = True
        for url in (f"{SCORER_API_URL}/health", SCORER_BROKER_HEALTH_URL):
            try:
                response = await http.get(url, timeout=5.0)
                ready = ready and response.status_code == 200
            except httpx.HTTPError:
                ready = False
        if ready:
            return
        if time.monotonic() >= give_up:
            raise ValidatorInfrastructureError("scorer did not become healthy")
        await sleep(2.0)


# --------------------------------------------------------------------------- #
# Scoring (the validator's leased-job path)
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class _ScorerClientSettings:
    """The ``ValidatorConfig`` fields :class:`DittobenchClient` reads."""

    dittobench_api_url: str
    dittobench_control_token: str = field(repr=False)
    dittobench_timeout_seconds: float
    dittobench_poll_seconds: float = 10.0
    dittobench_capabilities_timeout_seconds: float = 5.0
    dittobench_mock: bool = False
    run_size: str = "full"
    benchmark_capacity: int = 1
    scorer_require_binary_provenance: bool = False


async def scorer_revision(http: httpx.AsyncClient, control_token: str) -> str:
    """The revision the running scorer binary reports (``/v1/capabilities``)."""
    try:
        response = await http.get(
            f"{SCORER_API_URL}/v1/capabilities",
            headers={"Authorization": f"Bearer {control_token}"},
            timeout=10.0,
        )
        payload = response.json() if response.status_code == 200 else None
    except (httpx.HTTPError, ValueError) as exc:
        raise ValidatorInfrastructureError("scorer capabilities unreadable") from exc
    if isinstance(payload, dict):
        for key in ("source_revision", "revision", "software_version"):
            value = payload.get(key)
            if isinstance(value, str) and value:
                return value
    raise ValidatorInfrastructureError("scorer reports no revision")


async def exchange_room_grant(
    http: httpx.AsyncClient, room: RoomInput, broker_public_key: str
) -> InferenceExchangeResponse:
    """Bind the lease's grant to this room's broker key at Platform."""
    job = room.job
    assert job.inference is not None
    try:
        response = await http.post(
            room.exchange.url,
            headers={"Authorization": f"Bearer {room.exchange.token}"},
            json={
                "lease_id": room.lease.lease_id,
                "grant_id": str(job.inference.grant_id),
                "broker_public_key": broker_public_key,
                "nonce": str(uuid4()),
                "requested_at": datetime.now(UTC).isoformat(),
            },
            timeout=30.0,
        )
    except httpx.HTTPError as exc:
        raise ValidatorInfrastructureError(
            f"inference exchange failed ({type(exc).__name__})"
        ) from exc
    if response.status_code != 200:
        raise ValidatorInfrastructureError(
            f"inference exchange answered HTTP {response.status_code}"
        )
    try:
        body = response.json()
        if isinstance(body, dict) and (
            (body.get("cost_ceiling_mode") is None)
            != (body.get("cost_ceiling_microusd") is None)
        ):
            # Half a ceiling can be neither armed nor checked; drop it whole,
            # as the validator's exchange does.
            body = {
                k: v
                for k, v in body.items()
                if k not in ("cost_ceiling_mode", "cost_ceiling_microusd")
            }
        return InferenceExchangeResponse.model_validate(body)
    except (ValueError, ValidationError) as exc:
        raise ValidatorInfrastructureError("inference exchange answer invalid") from exc


def check_exchange_bounds(
    job: JobResponse, exchange: InferenceExchangeResponse
) -> None:
    """``ValidatorWorker._activate_ticket_inference``'s ticket-bound checks."""
    offer = job.inference
    assert offer is not None
    route_invalid = (
        exchange.provider is None
        or exchange.profile_revision is None
        or exchange.model is None
        or offer.provider is None
        or offer.profile_revision is None
        or exchange.provider != offer.provider
        or exchange.profile_revision != offer.profile_revision
        or exchange.model not in offer.allowed_models
        or (
            exchange.request_budget is not None
            and exchange.request_budget != offer.request_budget
        )
        or (
            exchange.token_budget is not None
            and exchange.token_budget != offer.token_budget
        )
    )
    if (
        exchange.grant_id != offer.grant_id
        or exchange.proxy_url != offer.proxy_url
        or exchange.expires_at > offer.expires_at
        or exchange.expires_at > job.deadline
        or route_invalid
    ):
        raise ValidatorInfrastructureError("inference exchange escaped ticket bounds")


async def score_room(
    room: RoomInput, dittobench: DittobenchClient, http: httpx.AsyncClient
) -> ScoreReport:
    """Activate the lease's inference and score, as a validator scores a job."""
    job = room.job
    assert job.inference is not None
    try:
        dueling_slice: DuelingSlice | None = dueling_slice_from_lease(job)
    except DuelingSliceError as exc:
        raise RoomInputError(f"{exc.code}: {exc}") from exc
    broker: InferenceBrokerSession = await dittobench.prepare_inference_session()
    try:
        exchange = await exchange_room_grant(http, room, broker.broker_public_key)
        check_exchange_bounds(job, exchange)
        await dittobench.activate_inference_session(
            broker,
            grant_id=exchange.grant_id,
            agent_id=job.agent_id,
            slot_id=job.slot_id,
            ticket_deadline=job.deadline,
            bearer=exchange.bearer,
            proxy_url=exchange.proxy_url,
            generation=exchange.generation,
            expires_at=exchange.expires_at,
            provider=exchange.provider,
            profile_revision=exchange.profile_revision,
            model=exchange.model,
            request_budget=exchange.request_budget,
            token_budget=exchange.token_budget,
            embedding_request_budget=exchange.embedding_request_budget,
            embedding_token_budget=exchange.embedding_token_budget,
            max_output_tokens=exchange.max_output_tokens,
            cost_ceiling_microusd=exchange.cost_ceiling_microusd,
            cost_ceiling_mode=exchange.cost_ceiling_mode,
            seed_model=exchange.seed_model,
            seed_cost_ceiling_microusd=exchange.seed_cost_ceiling_microusd,
            seed_request_budget=exchange.seed_request_budget,
            seed_token_budget=exchange.seed_token_budget,
        )
        art = room.artifact
        return await dittobench.score_tarball(
            tarball_url=art.tarball_url,
            tarball_sha256=art.tarball_sha256,
            seed=job.seed,
            dataset_sha256=job.dataset_sha256,
            run_size=job.run_size,
            bench_version=job.bench_version,
            screened_image_url=art.screened_image_url,
            screened_image_sha256=art.screened_image_sha256,
            screened_image_size_bytes=art.screened_image_size_bytes,
            screened_image_id=art.screened_image_id,
            screened_image_ref=art.screened_image_ref,
            inference_session_id=broker.session_id,
            inference_grant_id=job.inference.grant_id,
            inference_agent_id=job.agent_id,
            inference_slot_id=job.slot_id,
            inference_ticket_deadline=job.deadline,
            ticket_deadline=job.deadline,
            benchmark_runtime=job.benchmark_runtime,
            dueling_slice=dueling_slice,
        )
    finally:
        await dittobench.cancel_inference_session(broker.session_id)


def _now_ms() -> int:
    return int(time.time() * 1000)


async def run_room(
    lease_path: Path,
    out_dir: Path,
    *,
    scorer_image: str,
    runner_image: str,
    runtime: ScorerRuntime | None = None,
    http: httpx.AsyncClient | None = None,
    clock_ms: Callable[[], int] = _now_ms,
    ready_sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> None:
    """Score the lease at ``lease_path`` and write the outputs to ``out_dir``."""
    started_at_ms = clock_ms()
    raw = lease_path.read_bytes()
    room = parse_room_input(raw, scorer_image=scorer_image, runner_image=runner_image)
    budget = lease_budget_seconds(room.job.deadline)
    if budget <= 0:
        raise RoomInputError("the lease cannot fund a run any more")
    control_token = secrets.token_urlsafe(32)
    runtime = runtime or DockerScorerRuntime(scorer_image)
    owns_http = http is None
    http = http or httpx.AsyncClient(timeout=httpx.Timeout(60.0, connect=10.0))
    try:
        async with asyncio.timeout(budget):
            try:
                await runtime.start(scorer_environment(room, control_token))
                await wait_scorer_ready(http, sleep=ready_sleep)
                revision = await scorer_revision(http, control_token)
                settings = _ScorerClientSettings(
                    dittobench_api_url=SCORER_API_URL,
                    dittobench_control_token=control_token,
                    dittobench_timeout_seconds=budget,
                    run_size=room.job.run_size or "full",
                )
                dittobench = DittobenchClient(cast(ValidatorConfig, settings), http)
                report = await score_room(room, dittobench, http)
            finally:
                await runtime.stop()
        statement, per_case = build_outputs(
            room,
            report,
            scorer_revision=revision,
            started_at_ms=started_at_ms,
            finished_at_ms=clock_ms(),
        )
        write_outputs(out_dir, statement, per_case)
    finally:
        if owns_http:
            await http.aclose()


def _discard_outputs(out_dir: Path) -> None:
    for name in ("statement.json", "per_case.jsonl"):
        for path in (out_dir / name, out_dir / f".{name}.tmp"):
            with contextlib.suppress(OSError):
                path.unlink()


def main(argv: Sequence[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) != 2:
        print("usage: cathedral_room <lease.json> <out-dir>", file=sys.stderr)
        return EXIT_INPUT
    lease_path, out_dir = Path(args[0]), Path(args[1])
    scorer_image = os.environ.get("DITTO_CATHEDRAL_SCORER_IMAGE", "")
    runner_image = os.environ.get("DITTO_CATHEDRAL_RUNNER_IMAGE", "")
    try:
        asyncio.run(
            run_room(
                lease_path,
                out_dir,
                scorer_image=scorer_image,
                runner_image=runner_image,
            )
        )
    except RoomInputError as exc:
        _discard_outputs(out_dir)
        print(f"cathedral_room: invalid lease input: {exc}", file=sys.stderr)
        return EXIT_INPUT
    except ValidatorInfrastructureError as exc:
        _discard_outputs(out_dir)
        print(f"cathedral_room: infrastructure: {exc}", file=sys.stderr)
        return EXIT_INFRASTRUCTURE
    except DittobenchError as exc:
        _discard_outputs(out_dir)
        code = getattr(exc, "code", None)
        print(f"cathedral_room: scoring failed ({code}): {exc}", file=sys.stderr)
        return EXIT_SCORING
    except BaseException as exc:  # noqa: BLE001 - never leave a statement behind
        _discard_outputs(out_dir)
        print(f"cathedral_room: infrastructure: {type(exc).__name__}", file=sys.stderr)
        return EXIT_INFRASTRUCTURE
    print("cathedral_room: statement written")
    return EXIT_OK


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
