"""Stable v6 screening core plus an optional private policy boundary.

The gate is deliberately cheaper than a full DittoBench run. It verifies the
image and service contract before a submission can consume a scoring run.

Flow for one agent:

1. **Download + verify.** Stream the presigned tarball to a temp file, bounded by
   ``max_tarball_bytes``, and re-check its SHA-256 against the queue value (the
   URL is presigned but the bytes are still attacker-controlled).
2. **Contract check.** Reject unsafe archive entries and require a root
   ``Dockerfile`` before any build is attempted. The implementation language is
   deliberately unconstrained; the image must satisfy the HTTP harness contract.
3. **Build.** Load an exact preverified image for a guarded replay, or build the
   submitted Dockerfile in the worker's isolated Docker executor.
4. **Serve smoke.** Run the image detached with a memory + pids cap and poll
   ``GET /health`` until it returns 2xx, then prove the harness can ingest
   with one bounded ``POST /seed`` wave (``SCREENER_SEED_PROBE_MODE``:
   ``shadow`` records the signal, ``enforce`` makes it a contract failure,
   ``off`` skips it). The probe is served by the same isolated fake gateway, so
   it costs no provider call. From bench v18 one ``POST /run`` then offers a
   full-size tool catalog and the gateway measures what the harness forwards
   (``SCREENER_TOOL_CATALOG_PROBE_MODE``, same three modes): a model request
   that cannot fit the scoring model's context window fails in ``enforce``.
5. **Private policy.** The default v8 manifest performs bounded Luna source
   review after health. A rotating
   private manifest may use timing, random-control, fingerprint, and behavioral
   audit modules. Those signals can only pass or route to review; they cannot
   produce a deterministic rejection.
6. **Teardown.** The container + image are always removed.

A pass is "built, served, and cleared by bounded source review" under the
default production-v8 manifest.
Deterministic contract violations fail; infrastructure failures are reported
separately so Platform can park them for an operator-issued retry.
Failures include a short ``detail``
(response body, container-log tail, or failing stage) for the miner and operator.
Every stage is best-effort and never raises into the worker loop: an
infrastructure error (Docker down) is reported as a non-pass with detail, so a
flaky host does not silently promote or wrongly reject.

Trust posture: the Docker endpoint is operator-owned and may be required to be
rootless by deployment policy. Build and runtime wall-time and resources are
bounded; no submission-controlled credential is mounted into either boundary.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import contextvars
import gzip
import hashlib
import io
import json
import logging
import math
import os
import random
import re
import secrets
import shutil
import signal
import subprocess
import sys
import tarfile
import tempfile
import time
import zlib
from collections.abc import Awaitable, Callable, Coroutine, Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any, BinaryIO, Literal, cast
from urllib.parse import urlencode
from uuid import UUID

import httpx

from ditto_screener import tool_catalog_probe
from ditto_screener.adjudicator import build_adjudicator
from ditto_screener.cathedral_build import (
    INFRASTRUCTURE_DETAIL_PREFIX as CATHEDRAL_INFRA_PREFIX,
)
from ditto_screener.cathedral_build import (
    CathedralBuilder,
    CathedralBuildRejected,
    CathedralBuildSettings,
    CathedralBuildTimedOut,
    CathedralImageTooLarge,
    CathedralInfrastructureError,
    CathedralLeaseExpired,
)
from ditto_screener.errors import ScreenedImageUploadUnavailable
from ditto_screener.fake_gateway import LOCKED_HARNESS_MODEL, tool_capability
from ditto_screener.heartbeat import (
    ScreenerProgressStage,
    source_review_progress_stage,
)
from ditto_screener.l2_review import (
    IsolatedCodingHarness,
    L2AuditJournal,
    L2RunResult,
    LayeredSourceReviewAgent,
    TerraSolSourceReviewAgent,
)
from ditto_screener.policy import (
    _MAX_EVIDENCE,
    ChallengeObservation,
    PolicyContext,
    PolicyEngine,
    PolicyEvidence,
    ReviewJournal,
    ScreeningDecision,
    ScreeningOutcome,
    _bounded_reason_evidence,
    is_held_source_review,
    load_policy_engine,
    source_review_low_clearance_allowed,
)
from ditto_screener.policy import (
    core_decision as make_core_decision,
)
from ditto_screener.preflight_audit import (
    StaticPreflightAuditError,
    StaticPreflightAuditJournal,
)
from ditto_screener.runtime_semantics import (
    SemanticOutcome,
    judge_isolation,
    judge_memory_run,
    judge_ordinary_run,
    judge_tool_run,
)
from ditto_screener.runtime_verification import runtime_evidence_sha256
from ditto_screener.source_review import (
    OpenRouterSourceReviewAgent,
    SourceReviewObservation,
    TarSourceRepository,
)
from ditto_screening_protocol import (
    SCREENING_POLICY_VERSION,
    STRICT_TWO_OUTCOME_POLICY_VERSION,
    ReviewLineagePacket,
    ScoredRuntimeEvidenceLease,
)
from ditto_screening_protocol.reason_codes import (
    CATHEDRAL_BUILD_INFRASTRUCTURE,
    DOCKER_BUILD_INFRASTRUCTURE,
    EXECUTOR_ISOLATION_UNAVAILABLE,
    IMAGE_UPLOAD_PLATFORM_UNAVAILABLE,
)
from ditto_screening_protocol.reason_codes import (
    STATIC_MALICIOUS_SOURCE as STATIC_MALICIOUS_SOURCE_REASON_CODE,
)
from ditto_screening_protocol.runtime_envelope import runtime_envelope

if TYPE_CHECKING:
    from ditto_screener.config import ScreenerConfig
    from ditto_screener.review_settings import EffectiveReviewSettings

logger = logging.getLogger(__name__)


_STATIC_REJECT_MAX_LOCATIONS = 8


def static_malicious_source_detail(observation: SourceReviewObservation) -> str:
    """Location-only miner-facing detail for a static safety reject.

    Names the matched categories and up to eight ``path:line`` locations. It
    never quotes source, so the public reason cannot leak the matched text.
    """
    finding = observation.finding or {}
    raw_evidence = finding.get("evidence") if isinstance(finding, Mapping) else None
    locations: list[str] = []
    if isinstance(raw_evidence, Sequence):
        for item in raw_evidence:
            if not isinstance(item, Mapping):
                continue
            path = str(item.get("path", ""))[:160]
            line = item.get("line")
            # The list is comma-separated inside brackets; a path carrying
            # either delimiter cannot be rendered unambiguously, so omit it.
            if path and not any(mark in path for mark in ",[]"):
                locations.append(f"{path}:{line}" if line is not None else path)
            if len(locations) >= _STATIC_REJECT_MAX_LOCATIONS:
                break
    categories = ", ".join(observation.categories[:8])[:400]

    # Platform parses this bracketed shape into the public reason
    # (``_static_malicious_source_public_reason``); keep the two in step.
    # Whole trailing locations are dropped to stay within the bound, so the
    # closing brackets always survive.
    def render(kept: list[str]) -> str:
        return (
            f"static safety check matched categories=[{categories}] "
            f"locations=[{', '.join(kept)}]; remove or make the flagged code "
            "unreachable and resubmit"
        )

    while locations and len(render(locations)) > 1000:
        locations.pop()
    return render(locations)


# Bytes of a failing build log to attach to the verdict detail.
_LOG_TAIL_BYTES = 2000
_MAX_GATE_DETAIL_CHARS = 3900
# How long to wait between /health probes while the container boots.
_PROBE_INTERVAL_SECONDS = 1.0
# Refuse to begin a screening stage that cannot plausibly finish and still leave
# the worker time to sign and post a verdict before the lease deadline. A stage
# entered with less than this many seconds of lease budget is abandoned as an
# infrastructure failure so Platform can park it with exact evidence.
_LEASE_MIN_STAGE_SECONDS = 5.0
_MAX_UNPACKED_BYTES = 64 * 1024 * 1024
_MAX_ARCHIVE_MEMBERS = 20_000
_MAX_SCREENED_IMAGE_BYTES = runtime_envelope().screened_image_bytes
_IMAGE_EXPORT_DISK_RESERVE_BYTES = 256 * 1024**2
_IMAGE_HASH_CHUNK_BYTES = 8 * 1024**2
# Hard cap on one ``docker image save``; the renewable lease bounds it too.
_IMAGE_EXPORT_TIMEOUT_SECONDS = 600.0
_MAX_CANARY_RESPONSE_BYTES = 64 * 1024
# Sidecar exit codes. The probe script maps each failure shape to its own code
# so a caller can tell a harness HTTP status from a transport failure without
# parsing free text.
_SIDECAR_HTTP_STATUS_EXIT = 22
_SIDECAR_OVERSIZED_EXIT = 23
_SIDECAR_TRANSPORT_EXIT = 24
_CANARY_IMAGE = (
    "python:3.12-alpine@sha256:"
    "b658b05ce9c4eb97ec6fc19424818a1f31993659c2b505a532f470e83807815d"
)
_GATEWAY_ALIAS = "host.docker.internal"
_CHAT_GATEWAY_PORT = 11435
_EMBED_GATEWAY_PORT = 11434
_TOOL_GATEWAY_PORT = 11436
_OPENROUTER_SHIM_HOST = "openrouter.ai"
_OPENROUTER_SHIM_CA_BUNDLE_PATH = "/run/dittobench/openrouter-shim-ca.pem"
_HARNESS_ALIAS = "harness"
_SYSTEM_CA_BUNDLE_CANDIDATES = (
    "/etc/ssl/certs/ca-certificates.crt",
    "/etc/pki/tls/certs/ca-bundle.crt",
    "/etc/ssl/cert.pem",
)
_VALIDATOR_SANDBOX_USER = "65532:65532"
_VALIDATOR_SANDBOX_TMPFS_SIZE = "512m"
_VALIDATOR_SANDBOX_TMPFS = (
    f"/tmp:rw,noexec,nosuid,nodev,size={_VALIDATOR_SANDBOX_TMPFS_SIZE}"
)
# The runtime probe runs at the harness memory cap validators apply to scored
# leases. Platform stamps the live cap on each claim; the published runtime
# envelope (docs/RUNTIME-ENVELOPE.md) is the fallback for an older Platform.
# Per-screen, so concurrent screens on one gate never see each other's cap.
_SANDBOX_MEMORY_MIB: contextvars.ContextVar[int] = contextvars.ContextVar(
    "sandbox_memory_mib", default=runtime_envelope().memory_limit_mib
)
_VALIDATOR_SANDBOX_CPUS = str(runtime_envelope().cpus)
_VALIDATOR_SANDBOX_PIDS = str(runtime_envelope().pids_limit)


def _validator_sandbox_memory() -> str:
    """The docker ``--memory`` value for this screen."""
    return f"{_SANDBOX_MEMORY_MIB.get()}m"


def _validator_sandbox_memory_label() -> str:
    return f"{_SANDBOX_MEMORY_MIB.get()} MiB"


_VALIDATOR_SANDBOX_DB = "/tmp/dittobench.db"
# Known harness persistence variables, locked to the one writable filesystem the
# runtime contract offers. A harness that honours either variable then persists
# inside the tmpfs in screening and in scoring alike; an image that writes
# somewhere else still fails the seeding probe, which is the general case this
# shim does not try to cover.
_VALIDATOR_SANDBOX_MEMORY_PATH = "/tmp/dittobench-memory.json"
_PRIMARY_HARNESS_PROVIDER: Literal["platform"] = "platform"
_COMPAT_HARNESS_PROVIDER: Literal["chutes"] = "chutes"
_BROKER_PLACEHOLDER_KEY = "ticket"
_DOCKER_INFRASTRUCTURE_MARKERS = (
    "cannot connect to the docker daemon",
    "error during connect",
    "docker daemon is not running",
    "docker image inspect failed",
    "connection refused",
    "no space left on device",
    "out of memory",
    "cannot allocate memory",
    "killed",
    "docker command exited with signal",
    "docker command exited after signal",
    "signal sigterm",
    "signal sigkill",
    # Common cgroup / compiler spellings do not include the whitespace-only
    # form above (for example rustc reports ``signal: 9, SIGKILL: kill``).
    "sigkill",
    "oomkilled",
    "memory cgroup out of memory",
    "exit code: 137",
    # A build the daemon or worker was restarted out from under (deploy /
    # `systemctl restart docker`) aborts with BuildKit's cancellation marker.
    # That is our own interruption, never the miner's crate failing to compile,
    # so it is reported as infrastructure rather than rejecting the artifact.
    "context canceled",
    "context cancelled",
    # The build client's session to BuildKit (which streams the stdin context)
    # was lost, or the daemon's gRPC stream dropped mid-solve. BuildKit reports
    # these without its own name, and the same archive builds on a retry.
    "no http response from session",
    "no active session for",
    "failed to receive status",
    "error reading from server",
    "rpc error: code = unavailable",
    "buildkit",
    "snapshotter",
    "failed to mount",
    "failed to lchown",
    "lchownat",
    "secret gh_token",
    "secret id=gh_token",
    "temporary failure in name resolution",
    "could not resolve host",
    "tls handshake timeout",
    "i/o timeout",
    "connection reset by peer",
    "unexpected eof",
    "too many requests",
    "service unavailable",
    "bad gateway",
    "gateway timeout",
)
# An optional BuildKit step prefix (``#12 43.02``) or quoted-log timestamp
# (``43.02``), then a gutter (``88  |``, ``   |``) or Dockerfile excerpt
# (``  14 | >>> RUN``).
_QUOTED_SOURCE_LINE = re.compile(r"^(?:#\d+\s+)?(?:\d+\.\d+\s+)?\s*\d*\s*\|")


@dataclass(frozen=True)
class _SandboxUsage:
    """What one smoke container actually consumed of the sandbox envelope."""

    memory_peak_bytes: int | None = None
    tmpfs_used_bytes: int | None = None
    tmpfs_capacity_bytes: int | None = None

    @property
    def known(self) -> bool:
        return self.memory_peak_bytes is not None or self.tmpfs_used_bytes is not None

    def summary(self, memory_limit: str, tmpfs_limit: str) -> str:
        parts = []
        if self.memory_peak_bytes is not None:
            parts.append(
                f"memory peak {_mib(self.memory_peak_bytes)} of the {memory_limit} cap"
            )
        if self.tmpfs_used_bytes is not None:
            parts.append(f"/tmp {_mib(self.tmpfs_used_bytes)} of {tmpfs_limit}")
        return "; ".join(parts)


@dataclass(frozen=True)
class _SeedProbe:
    """Outcome of the bounded post-health ``POST /seed`` contract probe."""

    passed: bool
    code: str
    detail: str
    usage: _SandboxUsage = _SandboxUsage()
    """What the container consumed of the envelope while it served the probe."""


@dataclass(frozen=True)
class _StageResult:
    """Internal stable-core stage result."""

    passed: bool
    detail: str
    retryable: bool = False
    code: str | None = None
    """Stable evidence code when the stage owns one (else the caller's default)."""

    def __post_init__(self) -> None:
        if self.passed and self.retryable:
            raise ValueError("a passing stage result cannot be retryable")


class LeaseDeadline(float):
    """Mutable monotonic deadline shared with the heartbeat renewal task.

    Arithmetic and ordering read the current expiry, never the ``float``
    payload captured at construction. ``offset`` and ``cap`` derive views that
    keep following this lease, so a budget carved from it (the exploration
    window before the court reserve, a layer's own timeout, the held-image
    margin) still moves when Platform renews the lease.
    """

    _expires_at: float
    _parent: LeaseDeadline | None = None
    _offset = 0.0
    _not_after = math.inf

    def __new__(cls, expires_at: float) -> LeaseDeadline:
        instance = super().__new__(cls, expires_at)
        instance._expires_at = expires_at
        return instance

    @property
    def expires_at(self) -> float:
        if self._parent is None:
            return self._expires_at
        return min(self._parent.expires_at - self._offset, self._not_after)

    @expires_at.setter
    def expires_at(self, expires_at: float) -> None:
        if self._parent is not None:
            raise AttributeError("a derived lease deadline follows its parent")
        self._expires_at = expires_at

    def renew(self, expires_at: float) -> None:
        if self._parent is not None:
            self._parent.renew(min(expires_at, self._not_after) + self._offset)
        else:
            self._expires_at = max(self._expires_at, expires_at)

    def offset(self, seconds: float) -> LeaseDeadline:
        """A deadline ``seconds`` before this one that follows its renewals."""
        return self._view(offset=seconds)

    def cap(self, not_after: float) -> LeaseDeadline:
        """This deadline, following renewals but never past ``not_after``."""
        return self._view(not_after=not_after)

    def _view(
        self, *, offset: float = 0.0, not_after: float = math.inf
    ) -> LeaseDeadline:
        view = LeaseDeadline(min(self.expires_at - offset, not_after))
        view._parent = self
        view._offset = offset
        view._not_after = not_after
        return view

    def __float__(self) -> float:
        return float(self.expires_at)

    def __repr__(self) -> str:
        return f"LeaseDeadline({self.expires_at!r})"

    def __add__(self, other: object) -> float:
        if not isinstance(other, int | float):
            return NotImplemented
        return self.expires_at + float(other)

    __radd__ = __add__

    def __sub__(self, other: object) -> float:
        if not isinstance(other, int | float):
            return NotImplemented
        return self.expires_at - float(other)

    def __rsub__(self, other: object) -> float:
        if not isinstance(other, int | float):
            return NotImplemented
        return float(other) - self.expires_at

    def __lt__(self, other: object) -> bool:
        if not isinstance(other, int | float):
            return NotImplemented
        return self.expires_at < float(other)

    def __le__(self, other: object) -> bool:
        if not isinstance(other, int | float):
            return NotImplemented
        return self.expires_at <= float(other)

    def __gt__(self, other: object) -> bool:
        if not isinstance(other, int | float):
            return NotImplemented
        return self.expires_at > float(other)

    def __ge__(self, other: object) -> bool:
        if not isinstance(other, int | float):
            return NotImplemented
        return self.expires_at >= float(other)


Deadline = float | None


@dataclass(frozen=True)
class BuiltImageArtifact:
    """A locally exported, content-addressed Docker image archive.

    ``path`` is a gzipped docker-save tar, and ``sha256`` and ``size_bytes`` pin
    those stored bytes. The image itself is identified by ``image_id``.
    """

    path: str
    sha256: str
    size_bytes: int
    image_id: str
    image_ref: str


@dataclass(frozen=True)
class _PortableImageArchive:
    """Classic single-image transport plus its config-digest identity."""

    path: str
    image_id: str


class _ScreenedImageTooLargeError(ValueError):
    """The miner-controlled image deterministically exceeds the archive cap."""


class _ScreenedImageExportError(RuntimeError):
    """The host could not export an otherwise passing screened image."""


_VOLUMES_DETAIL_PREFIX = "image declares writable volumes"
_NONROOT_USER_DETAIL_PREFIX = "image does not declare a non-root USER"
_IMAGE_TOO_LARGE_PREFIX = "[image too large] "


def _is_zero_id(part: str) -> bool:
    """Return True when ``part`` is an integer representation of UID/GID 0."""
    try:
        return int(part, 10) == 0
    except ValueError:
        return False


def _validate_image_user_config(raw_user: str) -> str | None:
    """Validate Docker image ``Config.User`` is an explicit non-root user.

    Accepts non-zero numeric IDs (``65532:65532``, ``10001``) and named
    non-root users (``dittobench:dittobench``, ``nonroot``) so existing starter-kit
    forks remain compatible, while rejecting empty, root, or zero UID/GID configs.
    Returns ``None`` when valid, or an actionable rejection detail otherwise.
    """
    spec = raw_user.strip()
    if not spec or any(ch.isspace() for ch in spec):
        return (
            f"{_NONROOT_USER_DETAIL_PREFIX} (found {raw_user.strip()!r}); "
            "add a non-root USER (for example 'USER 65532:65532') to the "
            "runtime stage of your Dockerfile"
        )
    parts = spec.split(":")
    if len(parts) > 2 or any(not part for part in parts):
        return (
            f"{_NONROOT_USER_DETAIL_PREFIX} (invalid USER {spec!r}); "
            "add a non-root USER (for example 'USER 65532:65532') to the "
            "runtime stage of your Dockerfile"
        )
    user_part = parts[0]
    group_part = parts[1] if len(parts) == 2 else None
    if user_part.lower() == "root" or _is_zero_id(user_part):
        return (
            f"{_NONROOT_USER_DETAIL_PREFIX} (found {spec!r}); "
            "add a non-root USER (for example 'USER 65532:65532') to the "
            "runtime stage of your Dockerfile"
        )
    if group_part is not None and (
        group_part.lower() == "root" or _is_zero_id(group_part)
    ):
        return (
            f"{_NONROOT_USER_DETAIL_PREFIX} (found {spec!r}); "
            "add a non-root USER (for example 'USER 65532:65532') to the "
            "runtime stage of your Dockerfile"
        )
    return None


class _LeaseDeadlineError(TimeoutError):
    """An image export/publication operation exhausted the screening lease."""


async def _await_within_lease[T](
    start: Callable[[], Awaitable[T]], deadline: Deadline, stage: str
) -> T:
    """Await ``start()`` until it finishes or the lease expires.

    The expiry is re-read while waiting, so heartbeat renewals of a
    :class:`LeaseDeadline` extend the stage instead of a budget snapshot taken
    when it began. Expiry cancels the operation and raises
    :class:`_LeaseDeadlineError`; an already expired lease never starts it.
    """
    if deadline is None:
        return await start()
    loop = asyncio.get_running_loop()

    def lease_remaining() -> float:
        expires_at = (
            deadline.expires_at if isinstance(deadline, LeaseDeadline) else deadline
        )
        return expires_at - loop.time()

    if lease_remaining() <= 0:
        raise _LeaseDeadlineError(f"lease expired before {stage}")
    operation = asyncio.ensure_future(start())
    try:
        while True:
            remaining = lease_remaining()
            if remaining <= 0:
                raise _LeaseDeadlineError(f"lease expired during {stage}")
            done, _ = await asyncio.wait({operation}, timeout=min(15.0, remaining))
            if done:
                return operation.result()
    finally:
        if not operation.done():
            operation.cancel()
        await asyncio.gather(operation, return_exceptions=True)


@dataclass(frozen=True)
class _AuditRuntime:
    """Ephemeral values used only while a selected private audit runs."""

    harness_base: str
    gateway_response_token: str
    oracle_answer: str
    gateway_state_file: str
    provider: Literal["platform", "chutes"] = _PRIMARY_HARNESS_PROVIDER
    seed_probe: _SeedProbe | None = None
    """Shadow-mode ``/seed`` observation; ``None`` when the probe is off."""
    tool_catalog_probe: tool_catalog_probe.ProbeVerdict | None = None
    """Shadow-mode tool-catalog observation; ``None`` when it did not run."""
    tool_route: str = ""
    tool_key: bytes = b""


# The isolated fake gateway serves a case-bound capability on the scorer's
# tool host and port. The harness sees the same endpoint shape as a scored run.
def _with_tool_endpoint(
    request: Mapping[str, object], *, tool_route: str, tool_key: bytes
) -> dict[str, object]:
    """Fill the scorer-shaped tool capability for a tool-declaring request.

    Returns a copy so the caller's mapping is not mutated. A request that
    already carries a ``tool_endpoint``, or declares no ``tools``, is returned
    unchanged (aside from the copy).

    This applies to any tool-declaring private challenge, not only the oracle.
    An explicit ``tool_endpoint`` is always preserved, so a challenge pack that
    deliberately wants a different endpoint — including an unreachable one, to
    observe whether the harness fabricates tool results with no live endpoint —
    sets its own and is never overridden by the gateway sink.
    """
    payload = dict(request)
    if payload.get("tools") and not payload.get("tool_endpoint"):
        case_id = payload.get("case_id")
        if not isinstance(case_id, str) or not case_id:
            raise ValueError("tool challenge requires a case_id")
        user_id = payload.get("user_id")
        if not isinstance(user_id, str) or not user_id:
            # The scorer binds V13 tool calls to a projected wire user. A
            # randomly coined user keeps the private challenge on that wire.
            user_id = secrets.token_hex(16)
            payload["user_id"] = user_id
        query = urlencode(
            {
                "cap": tool_capability(tool_key, case_id, user_id),
                "case_id": case_id,
                "user_id": user_id,
            }
        )
        payload["tool_endpoint"] = (
            f"http://{_GATEWAY_ALIAS}:{_TOOL_GATEWAY_PORT}"
            f"/v1/tools/{tool_route}/tool?{query}"
        )
    return payload


def _gateway_runtime_env(
    *,
    provider: Literal["platform", "chutes"],
    chat_gateway: str,
    embed_gateway: str,
) -> dict[str, str]:
    """Build the scorer-equivalent locked inference environment.

    ``chutes`` is only the scorer's bounded compatibility selector. Every URL
    and placeholder key still targets the same isolated, ticket-shaped broker;
    it never authorizes or selects the public Chutes service.
    """
    gateway = f"{chat_gateway.rstrip('/')}/v1"
    return {
        "DITTOBENCH_PROVIDER": provider,
        "DITTOBENCH_MODEL": LOCKED_HARNESS_MODEL,
        "DITTOBENCH_INFERENCE_BASE_URL": gateway,
        "CHUTES_BASE_URL": gateway,
        "CHUTES_API_KEY": _BROKER_PLACEHOLDER_KEY,
        "OPENAI_BASE_URL": gateway,
        "OPENAI_API_BASE": gateway,
        "OPENROUTER_BASE_URL": gateway,
        "OPENAI_API_KEY": _BROKER_PLACEHOLDER_KEY,
        "OPENROUTER_API_KEY": _BROKER_PLACEHOLDER_KEY,
        "OLLAMA_BASE_URL": embed_gateway,
        "SSL_CERT_FILE": _OPENROUTER_SHIM_CA_BUNDLE_PATH,
        "REQUESTS_CA_BUNDLE": _OPENROUTER_SHIM_CA_BUNDLE_PATH,
        "CURL_CA_BUNDLE": _OPENROUTER_SHIM_CA_BUNDLE_PATH,
        "NODE_EXTRA_CA_CERTS": _OPENROUTER_SHIM_CA_BUNDLE_PATH,
        "DITTOBENCH_DB": _VALIDATOR_SANDBOX_DB,
        "DITTOBENCH_MEMORY_PATH": _VALIDATOR_SANDBOX_MEMORY_PATH,
    }


def dockerfile_at_root(member_names: list[str]) -> bool:
    """Whether the tar has a ``Dockerfile`` at its root.

    Accepts the bare ``Dockerfile`` and a leading ``./`` (tar writers differ).
    The submission contract fixes the Dockerfile at the tarball root, so a
    Dockerfile only in a subdirectory does not satisfy the gate.
    """
    return any(name in ("Dockerfile", "./Dockerfile") for name in member_names)


def _contract_diagnostic(code: str, message: str, help_text: str) -> str:
    """Return a stable contract diagnostic without source excerpts."""
    return f"error[{code}]: {message}\n\nhelp: {help_text}"


def _dockerfile_instructions(text: str) -> list[tuple[str, str]]:
    """Parse a Dockerfile into (INSTRUCTION, remainder) pairs.

    Line continuations are joined and standalone comment lines are dropped.
    This is a bounded static parse, not a full Dockerfile grammar.
    """
    logical: list[str] = []
    buffer = ""
    for raw in text.splitlines():
        stripped = raw.strip()
        if not buffer and (not stripped or stripped.startswith("#")):
            continue
        buffer = f"{buffer} {stripped}".strip() if buffer else stripped
        if buffer.endswith("\\"):
            buffer = buffer[:-1].rstrip()
            continue
        logical.append(buffer)
        buffer = ""
    if buffer:
        logical.append(buffer)
    instructions: list[tuple[str, str]] = []
    for line in logical:
        parts = line.split(None, 1)
        if parts:
            instructions.append((parts[0].upper(), parts[1] if len(parts) > 1 else ""))
    return instructions


def image_binding_advisory(dockerfile_text: str) -> str | None:
    """Flag an entrypoint image with no visible build-context provenance.

    This is a bounded static text heuristic, so it is ADVISORY ONLY and routes
    to operator-reviewed quarantine, never to a deterministic rejection: a
    legitimate image can construct its runtime in a helper or package-manager
    step that a text parser cannot understand. Conversely, merely naming a
    compiler proves nothing. The language-neutral signal is whether the image
    declares a runnable entrypoint but never copies any reviewed build-context
    bytes into any stage.
    """
    has_context_copy = False
    has_build_step = False
    entrypoints: list[str] = []
    for keyword, rest in _dockerfile_instructions(dockerfile_text):
        if keyword in {"COPY", "ADD"} and "--from=" not in rest.casefold():
            has_context_copy = True
        elif keyword == "RUN":
            has_build_step = True
        elif keyword in {"ENTRYPOINT", "CMD"}:
            entrypoints.append(rest)
    if entrypoints and not has_context_copy:
        return (
            "Dockerfile sets an entrypoint without copying reviewed build-context "
            "files; the running image may not be the reviewed source"
        )
    if entrypoints and has_context_copy and not has_build_step:
        joined = " ".join(entrypoints).casefold()
        transparent_runtime = re.search(
            r"\b(?:python\d*|node|deno|bun|ruby|php|java|dotnet|elixir|erl|lua|"
            r"swift|bash|sh|npm|pnpm|yarn)\b|"
            r"\.(?:py|js|mjs|cjs|ts|tsx|rb|php|jar|war|dll|exs?|erl|lua|sh)\b",
            joined,
        )
        if transparent_runtime is None:
            return (
                "Dockerfile copies an opaque entrypoint without a visible build "
                "step; the running image may not be the reviewed source"
            )
    return None


def _with_image_binding_advisory(
    decision: ScreeningDecision, advisory: str | None
) -> ScreeningDecision:
    """Escalate a passing decision to operator review on a provenance warning.

    The heuristic is text matching, so it can neither prove nor disprove that
    the image runs the reviewed source. It therefore never rejects: a PASS
    becomes an operator-reviewed QUARANTINE and an existing QUARANTINE gains
    the evidence item; terminal rejections and parked infrastructure failures are
    untouched.
    """
    if advisory is None or decision.outcome not in {
        ScreeningOutcome.PASS,
        ScreeningOutcome.PASS_INCONCLUSIVE,
        ScreeningOutcome.QUARANTINE,
    }:
        return decision
    evidence = (
        *_bounded_reason_evidence(
            decision.evidence,
            reason_code=decision.reason_code,
            limit=_MAX_EVIDENCE - 1,
        ),
        PolicyEvidence("stable-core", "image-binding-heuristic", advisory[:240]),
    )
    return ScreeningDecision(
        outcome=ScreeningOutcome.QUARANTINE,
        detail="private policy quarantine pending operator review",
        manifest_digest=decision.manifest_digest,
        evidence=evidence,
        finding=decision.finding,
        review_audit=decision.review_audit,
        adjudication=decision.adjudication,
        review_notes=decision.review_notes,
        policy_version=decision.policy_version,
        reason_code=decision.reason_code or "image-binding-heuristic",
    )


def _seed_ack_mismatch(body: str, *, expected_pairs: int) -> str | None:
    """Return why a seeding acknowledgement is unusable, or ``None`` if it is.

    ``POST /seed`` answers with the counts it loaded (``pairs``, ``subjects``,
    ``links``). Treating any 2xx as success would pass an image that replies
    ``204``, ``{}``, or ``{"pairs": 0}`` while persisting nothing -- exactly the
    class the probe exists to catch.
    """
    text = body.strip()
    if not text:
        return "the response carried no body"
    try:
        parsed = json.loads(text)
    except ValueError:
        return "the response body was not JSON"
    if not isinstance(parsed, dict):
        return "the response body was not a JSON object"
    raw = parsed.get("pairs")
    if raw is None:
        return "the response omitted the loaded pair count"
    if isinstance(raw, bool) or not isinstance(raw, int):
        return "the response reported a non-integer pair count"
    if raw != expected_pairs:
        return f"it reported {raw} loaded pairs for a wave of {expected_pairs}"
    return None


def _parse_sandbox_usage(output: str) -> _SandboxUsage:
    """Parse the cgroup sample; mirrors the validator's parseRuntimeMetrics."""
    section = ""
    memory_peak: int | None = None
    tmpfs_used: int | None = None
    tmpfs_capacity: int | None = None
    for raw in output.splitlines():
        line = raw.strip()
        if line in {"__memory_peak__", "__tmpfs__"}:
            section = line
            continue
        if not line:
            continue
        if section == "__memory_peak__":
            if line.isdigit():
                memory_peak = int(line)
        elif section == "__tmpfs__":
            fields = line.split()
            if len(fields) < 6:
                continue
            capacity, used = fields[-5], fields[-4]
            if capacity.isdigit() and used.isdigit():
                tmpfs_capacity = int(capacity) * 1024
                tmpfs_used = int(used) * 1024
    return _SandboxUsage(memory_peak, tmpfs_used, tmpfs_capacity)


def _mib(value: int) -> str:
    """Render a byte count in MiB for a bounded, public-safe evidence summary."""
    return f"{value / (1024 * 1024):.0f} MiB"


def _seed_probe_records(probe: _SeedProbe | None) -> list[PolicyEvidence]:
    """The ``/seed`` observation as additive evidence records.

    Two records. The failure class is what shadow mode exists for: operators
    can see how many images would fail the seeding contract, and on which
    class, before any deployment promotes the probe to ``enforce``. The
    envelope sample is recorded for passing images too, because the question a
    cap raises -- whether the fleet's images are anywhere near it -- cannot be
    answered from rejections alone.
    """
    if probe is None:
        return []
    records = []
    if not probe.passed:
        records.append(PolicyEvidence("stable-core", probe.code, probe.detail[:240]))
    summary = probe.usage.summary(
        _validator_sandbox_memory_label(), _VALIDATOR_SANDBOX_TMPFS_SIZE
    )
    if summary:
        records.append(
            PolicyEvidence("stable-core", "seed-envelope-usage", summary[:240])
        )
    return records


def _tool_catalog_probe_records(
    probe: tool_catalog_probe.ProbeVerdict | None,
) -> list[PolicyEvidence]:
    """The tool-catalog measurement as additive evidence records.

    The measurement is recorded for passing images too: how far the fleet's
    harnesses sit from the context window is what decides when ``enforce``
    is safe, and rejections alone cannot show it.
    """
    if probe is None:
        return []
    records = []
    if not probe.passed:
        records.append(PolicyEvidence("stable-core", probe.code, probe.detail[:240]))
    records.append(
        PolicyEvidence(
            "stable-core", tool_catalog_probe.OBSERVATION_CODE, probe.observation
        )
    )
    return records


def _with_probe_evidence(
    decision: ScreeningDecision, records: Sequence[PolicyEvidence]
) -> ScreeningDecision:
    """Append probe records without changing the outcome, capping once.

    ScreeningDecision rejects more than _MAX_EVIDENCE records, so reserve the
    room every probe's records take in a single cut instead of assuming one
    free slot: a saturated decision plus failure classes plus measurements
    would otherwise raise before the worker could submit any verdict at all,
    and capping per probe would let a later probe evict an earlier one's.
    """
    if not records:
        return decision
    tail = tuple(records)[-_MAX_EVIDENCE:]
    keep = max(0, _MAX_EVIDENCE - len(tail))
    return replace(decision, evidence=(*decision.evidence[:keep], *tail))


def _with_seed_probe_evidence(
    decision: ScreeningDecision, probe: _SeedProbe | None
) -> ScreeningDecision:
    """Record the ``/seed`` observation without changing the outcome."""
    return _with_probe_evidence(decision, _seed_probe_records(probe))


def _gateway_call_count(path: str) -> int:
    """Count bounded call markers written by one isolated fake gateway."""
    try:
        data = Path(path).read_bytes()
    except FileNotFoundError:
        return 0
    if len(data) > 64 * 1024:
        raise ValueError("fake gateway call state exceeded safety cap")
    return data.count(b"1\n")


def _prepare_gateway_state() -> tuple[str, str]:
    """Stage host-visible fake-gateway inputs and its writable call counter.

    Root in a rootless Docker user namespace maps to a different host uid.  The
    worker therefore owns the pre-created file and grants that mapped uid only
    append access.  The containing directory is searchable but not writable, so
    the gateway cannot replace the counter with a file the worker cannot read.
    """
    # A systemd worker may use PrivateTmp, but rootless Docker runs outside that
    # namespace. A bind mount from the private /tmp is therefore invisible to
    # the daemon. The fleet gives us an explicit, per-worker host-visible root
    # for these ephemeral inputs; local/test workers retain tempfile's default
    # when it is not configured.  Stage the static gateway script here too:
    # ProtectSystem=strict makes the immutable release path an invalid Docker
    # bind-mount source for the rootless daemon.
    shared_root = os.environ.get("SCREENER_GATEWAY_STATE_ROOT")
    if shared_root:
        Path(shared_root).mkdir(mode=0o700, parents=True, exist_ok=True)
    state_dir = tempfile.mkdtemp(prefix="ditto-gateway-state-", dir=shared_root)
    state_file = str(Path(state_dir) / "model-called")
    try:
        staged_script = Path(state_dir) / "fake_gateway.py"
        shutil.copyfile(Path(__file__).with_name("fake_gateway.py"), staged_script)
        os.chmod(staged_script, 0o444)
        os.chmod(state_dir, 0o711)
        fd = os.open(state_file, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        os.close(fd)
        os.chmod(state_file, 0o622)
        for name in ("semantic-events", _GATEWAY_REQUEST_LOG):
            appendable = Path(state_dir) / name
            fd = os.open(appendable, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            os.close(fd)
            os.chmod(appendable, 0o622)
    except Exception:
        shutil.rmtree(state_dir, ignore_errors=True)
        raise
    return state_dir, state_file


# The gateway appends one measurement per forwarded model request here; the
# worker reads the lines the tool-catalog probe added.
_GATEWAY_REQUEST_LOG = "model-requests"
_TOOL_CATALOG_RUN_FILE = "tool-catalog-run.json"
_MAX_REQUEST_LOG_BYTES = 64 * 1024


def _set_semantic_probe(state_file: str, probe: Mapping[str, object]) -> bool:
    """Atomically stage a bounded private probe for the gateway sidecar only."""
    path = Path(state_file).with_name("semantic-probe.json")
    staged = path.with_suffix(".new")
    payload = json.dumps(probe, sort_keys=True, separators=(",", ":")).encode()
    if len(payload) > 4096:
        return False
    try:
        staged.write_bytes(payload)
        os.chmod(staged, 0o644)
        os.replace(staged, path)
    except OSError:
        with contextlib.suppress(OSError):
            staged.unlink()
        return False
    return True


def _semantic_events(state_file: str, probe_id: str) -> list[str]:
    path = Path(state_file).with_name("semantic-events")
    try:
        raw = path.read_bytes()
    except OSError:
        return []
    if len(raw) > 64 * 1024:
        return []
    events: list[str] = []
    for line in raw.splitlines():
        try:
            item = json.loads(line)
        except (UnicodeError, ValueError):
            continue
        if isinstance(item, dict) and item.get("probe_id") == probe_id:
            event = item.get("event")
            if isinstance(event, str):
                events.append(event)
    return events


def _write_openrouter_shim_certs(state_dir: str) -> None:
    """Mint an ephemeral CA and openrouter.ai leaf for isolated screening.

    Scoring intercepts hardcoded ``https://openrouter.ai/api/v1`` with a
    validator-local TLS shim. Screening must present the same compatibility
    door or an honest OpenRouter client fails the private challenge with
    ``challenge-http-failure`` on the isolated ``--internal`` network.
    """
    root = Path(state_dir)
    ca_key = root / "ca.key"
    ca_crt = root / "ca.crt"
    leaf_key = root / "leaf.key"
    leaf_csr = root / "leaf.csr"
    leaf_crt = root / "leaf.crt"
    leaf_ext = root / "leaf.ext"
    bundle = root / "ca-bundle.pem"
    leaf_ext.write_text(
        "[leaf]\n"
        "basicConstraints=critical,CA:FALSE\n"
        "keyUsage=critical,digitalSignature\n"
        "extendedKeyUsage=serverAuth\n"
        "subjectAltName=DNS:openrouter.ai\n"
        "subjectKeyIdentifier=hash\n"
        "authorityKeyIdentifier=keyid,issuer\n",
        encoding="utf-8",
    )
    subprocess.run(
        [
            "openssl",
            "req",
            "-x509",
            "-newkey",
            "ec",
            "-pkeyopt",
            "ec_paramgen_curve:P-256",
            "-days",
            "5",
            "-nodes",
            "-subj",
            "/CN=openrouter-shim-ca",
            "-sha256",
            "-addext",
            "basicConstraints=critical,CA:TRUE,pathlen:0",
            "-addext",
            "keyUsage=critical,keyCertSign,cRLSign",
            "-addext",
            "subjectKeyIdentifier=hash",
            "-keyout",
            str(ca_key),
            "-out",
            str(ca_crt),
        ],
        check=True,
        capture_output=True,
        text=True,
        timeout=15,
    )
    subprocess.run(
        [
            "openssl",
            "req",
            "-new",
            "-newkey",
            "ec",
            "-pkeyopt",
            "ec_paramgen_curve:P-256",
            "-nodes",
            "-subj",
            "/CN=openrouter.ai",
            "-sha256",
            "-keyout",
            str(leaf_key),
            "-out",
            str(leaf_csr),
        ],
        check=True,
        capture_output=True,
        text=True,
        timeout=15,
    )
    subprocess.run(
        [
            "openssl",
            "x509",
            "-req",
            "-in",
            str(leaf_csr),
            "-CA",
            str(ca_crt),
            "-CAkey",
            str(ca_key),
            "-CAcreateserial",
            "-out",
            str(leaf_crt),
            "-days",
            "5",
            "-extfile",
            str(leaf_ext),
            "-extensions",
            "leaf",
        ],
        check=True,
        capture_output=True,
        text=True,
        timeout=15,
    )
    subprocess.run(
        [
            "openssl",
            "verify",
            "-CAfile",
            str(ca_crt),
            "-purpose",
            "sslserver",
            "-verify_hostname",
            _OPENROUTER_SHIM_HOST,
            str(leaf_crt),
        ],
        check=True,
        capture_output=True,
        text=True,
        timeout=15,
    )
    bundle_parts = [ca_crt.read_bytes()]
    for candidate in _SYSTEM_CA_BUNDLE_CANDIDATES:
        try:
            system_roots = Path(candidate).read_bytes()
        except OSError:
            continue
        if system_roots.strip():
            bundle_parts.append(system_roots)
            break
    bundle.write_bytes(b"\n".join(part.rstrip() + b"\n" for part in bundle_parts))
    for private_input in (ca_key, leaf_csr, leaf_ext, root / "ca.srl"):
        private_input.unlink(missing_ok=True)
    for path, mode in (
        (ca_crt, 0o444),
        (leaf_key, 0o444),
        (leaf_crt, 0o444),
        (bundle, 0o444),
    ):
        os.chmod(path, mode)


def _contains_string(value: object, needle: str) -> bool:
    """Whether a JSON value contains the exact ephemeral gateway token."""
    if isinstance(value, str):
        return needle in value
    if isinstance(value, list):
        return any(_contains_string(item, needle) for item in value)
    if isinstance(value, dict):
        return any(_contains_string(item, needle) for item in value.values())
    return False


def _log_tail(text: str) -> str:
    """Last chunk of a build log, trimmed for the verdict detail field."""
    trimmed = text.strip()
    if len(trimmed) <= _LOG_TAIL_BYTES:
        return trimmed
    return "…" + trimmed[-_LOG_TAIL_BYTES:]


def _challenge_failure_code(output: str) -> str:
    """Return a public-safe challenge error code without exposing its body."""
    match = re.match(r"^HTTP\s+([1-5]\d{2})(?::|\b)", output.strip())
    if match is not None:
        return f"challenge-http-{match.group(1)}"
    if output.strip() == "transport request failed":
        return "challenge-transport-failure"
    return "challenge-http-failure"


def _detail_tail(text: str) -> str:
    """Keep a result detail below the shared protocol's 4,000-char cap."""
    trimmed = text.strip()
    if len(trimmed) <= _MAX_GATE_DETAIL_CHARS:
        return trimmed
    return "…" + trimmed[-(_MAX_GATE_DETAIL_CHARS - 1) :]


def _docker_infrastructure_failure(text: str) -> bool:
    # Compiler diagnostics and BuildKit's Dockerfile excerpt quote submitted
    # source as ``NN | code`` lines. That text is the miner's, so a string such
    # as ``Err("service unavailable")`` on the failing line must not turn a
    # compile error into an infrastructure park. Daemon and transport errors
    # never use this layout.
    normalized = "\n".join(
        line
        for line in text.casefold().splitlines()
        if not _QUOTED_SOURCE_LINE.match(line)
    )
    return any(marker in normalized for marker in _DOCKER_INFRASTRUCTURE_MARKERS)


@contextlib.contextmanager
def _normalized_build_context(tar_path: str) -> Iterator[io.BufferedReader]:
    """Yield the validated archive with portable ownership metadata.

    Miner archives can legitimately originate inside a user namespace and carry
    UID/GID values that the screener host cannot represent. BuildKit attempts to
    apply those IDs while loading stdin and fails before reading the Dockerfile.
    Re-streaming regular files and directories keeps the submitted bytes intact
    while making the transport metadata portable. ``_contract_error`` has
    already rejected links, devices, aliases, duplicates, and unsafe paths.
    """
    fd, normalized_path = tempfile.mkstemp(prefix="ditto-build-context-", suffix=".tgz")
    try:
        with (
            os.fdopen(fd, "wb") as normalized,
            tarfile.open(tar_path, mode="r:gz") as source,
            tarfile.open(fileobj=normalized, mode="w:gz") as destination,
        ):
            for member in source:
                name = member.name.removeprefix("./")
                if not name and member.isdir():
                    continue
                portable = tarfile.TarInfo(name=name)
                portable.type = member.type
                portable.mode = member.mode & 0o7777
                portable.mtime = member.mtime
                portable.uid = 0
                portable.gid = 0
                portable.uname = ""
                portable.gname = ""
                if member.isfile():
                    portable.size = member.size
                    payload = source.extractfile(member)
                    if payload is None:
                        raise tarfile.ReadError(
                            f"validated regular file could not be read: {name}"
                        )
                    destination.addfile(portable, payload)
                else:
                    portable.size = 0
                    destination.addfile(portable)
        with open(normalized_path, "rb") as normalized_input:
            yield normalized_input
    finally:
        with contextlib.suppress(OSError):
            os.unlink(normalized_path)


def _format_stage_timings(history: Sequence[tuple[str, float]], *, end: float) -> str:
    """Fold progress transitions into ``stage=<ms>`` pairs, in order.

    Each stage's duration runs until the next transition (the last until
    ``end``). The per-percent ``source_review_NN`` stages collapse into one
    ``source_review`` bucket, and a revisited stage name accumulates.
    """
    durations: dict[str, int] = {}
    for index, (stage, entered) in enumerate(history):
        exited = history[index + 1][1] if index + 1 < len(history) else end
        name = "source_review" if stage.startswith("source_review_") else str(stage)
        durations[name] = durations.get(name, 0) + round(
            max(0.0, exited - entered) * 1000
        )
    return " ".join(f"{name}_ms={ms}" for name, ms in durations.items())


# Each post-decision battery cleanup command; the lease reserves both.
_PROBE_BATTERY_CLEANUP_S = 15.0


class BuildGate:
    """Runs the build, serve, and model-call checks for one agent at a time.

    Docker CLI calls are funnelled through :meth:`_run` so tests can stub the
    subprocess layer; HTTP (download + health probe) uses the injected client.
    """

    def __init__(
        self,
        config: ScreenerConfig,
        client: httpx.AsyncClient,
        *,
        policy: PolicyEngine,
        journal: ReviewJournal,
        capture_enforce_result: bool = False,
    ) -> None:
        self._config = config
        self._client = client
        # Optional client for the Cathedral API (tests inject a mock transport);
        # None makes each sealed build open its own.
        self._cathedral_client: httpx.AsyncClient | None = None
        # Idempotency key -> room id, so one attempt never starts two paid rooms
        # in this process.
        self._cathedral_rooms: dict[str, str] = {}
        self._policy = policy
        self._journal = journal
        self._static_preflight_audit = StaticPreflightAuditJournal(
            config.static_preflight_audit_file
        )
        self._review_settings_key: tuple[int, str] | None = None
        # Report-only probe battery: (mode, timeout) from the applied revision
        # and per-attempt bounded summaries the worker pops and submits with
        # the shadow review, before the signed decision closes the attempt.
        self._probe_battery: tuple[str, int] = ("off", 120)
        # Report-only reviewer agent: (mode, timeout seconds, max cost USD).
        self._probe_review: tuple[str, int, float] = ("off", 420, 1.0)
        # (revision, scope, checksum) of the revision the battery ran under, so
        # the worker stamps the observation with the settings that produced it.
        self._probe_battery_settings: tuple[int, str, str] = (0, "", "")
        self._probe_battery_reports: dict[UUID, dict[str, Any]] = {}
        self._executor_verified = False
        self._capture_enforce_result = capture_enforce_result
        self._sidecar_auth_tokens: dict[str, str] = {}
        self._configure_source_reviewer(config)

    def _configure_source_reviewer(self, config: ScreenerConfig) -> None:
        l1_reviewer = OpenRouterSourceReviewAgent(
            api_key_file=config.source_review_api_key_file,
            model=config.source_review_model,
            base_url=config.source_review_base_url,
            inference_provider=config.review_inference_provider,
            timeout_seconds=config.source_review_timeout_seconds,
            max_steps=config.source_review_max_steps,
            max_read_bytes=config.source_review_max_read_bytes,
            max_completion_tokens=config.source_review_max_completion_tokens,
            reasoning_effort=config.source_review_reasoning_effort,
            static_preflight_v2_mode=config.static_preflight_v2_mode,
            concern_hold_count=config.review_concern_hold_count,
            clear_min_notes=config.review_clear_min_notes,
        )
        l2_reviewer = TerraSolSourceReviewAgent(
            api_key_file=config.source_review_api_key_file,
            base_url=config.source_review_base_url,
            inference_provider=config.review_inference_provider,
            harness=IsolatedCodingHarness(
                docker_bin=config.docker_bin,
                image=config.l2_analyzer_image,
                rootless_docker_host=(
                    config.docker_host if config.require_rootless_docker else None
                ),
            ),
            workspace_root=config.l2_workspace_root,
            cache_dir=config.l2_cache_dir,
            audit_journal=L2AuditJournal(
                config.l2_audit_journal_file,
                retention_days=config.l2_audit_retention_days,
            ),
            timeout_seconds=config.l2_timeout_seconds,
            max_steps=config.l2_max_steps,
            max_input_tokens=config.l2_max_input_tokens,
            max_output_tokens=config.l2_max_output_tokens,
            max_completion_tokens=config.l2_max_completion_tokens,
            max_completion_request_seconds=config.l2_max_completion_request_seconds,
            max_cost_usd=config.l2_max_cost_usd,
            analyst_reasoning_effort=config.l2_analyst_reasoning_effort,
            critic_reasoning_effort=config.l2_critic_reasoning_effort,
            cache_ttl_seconds=config.l2_cache_ttl_seconds,
            model=config.l2_review_model,
            fallback_models=config.l2_fallback_models,
            l3_enabled=config.l3_review_enabled,
            critic_model=config.l3_review_model,
            critic_provider=config.l3_review_provider,
            # A relayed transport-class fault (rate limit, overloaded, 5xx in a
            # 200 body) on one turn used to discard every completed analyst,
            # critic and adjudicator turn of a ~20 minute review and park the
            # miner on a manual retry. Retry that exact turn once in the lease.
            retry_provider_body_fault_once=True,
            scorer_capabilities_url=config.scorer_capabilities_url,
            expected_scorer_revision=config.expected_scorer_revision,
            require_signed_runtime_lease=config.require_signed_runtime_lease,
            signed_runtime_lease_max_age_seconds=config.signed_runtime_lease_max_age_seconds,
        )
        self._source_reviewer = LayeredSourceReviewAgent(
            l1=l1_reviewer,
            l2=l2_reviewer,
            mode=config.l2_review_mode,
            concern_hold_count=config.review_concern_hold_count,
            clear_min_notes=config.review_clear_min_notes,
            adjudicator=build_adjudicator(config),
            adjudicator_reserve_seconds=config.adjudicator_timeout_seconds,
            always_escalate=config.l2_always_escalate,
            capture_enforce_result=self._capture_enforce_result,
        )

    def apply_review_settings(self, effective: EffectiveReviewSettings) -> bool:
        """Apply one validated revision between leases; return whether it changed."""
        key = (effective.revision, effective.checksum)
        if key == self._review_settings_key:
            return False
        runtime = effective.apply_to(self._config)
        self._policy = load_policy_engine(
            runtime.policy_manifest_file,
            l2_mode=runtime.l2_review_mode,
            manifest_profile=effective.settings.policy_manifest_profile,
            rotation_id=effective.settings.policy_manifest_rotation_id,
        )
        self._configure_source_reviewer(runtime)
        self._probe_battery = (
            effective.settings.probe_battery_mode,
            effective.settings.probe_battery_timeout_seconds,
        )
        self._probe_review = (
            effective.settings.probe_review_mode,
            effective.settings.probe_review_timeout_seconds,
            effective.settings.probe_review_max_cost_usd,
        )
        self._probe_battery_settings = (
            effective.revision,
            effective.scope,
            effective.checksum,
        )
        self._review_settings_key = key
        logger.info(
            "applied review settings revision=%d scope=%s mode=%s model=%s "
            "l3_enabled=%s",
            effective.revision,
            effective.scope,
            runtime.l2_review_mode,
            runtime.l2_review_model,
            runtime.l3_review_enabled,
        )
        return True

    def pop_shadow_review(self, attempt_id: UUID) -> L2RunResult | None:
        """Return and remove one attempt's non-authoritative shadow result."""
        return self._source_reviewer.pop_shadow_result(attempt_id)

    def pop_probe_battery(self, attempt_id: UUID) -> dict[str, Any] | None:
        """Return and remove one attempt's report-only probe battery summary."""
        return self._probe_battery_reports.pop(attempt_id, None)

    def pop_preview_l1_review(self, attempt_id: UUID) -> SourceReviewObservation | None:
        """Return the L1 lead paired with an isolated enforce preview."""
        return self._source_reviewer.pop_preview_l1_result(attempt_id)

    async def screen(
        self,
        *,
        agent_id: UUID,
        attempt_id: UUID,
        bench_version: int,
        miner_hotkey: str,
        sha256: str,
        download_url: str,
        progress: Callable[[ScreenerProgressStage], None] | None = None,
        deadline: Deadline = None,
        publish_image: Callable[[BuiltImageArtifact], Awaitable[None]] | None = None,
        publish_held_image: (
            Callable[[BuiltImageArtifact], Awaitable[None]] | None
        ) = None,
        record_archive_verification: Callable[[], Awaitable[None]] | None = None,
        record_runtime_verification: (
            Callable[[str, str], Awaitable[None]] | None
        ) = None,
        build_only: bool = False,
        replay_runtime_probes: bool = False,
        preverified_image: tuple[str, str] | None = None,
        record_preverified_image: Callable[[], Awaitable[None]] | None = None,
        policy_only: bool = False,
        source_only_build: bool = False,
        record_built_image: Callable[[str], None] | None = None,
        deferred_source_review: bool = False,
        policy_version: int = SCREENING_POLICY_VERSION,
        scored_runtime_evidence: ScoredRuntimeEvidenceLease | None = None,
        scored_runtime_evidence_received_at: int | None = None,
        execution_namespace: UUID | None = None,
        review_lineage: ReviewLineagePacket | None = None,
        sandbox_memory_limit_mib: int | None = None,
    ) -> ScreeningDecision:
        """Screen one agent end-to-end; never raises.

        ``sandbox_memory_limit_mib`` is the live validator harness cap Platform
        stamped on the claim; the runtime probe runs at exactly that cap.

        ``bench_version`` is the exact generation Platform assigned to this
        submission. Private behavioral challenges reuse it so the challenge
        envelope cannot drift from the scored request contract.

        ``deadline`` is an optional monotonic-clock (``loop.time()``) bound for
        the whole screen, derived by the worker from the platform's lease. When
        set, each heavy stage is clamped to the remaining budget and refuses to
        start once the budget is spent, so a slow build or source review can no
        longer run past the lease and have its verdict rejected as expired.

        ``build_only`` selects the mechanical lane. It is used for both an
        already-adjudicated prerequisite rebuild and score-first admission
        whose deep source review is deferred. It skips source review but still
        performs archive/contract validation, build, serve, isolation, and
        image-export work. A mechanical screen can only pass, report a genuine
        deterministic or infrastructure failure in those stages, or run out of
        lease budget; private-policy checks run in the later full review.

        ``deferred_source_review`` distinguishes a fresh score-first admission
        from an already-adjudicated rebuild for the signed platform contract.
        Both mechanical paths skip private-policy work here.

        ``policy_only`` selects a stale-policy rescreen whose previously
        verified image and runtime smoke are retained by Platform. It reruns
        archive/source policy checks without rebuilding, serving, or exporting.

        ``scored_runtime_evidence_received_at`` is the wall-clock second the
        claim carrying ``scored_runtime_evidence`` arrived. The signed lease's
        freshness is judged against it, so build and L1 time cannot age it out.

        ``source_only_build`` inventories and builds a fixture in an isolated
        namespace, then runs L1/L2 source policy without serving the image or
        loading any private challenge bank. It has no publish callback.
        """

        _SANDBOX_MEMORY_MIB.set(
            sandbox_memory_limit_mib or runtime_envelope().memory_limit_mib
        )
        if build_only and policy_only:
            raise ValueError("build-only and policy-only modes are mutually exclusive")
        if source_only_build and (
            build_only or policy_only or execution_namespace is None
        ):
            raise ValueError("source-only build requires an isolated full source path")
        if execution_namespace is not None and (
            publish_image is not None or publish_held_image is not None
        ):
            raise ValueError("isolated execution cannot publish or import an image")
        if replay_runtime_probes and (not build_only or policy_version != 13):
            raise ValueError("replay runtime probes require v13 build-only mode")
        if preverified_image is not None and (
            not replay_runtime_probes
            or publish_image is not None
            or record_preverified_image is None
        ):
            raise ValueError("preverified image requires isolated replay mode")

        def core_decision(
            outcome: ScreeningOutcome,
            *,
            code: str,
            summary: str,
            detail: str,
        ) -> ScreeningDecision:
            return make_core_decision(
                outcome,
                code=code,
                summary=summary,
                detail=detail,
                policy_version=policy_version,
            )

        loop = asyncio.get_running_loop()
        screen_started = loop.time()
        # (stage, entered_at) transitions; folded into one per-stage timing
        # log line when the screen ends, so operators can see where each
        # screening spent its wall clock without any external tooling.
        stage_history: list[tuple[str, float]] = []

        def report(stage: ScreenerProgressStage) -> None:
            stage_history.append((stage, loop.time()))
            try:
                if progress is not None:
                    progress(stage)
            except Exception:  # noqa: BLE001 - telemetry cannot affect screening
                logger.warning("screener progress callback failed; screening continues")

        # Attempt identity prevents stale runtime/build resources from a
        # crashed or reissued ticket from colliding with its replacement.  The
        # published image reference remains stable for the immutable agent
        # submission; downstream consumers and rescreens share that identity.
        execution_id = f"{agent_id}-{attempt_id}"
        if execution_namespace is not None:
            execution_id += f"-{execution_namespace.hex}"
        build_tag = f"ditto-screen/{execution_id}:latest"
        image_ref = (
            f"ditto-screen/{agent_id}:latest"
            if execution_namespace is None
            else f"ditto-screen/canary-{execution_namespace.hex}:latest"
        )
        container = f"ditto-screen-{execution_id}"
        gateway_container = f"ditto-gateway-{execution_id}"
        network = f"ditto-screen-{execution_id}"
        gateway_state_dir, _ = _prepare_gateway_state()
        tmp_path: str | None = None
        review_task: asyncio.Task[SourceReviewObservation] | None = None
        review_factory: (
            Callable[[], Coroutine[Any, Any, SourceReviewObservation]] | None
        ) = None
        used_local_docker = False
        try:
            report("downloading")
            if (
                exhausted := self._lease_exhausted(
                    deadline, "download", policy_version=policy_version
                )
            ) is not None:
                return exhausted
            tmp_path, dl_detail = await self._download_verified(download_url, sha256)
            if tmp_path is None:
                outcome = (
                    ScreeningOutcome.RETRYABLE_INFRA
                    if dl_detail.startswith("artifact download")
                    else ScreeningOutcome.DETERMINISTIC_REJECT
                )
                detail = (
                    f"screener error: {dl_detail}"
                    if outcome == ScreeningOutcome.RETRYABLE_INFRA
                    else dl_detail
                )
                return core_decision(
                    outcome,
                    code="artifact-download"
                    if outcome == ScreeningOutcome.RETRYABLE_INFRA
                    else "artifact-invalid",
                    summary="artifact download infrastructure failed"
                    if outcome == ScreeningOutcome.RETRYABLE_INFRA
                    else "artifact violated the bounded download contract",
                    detail=detail,
                )
            report("validating")
            contract_error = self._contract_error(tmp_path)
            if contract_error is not None:
                return core_decision(
                    ScreeningOutcome.DETERMINISTIC_REJECT,
                    code="container-harness-contract",
                    summary="artifact does not satisfy the container harness contract",
                    detail=contract_error,
                )
            source_digest, source_paths = self._source_metadata(tmp_path)
            if policy_version >= 13 and record_archive_verification is not None:
                # The streamed archive digest and its bounded container
                # contract have both been verified. Record before a later L4
                # hold can skip the build/runtime path.
                await record_archive_verification()

            if build_only:
                # The mechanical lane is the whole screen now that model source
                # review is retired (owner decision 2026-11-07). The static
                # malicious-source preflight is a safety check, not a review: it
                # still runs before any submission-controlled Dockerfile or
                # image, deterministically and without a model.
                #
                # Fail closed by design. ``malicious_preflight`` returns only
                # matches it could not prove inert (legacy decisive rules after
                # the reachability filter, or v2 decisive candidates in
                # ``enforce``). The full lane below used to route such a lead
                # to the L2/L3 reviewer, but under policy >= 13 even a court
                # clear was held as a quarantine pending verification, so a
                # lead never passed unreviewed. With the reviewer and holds
                # gone the outcome is pass or reject, and the safety layer
                # rejects, with file and line locations so the miner can fix
                # and resubmit; an operator can act on a false positive.
                try:
                    static_lead = TarSourceRepository(tmp_path).malicious_preflight(
                        artifact_sha256=sha256.lower(),
                        mode=self._config.static_preflight_v2_mode,
                        policy_version=policy_version,
                        audit_recorder=lambda payload: (
                            self._static_preflight_audit.record(
                                agent_id=agent_id,
                                attempt_id=attempt_id,
                                artifact_sha256=sha256.lower(),
                                payload=payload,
                            )
                        ),
                    )
                except StaticPreflightAuditError as error:
                    logger.exception(
                        "static preflight audit failed agent_id=%s attempt_id=%s",
                        agent_id,
                        attempt_id,
                    )
                    return core_decision(
                        ScreeningOutcome.RETRYABLE_INFRA,
                        code="static-preflight-audit-failed",
                        summary="static preflight audit journal write failed",
                        detail=f"screener error: {error}",
                    )
                if static_lead is not None:
                    logger.warning(
                        "static-source safety reject agent_id=%s attempt_id=%s "
                        "categories=%s execution_started=false",
                        agent_id,
                        attempt_id,
                        ",".join(static_lead.categories),
                    )
                    return core_decision(
                        ScreeningOutcome.DETERMINISTIC_REJECT,
                        code=STATIC_MALICIOUS_SOURCE_REASON_CODE,
                        summary=(
                            "static safety check found malicious-source patterns; "
                            "execution was not started"
                        ),
                        detail=static_malicious_source_detail(static_lead),
                    )

            # General source review is deliberately deferred until the image
            # has built and passed its runtime contract. Broken Dockerfiles and
            # unhealthy containers should not consume model-review capacity.
            # The static preflight below remains before build because it is the
            # safety boundary for submission-controlled Docker execution.
            in_policy_phase = False

            def report_review_progress(completed: int, total: int) -> None:
                if in_policy_phase:
                    report(source_review_progress_stage(completed, total))

            preflight_clearance: SourceReviewObservation | None = None

            # Verify required rootless Docker isolation before any paid
            # pre-execution source review or build runs (policy-only rescreens
            # reuse a retained image and never invoke local Docker).
            if (
                not policy_only
                and (
                    executor_decision := await self._ensure_executor_ready(
                        deadline=deadline, policy_version=policy_version
                    )
                )
                is not None
            ):
                return executor_decision

            # The mechanical lane deliberately skips source / pre-execution
            # review (the static lead and agentic reviewer): no lead is
            # resolved, no reviewer is launched, and the policy receives no
            # source-review callback below. Archive, build, runtime-health,
            # isolation, and export gates remain authoritative.
            if not build_only:
                # Static rules run before any submission-controlled Dockerfile or
                # image, but they are routing leads rather than proof. Resolve an
                # elevated lead with the inert L2/L3 harness before deciding
                # whether untrusted build execution may start.
                try:
                    preflight = TarSourceRepository(tmp_path).malicious_preflight(
                        artifact_sha256=sha256.lower(),
                        mode=self._config.static_preflight_v2_mode,
                        policy_version=policy_version,
                        audit_recorder=lambda payload: (
                            self._static_preflight_audit.record(
                                agent_id=agent_id,
                                attempt_id=attempt_id,
                                artifact_sha256=sha256.lower(),
                                payload=payload,
                            )
                        ),
                    )
                except StaticPreflightAuditError as error:
                    logger.exception(
                        "static preflight audit failed agent_id=%s attempt_id=%s",
                        agent_id,
                        attempt_id,
                    )
                    return core_decision(
                        ScreeningOutcome.RETRYABLE_INFRA,
                        code="static-preflight-audit-failed",
                        summary="static preflight audit journal write failed",
                        detail=f"screener error: {error}",
                    )
                if preflight is not None:
                    logger.warning(
                        "static-source review lead agent_id=%s attempt_id=%s "
                        "categories=%s execution_started=false",
                        agent_id,
                        attempt_id,
                        ",".join(preflight.categories),
                    )
                    resolved_preflight = await self._source_reviewer.resolve_lead(
                        tmp_path,
                        artifact_sha256=sha256.lower(),
                        attempt_id=attempt_id,
                        l1_observation=preflight,
                        progress=(
                            lambda completed, total: report(
                                source_review_progress_stage(completed, total)
                            )
                        ),
                        deadline=deadline,
                        policy_version=policy_version,
                        scored_runtime_evidence=scored_runtime_evidence,
                        scored_runtime_evidence_received_at=(
                            scored_runtime_evidence_received_at
                        ),
                        bench_version=bench_version,
                    )
                    if source_review_low_clearance_allowed(
                        resolved_preflight, policy_version=policy_version
                    ):
                        preflight_clearance = resolved_preflight
                    elif (
                        resolved_preflight.adjudication is not None
                        and resolved_preflight.adjudication.get("decision") == "clear"
                    ):
                        # An L4 clear settles the static lead, but a full
                        # screen still owes Platform a verified built image.
                        # Returning PASS here bypasses build/export and makes
                        # the worker correctly reject the incomplete result.
                        # Carry this exact cleared observation into the normal
                        # post-build policy phase so its signed L4 evidence is
                        # retained on the final verdict. Under v13 that verdict
                        # is a held QUARANTINE until Platform verifies
                        # source-only clears.
                        preflight_clearance = resolved_preflight
                    elif resolved_preflight.failure_disposition == "pass_inconclusive":
                        # Continue through cheap mechanical/runtime gates exactly
                        # once and retain this observation for terminal defer.
                        preflight_clearance = resolved_preflight
                    else:
                        decision = self._policy.preexecution_source_decision(
                            resolved_preflight,
                            policy_version=policy_version,
                        )

                        async def unreachable_challenge(
                            _challenge_id: str,
                            _request: Mapping[str, object],
                            _timeout: float,
                        ) -> ChallengeObservation:
                            raise RuntimeError(
                                "unresolved pre-execution review never starts a "
                                "challenge"
                            )

                        context = PolicyContext(
                            agent_id=agent_id,
                            attempt_id=attempt_id,
                            bench_version=bench_version,
                            miner_hotkey=miner_hotkey,
                            artifact_sha256=sha256.lower(),
                            source_digest=source_digest,
                            source_paths=source_paths,
                            build_elapsed_ms=0,
                            health_elapsed_ms=0,
                            run_challenge=unreachable_challenge,
                            review_source=None,
                            policy_version=policy_version,
                        )
                        self._journal.record(context=context, decision=decision)
                        return decision

                if preflight_clearance is None:

                    async def review_locally() -> SourceReviewObservation:
                        return await self._source_reviewer.review(
                            tmp_path,
                            artifact_sha256=sha256.lower(),
                            attempt_id=attempt_id,
                            progress=report_review_progress,
                            deadline=deadline,
                            policy_version=policy_version,
                            scored_runtime_evidence=scored_runtime_evidence,
                            scored_runtime_evidence_received_at=(
                                scored_runtime_evidence_received_at
                            ),
                            bench_version=bench_version,
                            review_lineage=review_lineage,
                        )

                    review_factory = review_locally
                else:

                    async def cleared_preflight() -> SourceReviewObservation:
                        assert preflight_clearance is not None
                        return preflight_clearance

                    review_factory = cleared_preflight

            if policy_only:
                # A policy-only rescreen has retained build/runtime evidence,
                # so it bypasses the normal post-health point that starts this
                # task.  Start the same deferred source-review task before the
                # policy asks for it; otherwise ``review_source`` asserts and
                # the rescreen is incorrectly reported as infrastructure
                # failure without producing review evidence.
                if review_factory is None:
                    return core_decision(
                        ScreeningOutcome.RETRYABLE_INFRA,
                        code="source-review-unavailable",
                        summary="policy-only rescreen could not start source review",
                        detail="screener error: source review was not initialized",
                    )
                review_task = asyncio.create_task(review_factory())

                async def unavailable_challenge(
                    _challenge_id: str,
                    _request: Mapping[str, object],
                    _timeout: float,
                ) -> ChallengeObservation:
                    raise RuntimeError("policy-only rescreen does not start a runtime")

                async def review_source():  # type: ignore[no-untyped-def]
                    nonlocal in_policy_phase
                    in_policy_phase = True
                    assert review_task is not None
                    return await review_task

                context = PolicyContext(
                    agent_id=agent_id,
                    attempt_id=attempt_id,
                    bench_version=bench_version,
                    miner_hotkey=miner_hotkey,
                    artifact_sha256=sha256.lower(),
                    source_digest=source_digest,
                    source_paths=source_paths,
                    build_elapsed_ms=0,
                    health_elapsed_ms=0,
                    run_challenge=unavailable_challenge,
                    review_source=review_source,
                    policy_version=policy_version,
                )
                report("validating")
                decision = await self._policy.evaluate(context, skip_challenges=True)
                if (
                    decision.outcome == ScreeningOutcome.PASS
                    and preflight_clearance is not None
                    and preflight_clearance.failure_disposition == "pass_inconclusive"
                ):
                    deferred = self._policy.preexecution_source_decision(
                        preflight_clearance,
                        policy_version=policy_version,
                    )
                    decision = ScreeningDecision(
                        outcome=deferred.outcome,
                        detail=deferred.detail,
                        manifest_digest=decision.manifest_digest,
                        evidence=(*deferred.evidence, *decision.evidence),
                        finding=deferred.finding,
                        review_audit=deferred.review_audit,
                        adjudication=deferred.adjudication,
                        review_notes=deferred.review_notes,
                        policy_version=policy_version,
                        reason_code=deferred.reason_code,
                    )
                decision = _with_image_binding_advisory(
                    decision, self._image_binding_advisory(tmp_path)
                )
                self._journal.record(context=context, decision=decision)
                return decision

            report("building")
            if (
                exhausted := self._lease_exhausted(
                    deadline, "build", policy_version=policy_version
                )
            ) is not None:
                return exhausted
            build_timeout = self._config.build_timeout_seconds
            remaining = self._lease_remaining(deadline)
            if remaining is not None:
                build_timeout = min(build_timeout, remaining)
            # The Cathedral build is bounded by its own limit and the live
            # lease (polled each round), never by the lease left right now.
            started = asyncio.get_running_loop().time()
            built = False
            build_detail = ""
            built_image_id: str | None = None
            if preverified_image is not None:
                if (
                    executor_decision := await self._ensure_executor_ready(
                        deadline=deadline, policy_version=policy_version
                    )
                ) is not None:
                    return executor_decision
                used_local_docker = True
                image_path, expected_image_id = preverified_image
                if not self._replay_image_config_matches(image_path, expected_image_id):
                    return core_decision(
                        ScreeningOutcome.RETRYABLE_INFRA,
                        code="replay-image-identity-mismatch",
                        summary="verified replay image identity did not match",
                        detail=(
                            "screener error: image tar config differs from the "
                            "pinned image ID"
                        ),
                    )
                built, build_detail, built_image_id = await self._load_remote_image(
                    image_path, expected_image_id, timeout=min(build_timeout, 120.0)
                )
                if built and built_image_id != expected_image_id:
                    raise RuntimeError("preverified image ID changed during import")
                if built:
                    assert record_preverified_image is not None
                    await record_preverified_image()
            if not built and preverified_image is None:
                if (
                    executor_decision := await self._ensure_executor_ready(
                        deadline=deadline, policy_version=policy_version
                    )
                ) is not None:
                    return executor_decision
                used_local_docker = True
                if self._config.build_backend == "cathedral":
                    built, build_detail, built_image_id = await self._build_cathedral(
                        tmp_path,
                        agent_id=agent_id,
                        attempt_id=attempt_id,
                        build_tag=build_tag,
                        timeout=self._config.build_timeout_seconds,
                        deadline=deadline,
                    )
                else:
                    built, build_detail, built_image_id = await self._build(
                        tmp_path,
                        build_tag,
                        timeout=self._config.build_timeout_seconds,
                        deadline=deadline,
                    )
            build_elapsed_ms = round(
                (asyncio.get_running_loop().time() - started) * 1000
            )
            if not built:
                if preverified_image is not None:
                    return core_decision(
                        ScreeningOutcome.RETRYABLE_INFRA,
                        code="replay-image-load-failed",
                        summary="verified replay image could not be loaded",
                        detail=f"screener error: {build_detail}",
                    )
                if self._config.build_backend == "cathedral" and (
                    build_detail.startswith(CATHEDRAL_INFRA_PREFIX)
                ):
                    # Cathedral's failures, including its time-outs, are never
                    # the miner's: not docker-build and not docker-build-timeout.
                    return core_decision(
                        ScreeningOutcome.RETRYABLE_INFRA,
                        code=CATHEDRAL_BUILD_INFRASTRUCTURE,
                        summary="Cathedral sealed build infrastructure failed",
                        detail=f"screener error: {build_detail}",
                    )
                if build_detail.startswith(_IMAGE_TOO_LARGE_PREFIX):
                    return core_decision(
                        ScreeningOutcome.DETERMINISTIC_REJECT,
                        code="screened-image-too-large",
                        summary="screened Docker image exceeded the archive size limit",
                        detail=build_detail.removeprefix(_IMAGE_TOO_LARGE_PREFIX),
                    )
                if build_detail.startswith("[timeout after"):
                    return core_decision(
                        ScreeningOutcome.DETERMINISTIC_REJECT,
                        code="docker-build-timeout",
                        summary=(
                            "artifact Docker image build exceeded the build time limit"
                        ),
                        detail=f"build failed: {build_detail}",
                    )
                lease_expired = build_detail.startswith("[lease expired after")
                retryable = lease_expired or _docker_infrastructure_failure(
                    build_detail
                )
                return core_decision(
                    ScreeningOutcome.RETRYABLE_INFRA
                    if retryable
                    else ScreeningOutcome.DETERMINISTIC_REJECT,
                    code=DOCKER_BUILD_INFRASTRUCTURE if retryable else "docker-build",
                    summary=(
                        "Docker build infrastructure failed"
                        if retryable
                        else "artifact Docker image did not build"
                    ),
                    detail=(
                        "screener error: Docker build infrastructure: "
                        + (
                            f"lease expired during build ({build_detail})"
                            if lease_expired
                            else build_detail
                        )
                        if retryable
                        else f"build failed: {build_detail}"
                    ),
                )
            if built_image_id is None:
                raise RuntimeError("successful Docker build did not return an image id")
            if record_built_image is not None:
                record_built_image(built_image_id)
            if source_only_build:
                if review_factory is None:
                    return core_decision(
                        ScreeningOutcome.RETRYABLE_INFRA,
                        code="source-review-unavailable",
                        summary="source fixture review could not start",
                        detail="screener error: source review was not initialized",
                    )
                source_review_task = asyncio.create_task(review_factory())
                review_task = source_review_task

                async def source_fixture_challenge(
                    _challenge_id: str,
                    _request: Mapping[str, object],
                    _timeout: float,
                ) -> ChallengeObservation:
                    raise RuntimeError("source fixture never runs private challenges")

                async def source_fixture_review():  # type: ignore[no-untyped-def]
                    nonlocal in_policy_phase
                    in_policy_phase = True
                    return await source_review_task

                context = PolicyContext(
                    agent_id=agent_id,
                    attempt_id=attempt_id,
                    bench_version=bench_version,
                    miner_hotkey=miner_hotkey,
                    artifact_sha256=sha256.lower(),
                    source_digest=source_digest,
                    source_paths=source_paths,
                    build_elapsed_ms=build_elapsed_ms,
                    health_elapsed_ms=0,
                    run_challenge=source_fixture_challenge,
                    review_source=source_fixture_review,
                    policy_version=policy_version,
                )
                report("validating")
                decision = await self._policy.evaluate(context, skip_challenges=True)
                self._journal.record(context=context, decision=decision)
                return decision

            report("starting")
            exhausted = self._lease_exhausted(
                deadline, "serve check", policy_version=policy_version
            )
            if exhausted is not None:
                return exhausted
            started = asyncio.get_running_loop().time()
            audit_runtime: _AuditRuntime | None
            serve_result, audit_runtime = await self._run_and_probe(
                built_image_id,
                container,
                gateway_container=gateway_container,
                network=network,
                gateway_state_dir=gateway_state_dir,
                bench_version=bench_version,
                progress=report,
            )
            health_elapsed_ms = round(
                (asyncio.get_running_loop().time() - started) * 1000
            )
            if not serve_result.passed:
                outcome = (
                    ScreeningOutcome.RETRYABLE_INFRA
                    if serve_result.retryable
                    else ScreeningOutcome.DETERMINISTIC_REJECT
                )
                prefix = (
                    "screener error" if serve_result.retryable else "serve check failed"
                )
                return core_decision(
                    outcome,
                    code=serve_result.code
                    or (
                        "serve-infrastructure"
                        if serve_result.retryable
                        else "health-contract"
                    ),
                    summary="screening runtime infrastructure failed"
                    if serve_result.retryable
                    else (
                        "harness model request does not fit the scoring "
                        "model's context window"
                        if serve_result.code == tool_catalog_probe.CONTEXT_OVERFLOW_CODE
                        else "container did not satisfy the seeding contract"
                        if serve_result.code
                        else "container did not satisfy the health contract"
                    ),
                    detail=f"{prefix}: {serve_result.detail}",
                )
            if audit_runtime is None:
                raise RuntimeError("healthy harness has no isolated audit runtime")
            active_audit_runtime: _AuditRuntime = audit_runtime

            if review_factory is not None:
                review_task = asyncio.create_task(review_factory())

            async def run_challenge(
                challenge_id: str, request: Mapping[str, object], timeout: float
            ) -> ChallengeObservation:
                nonlocal active_audit_runtime
                (
                    observation,
                    active_audit_runtime,
                ) = await self._run_private_challenge_with_compatibility(
                    challenge_id,
                    request,
                    timeout,
                    audit_runtime=active_audit_runtime,
                    tag=built_image_id,
                    container=container,
                    gateway_container=gateway_container,
                    network=network,
                    gateway_state_dir=gateway_state_dir,
                )
                return observation

            async def review_source():  # type: ignore[no-untyped-def]
                nonlocal in_policy_phase
                in_policy_phase = True
                assert review_task is not None
                return await review_task

            context = PolicyContext(
                agent_id=agent_id,
                attempt_id=attempt_id,
                bench_version=bench_version,
                miner_hotkey=miner_hotkey,
                artifact_sha256=sha256.lower(),
                source_digest=source_digest,
                source_paths=source_paths,
                build_elapsed_ms=build_elapsed_ms,
                health_elapsed_ms=health_elapsed_ms,
                run_challenge=run_challenge,
                # A build-only pass skipped source review, so the policy is
                # given no source-review source and never runs the selector
                # (anti-cheat) phase.
                review_source=None if build_only else review_source,
                policy_version=policy_version,
            )
            report("validating")
            exhausted = self._lease_exhausted(
                deadline, "policy review", policy_version=policy_version
            )
            if exhausted is not None:
                return exhausted
            decision = await self._policy.evaluate(
                context,
                build_only=build_only,
                deferred_source_review=deferred_source_review,
                skip_challenges=source_only_build,
            )
            if (
                policy_version < STRICT_TWO_OUTCOME_POLICY_VERSION
                and decision.outcome == ScreeningOutcome.INCONCLUSIVE
                and review_task is not None
                and any(
                    evidence.code == "challenge-transport-failure"
                    for evidence in decision.evidence
                )
            ):
                # Historical policy lets a source-only L4 decision settle an
                # auxiliary oracle transport failure. V13 makes the runtime
                # observation mandatory, so it remains non-passing for the
                # retry/deadline finalizer instead of asking source review to
                # clear a check it could not perform.
                observation = await review_task
                settled = await self._source_reviewer.settle_oracle_transport_failure(
                    observation,
                    archive_path=tmp_path,
                    deadline=deadline,
                    policy_version=policy_version,
                )
                if settled.adjudication is not None:
                    source_decision = self._policy.preexecution_source_decision(
                        settled,
                        policy_version=policy_version,
                    )
                    decision = ScreeningDecision(
                        outcome=source_decision.outcome,
                        detail=source_decision.detail,
                        manifest_digest=decision.manifest_digest,
                        evidence=(*decision.evidence, *source_decision.evidence),
                        finding=(
                            source_decision.finding
                            if source_decision.finding is not None
                            else decision.finding
                        ),
                        review_audit=(
                            source_decision.review_audit
                            if source_decision.review_audit is not None
                            else decision.review_audit
                        ),
                        adjudication=source_decision.adjudication,
                        review_notes=(
                            source_decision.review_notes or decision.review_notes
                        ),
                        policy_version=policy_version,
                        reason_code=source_decision.reason_code,
                    )
            if (
                decision.outcome == ScreeningOutcome.PASS
                and preflight_clearance is not None
                and preflight_clearance.failure_disposition == "pass_inconclusive"
            ):
                deferred = self._policy.preexecution_source_decision(
                    preflight_clearance,
                    policy_version=policy_version,
                )
                decision = ScreeningDecision(
                    outcome=deferred.outcome,
                    detail=deferred.detail,
                    manifest_digest=decision.manifest_digest,
                    evidence=(*deferred.evidence, *decision.evidence),
                    finding=deferred.finding,
                    review_audit=deferred.review_audit,
                    adjudication=deferred.adjudication,
                    review_notes=deferred.review_notes,
                    policy_version=policy_version,
                    reason_code=deferred.reason_code,
                )
            # The image-binding advisory can only escalate a PASS to an
            # operator-reviewed QUARANTINE. The mechanical lane collected no
            # source-review evidence, so keep its policy decision as-is and
            # apply the advisory only on a full screen.
            if not build_only:
                decision = _with_image_binding_advisory(
                    decision, self._image_binding_advisory(tmp_path)
                )
            # Shadow mode observes only: the seeding signal is recorded as
            # evidence beside the outcome the policy already reached.
            decision = _with_probe_evidence(
                decision,
                [
                    *_tool_catalog_probe_records(
                        active_audit_runtime.tool_catalog_probe
                    ),
                    *_seed_probe_records(active_audit_runtime.seed_probe),
                ],
            )
            self._journal.record(context=context, decision=decision)
            held_source_review = is_held_source_review(decision)
            image_publisher = (
                publish_held_image if held_source_review else publish_image
            )
            if (
                decision.outcome
                in {ScreeningOutcome.PASS, ScreeningOutcome.PASS_INCONCLUSIVE}
                or held_source_review
            ) and image_publisher is not None:
                report("submitting")
                # A held image is supplemental evidence. Keep time to submit
                # the authoritative quarantine even if export is slow.
                image_deadline = deadline
                if held_source_review and deadline is not None:
                    image_deadline = (
                        deadline.offset(30.0)
                        if isinstance(deadline, LeaseDeadline)
                        else deadline - 30.0
                    )
                if (
                    exhausted := self._lease_exhausted(
                        image_deadline, "image export", policy_version=policy_version
                    )
                ) is not None:
                    return decision if held_source_review else exhausted
                try:
                    image = await self._export_image(
                        built_image_id,
                        image_ref=image_ref,
                        deadline=image_deadline,
                    )
                except _ScreenedImageTooLargeError as error:
                    if held_source_review:
                        logger.warning("held image export exceeded limit: %s", error)
                        return decision
                    return core_decision(
                        ScreeningOutcome.DETERMINISTIC_REJECT,
                        code="screened-image-too-large",
                        summary="screened Docker image exceeded the archive size limit",
                        detail=str(error),
                    )
                except _LeaseDeadlineError:
                    if held_source_review:
                        return decision
                    return self._lease_exhausted(
                        deadline, "image export", policy_version=policy_version
                    ) or core_decision(
                        ScreeningOutcome.RETRYABLE_INFRA,
                        code="lease-budget-exhausted",
                        summary="screening lease budget exhausted before completion",
                        detail=(
                            "screener error: lease budget exhausted during image export"
                        ),
                    )
                except Exception as error:  # noqa: BLE001 - classify export infra
                    if held_source_review:
                        logger.warning("held image export failed: %s", error)
                        return decision
                    return core_decision(
                        ScreeningOutcome.RETRYABLE_INFRA,
                        code="screened-image-export-failed",
                        summary="screened Docker image export failed",
                        detail=f"screener error: image export failed: {error}",
                    )
                try:
                    publisher = image_publisher
                    await _await_within_lease(
                        lambda: publisher(image), image_deadline, "image upload"
                    )
                except (TimeoutError, _LeaseDeadlineError):
                    if held_source_review:
                        return decision
                    return core_decision(
                        ScreeningOutcome.RETRYABLE_INFRA,
                        code="lease-budget-exhausted",
                        summary="screening lease budget exhausted before completion",
                        detail=(
                            "screener error: lease budget exhausted during image upload"
                        ),
                    )
                except ScreenedImageUploadUnavailable as error:
                    # Transport or 5xx on a submission-independent upload step
                    # (Platform restarting, its gateway, or object storage):
                    # Platform's bounded infra retry takes it from here.
                    if held_source_review:
                        logger.warning("held image upload failed: %s", error)
                        return decision
                    return core_decision(
                        ScreeningOutcome.RETRYABLE_INFRA,
                        code=IMAGE_UPLOAD_PLATFORM_UNAVAILABLE,
                        summary="Platform was unavailable for the screened image",
                        detail=f"screener error: image upload failed: {error}",
                    )
                except Exception as error:  # noqa: BLE001 - publish is parked infra
                    if held_source_review:
                        logger.warning("held image upload failed: %s", error)
                        return decision
                    return core_decision(
                        ScreeningOutcome.RETRYABLE_INFRA,
                        code="image-upload-failed",
                        summary="screened Docker image upload failed",
                        detail=f"screener error: image upload failed: {error}",
                    )
                finally:
                    with contextlib.suppress(OSError):
                        os.unlink(image.path)
            # Shadow probes mutate the harness's memory and model-gateway state.
            # Run them only after the policy decision and screened-image handoff
            # are complete, so neither their responses nor their side effects
            # can influence the authoritative challenge or outcome. Reserve 30s
            # for Platform's lease completion and cap the entire shadow lane at
            # 15s, including all receipt writes; an observation is expendable.
            if (
                policy_version == 13
                and self._config.v13_runtime_receipts_mode == "shadow"
                and record_runtime_verification is not None
            ):
                remaining = self._lease_remaining(deadline)
                # An independent replay lease has room for the complete
                # public probe set; ordinary screening keeps its 15s
                # expendable shadow budget.
                probe_cap = 180.0 if replay_runtime_probes else 15.0
                shadow_budget = (
                    probe_cap if remaining is None else min(probe_cap, remaining - 30.0)
                )
                if shadow_budget > 0:
                    try:
                        async with asyncio.timeout(shadow_budget):
                            await self._run_v13_runtime_observations(
                                audit_runtime=active_audit_runtime,
                                probe_container=gateway_container,
                                attempt_id=attempt_id,
                                artifact_sha256=sha256.lower(),
                                image_id=built_image_id,
                                bench_version=bench_version,
                                deadline=deadline,
                                record=record_runtime_verification,
                                include_runs=not build_only or replay_runtime_probes,
                            )
                    except TimeoutError:
                        logger.info("v13 shadow runtime observation budget expired")
                    except Exception:  # noqa: BLE001 - never change a settled decision
                        logger.exception("v13 shadow runtime observations unavailable")
            # The probe battery runs last for the same reason: it drives the
            # screened image with dictated model replies, so it must never
            # precede the decision it cannot influence. Mode, budget and the
            # stamped revision are read once, before any await, so a revision
            # applied mid-battery cannot be attributed to this one.
            battery_mode, battery_timeout = self._probe_battery
            review_mode, review_timeout, review_cost = self._probe_review
            bound = self._probe_battery_settings
            review_key = self._config.probe_review_key_file
            run_review = (
                review_mode == "shadow"
                and review_key is not None
                and os.path.isfile(review_key)
            )
            if battery_mode == "shadow" and not (
                policy_version == 13
                and not build_only
                and used_local_docker
                and built_image_id
            ):
                logger.info(
                    "probe battery not applicable agent_id=%s policy=%s "
                    "build_only=%s local_docker=%s image=%s",
                    agent_id,
                    policy_version,
                    build_only,
                    used_local_docker,
                    bool(built_image_id),
                )
            if (
                battery_mode == "shadow"
                and policy_version == 13
                and not build_only
                and used_local_docker
                and built_image_id
            ):
                remaining = self._lease_remaining(deadline)
                budget = float(battery_timeout) + (
                    float(review_timeout) if run_review else 0.0
                )
                if remaining is not None:
                    # Reserve the decision's 30 s plus both bounded cleanups.
                    budget = min(
                        budget, remaining - 30.0 - 2 * _PROBE_BATTERY_CLEANUP_S
                    )
                if budget <= 0:
                    logger.info(
                        "probe battery skipped agent_id=%s: no lease budget left",
                        agent_id,
                    )
                if budget > 0:
                    try:
                        battery = await self._run_probe_battery(
                            image_id=built_image_id,
                            artifact_sha256=sha256.lower(),
                            bench_version=bench_version,
                            budget=budget,
                            battery_budget=float(battery_timeout),
                            archive_path=tmp_path if run_review else None,
                            review_timeout=float(review_timeout),
                            review_max_cost_usd=float(review_cost),
                        )
                        battery["settings_revision"] = bound[0]
                        battery["settings_scope"] = bound[1]
                        battery["settings_checksum"] = bound[2]
                        self._probe_battery_reports[attempt_id] = battery
                        review_summary = battery.get("review") or {}
                        logger.info(
                            "probe battery agent_id=%s status=%s leads=%d "
                            "review=%s verified=%s cost_usd=%s error=%s",
                            agent_id,
                            battery.get("status"),
                            len(battery.get("leads") or []),
                            review_summary.get("status", "off"),
                            review_summary.get("verified"),
                            review_summary.get("cost_usd"),
                            review_summary.get("error", "-"),
                        )
                    except Exception:  # noqa: BLE001 - never change a settled decision
                        logger.exception("probe battery shadow unavailable")
            return decision
        except Exception as e:  # noqa: BLE001 - the loop must never die on one agent
            logger.exception("gate error for agent_id=%s", agent_id)
            return core_decision(
                ScreeningOutcome.RETRYABLE_INFRA,
                code="unexpected-infrastructure",
                summary="unexpected screening infrastructure failure",
                detail=f"screener error: {type(e).__name__}: {e}",
            )
        finally:
            if review_task is not None and not review_task.done():
                # The run is over without needing the review (build failure,
                # lease exhaustion, core reject): stop spending LLM tokens.
                review_task.cancel()
            if review_task is not None:
                # Drain so a failed review never surfaces as "exception was
                # never retrieved" noise after the decision is already made.
                with contextlib.suppress(BaseException):
                    await review_task
            teardown_started = loop.time()
            if used_local_docker:
                await self._teardown(
                    container,
                    build_tag,
                    gateway_container=gateway_container,
                    network=network,
                )
            shutil.rmtree(gateway_state_dir, ignore_errors=True)
            if tmp_path is not None:
                with contextlib.suppress(OSError):
                    os.unlink(tmp_path)
            logger.info(
                "screen timing agent_id=%s total_ms=%d teardown_ms=%d %s",
                agent_id,
                round((loop.time() - screen_started) * 1000),
                round((loop.time() - teardown_started) * 1000),
                _format_stage_timings(stage_history, end=teardown_started),
            )

    # --- lease budget -----------------------------------------------------

    async def _run_probe_battery(
        self,
        *,
        image_id: str,
        artifact_sha256: str,
        bench_version: int,
        budget: float,
        battery_budget: float | None = None,
        archive_path: str | None = None,
        review_timeout: float = 420.0,
        review_max_cost_usd: float = 1.0,
    ) -> dict[str, Any]:
        """Run the battery (and optional reviewer) in a killable subprocess.

        The child gets only what the docker CLI needs: no Platform, provider,
        or node credentials. With ``archive_path`` it also gets the path of the
        node-local Router key file for the report-only reviewer, and nothing
        else. It prints lead names, invariants and usage, never probe content.
        """
        review_key = self._config.probe_review_key_file if archive_path else None
        from ditto_screener.probe_review.gate_shadow import container_names

        token = secrets.token_hex(6)
        shared_root = os.environ.get("SCREENER_GATEWAY_STATE_ROOT")
        if shared_root:
            Path(shared_root).mkdir(mode=0o700, parents=True, exist_ok=True)
        root = tempfile.mkdtemp(prefix="ditto-probe-battery-", dir=shared_root)
        env = {
            key: value
            for key in ("PATH", "HOME", "LANG", "TMPDIR", "XDG_RUNTIME_DIR")
            if (value := os.environ.get(key))
        }
        env["PROBE_REVIEW_DOCKER_BIN"] = self._config.docker_bin
        if self._config.docker_host is not None:
            env["DOCKER_HOST"] = self._config.docker_host
        args = [
            "--image",
            image_id,
            "--root",
            root,
            "--artifact-sha256",
            artifact_sha256,
            "--bench-version",
            str(bench_version),
            "--token",
            token,
            "--deadline-seconds",
            f"{max(budget - 5.0, 1.0):.0f}",
        ]
        if review_key is not None and archive_path is not None:
            # TLS trust and egress proxy settings for the Router call only.
            for key in ("SSL_CERT_FILE", "HTTPS_PROXY", "HTTP_PROXY", "NO_PROXY"):
                if value := os.environ.get(key):
                    env[key] = value
            args += [
                "--archive",
                archive_path,
                "--review-key-file",
                review_key,
                "--review-base-url",
                self._config.probe_review_base_url,
                "--review-model",
                self._config.probe_review_model,
                "--review-max-cost-usd",
                f"{review_max_cost_usd}",
                "--review-timeout-seconds",
                f"{review_timeout:.0f}",
            ]
        started = time.monotonic()
        status = "error"
        summary: dict[str, Any] | None = None
        review: dict[str, Any] | None = None
        lines: list[bytes] = []
        try:
            proc = await asyncio.create_subprocess_exec(
                sys.executable,
                "-m",
                "ditto_screener.probe_review",
                "gate-battery",
                *args,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
                env=env,
                limit=65_536,
            )
            try:
                loop = asyncio.get_running_loop()
                overall = loop.time() + budget
                # The battery keeps its own cap: its line must arrive within
                # battery_budget, so a slow battery never spends the review's
                # allowance. A review killed at the overall budget keeps it.
                first = min(budget, battery_budget or budget)
                async with asyncio.timeout(first):
                    line = await proc.stdout.readline() if proc.stdout else b""
                if line:
                    lines.append(line)
                    async with asyncio.timeout_at(overall):
                        while proc.stdout is not None and len(lines) < 2:
                            line = await proc.stdout.readline()
                            if not line:
                                break
                            lines.append(line)
                        await proc.wait()
                else:
                    async with asyncio.timeout_at(overall):
                        await proc.wait()
            except asyncio.CancelledError:
                # A cancelled screen must not leave the battery or the Router
                # review running.
                with contextlib.suppress(ProcessLookupError):
                    proc.kill()
                with contextlib.suppress(Exception):
                    await proc.wait()
                raise
            except (TimeoutError, ValueError):
                status = "timeout"
                with contextlib.suppress(ProcessLookupError):
                    proc.kill()
                with contextlib.suppress(Exception):
                    await proc.wait()
            if proc.returncode not in (0, None):
                # The child's stderr is discarded (it can carry probe content),
                # so the exit code is the only failure signal kept.
                logger.warning(
                    "probe battery child exited rc=%s lines=%d",
                    proc.returncode,
                    len(lines),
                )
            for raw in lines:
                with contextlib.suppress(ValueError):
                    parsed = json.loads(raw)
                    if not isinstance(parsed, dict):
                        continue
                    if isinstance(parsed.get("review"), dict):
                        review = parsed["review"]
                    elif summary is None:
                        summary = parsed
        finally:
            network, gateway, harness = container_names(token)
            with contextlib.suppress(Exception):
                await self._run(
                    ["rm", "-f", harness, gateway], timeout=_PROBE_BATTERY_CLEANUP_S
                )
            with contextlib.suppress(Exception):
                await self._run(
                    ["network", "rm", network], timeout=_PROBE_BATTERY_CLEANUP_S
                )
            shutil.rmtree(root, ignore_errors=True)
        if summary is None:
            summary = {
                "status": status,
                "encoding": None,
                "seed_first": False,
                "items_run": 0,
                "probe_count": 0,
                "leads": [],
            }
        # The child reports its own battery time; fall back to the wall time.
        summary.setdefault(
            "battery_ms", min(int((time.monotonic() - started) * 1000), 3_600_000)
        )
        if review_key is not None:
            from ditto_screener.probe_review.gate_shadow import summarize_review

            # A killed or crashed reviewer still reports, without its output.
            # No battery line means the review phase was never reached.
            summary["review"] = review or summarize_review(
                None,
                status=(
                    "skipped"
                    if not lines
                    else "timeout"
                    if status == "timeout"
                    else "error"
                ),
            )
        return summary

    @staticmethod
    def _lease_remaining(deadline: Deadline) -> float | None:
        """Seconds of lease budget left, or ``None`` when no deadline is set."""
        if deadline is None:
            return None
        expires_at = (
            deadline.expires_at if isinstance(deadline, LeaseDeadline) else deadline
        )
        return expires_at - asyncio.get_running_loop().time()

    def _lease_exhausted(
        self,
        deadline: Deadline,
        stage: str,
        *,
        policy_version: int = SCREENING_POLICY_VERSION,
    ) -> ScreeningDecision | None:
        """A parked infrastructure decision when the lease cannot fit ``stage``."""
        remaining = self._lease_remaining(deadline)
        if remaining is not None and remaining <= _LEASE_MIN_STAGE_SECONDS:
            logger.warning(
                "screening lease budget exhausted before %s (%.1fs left); "
                "reporting infrastructure failure for manual retry",
                stage,
                remaining,
            )
            return make_core_decision(
                ScreeningOutcome.RETRYABLE_INFRA,
                code="lease-budget-exhausted",
                summary="screening lease budget exhausted before completion",
                detail=f"screener error: lease budget exhausted before {stage}",
                policy_version=policy_version,
            )
        return None

    # --- stages -----------------------------------------------------------

    @staticmethod
    def _open_image_archive(path: str) -> tarfile.TarFile:
        """Open a docker-save tar, gzipped or plain.

        Images stored before the export was gzipped are plain tars.
        """
        with open(path, "rb") as probe:
            gzipped = probe.read(2) == b"\x1f\x8b"
        if gzipped:
            return tarfile.open(path, mode="r:gz")
        return tarfile.open(path, mode="r:")

    @staticmethod
    def _gzip_image_archive(
        source_path: str, destination_path: str, *, deadline: Deadline
    ) -> None:
        """Compress an archive with fixed metadata, so equal tars stay equal."""
        with (
            open(source_path, "rb") as source,
            open(destination_path, "wb") as raw,
            gzip.GzipFile(
                filename="", mode="wb", compresslevel=1, fileobj=raw, mtime=0
            ) as compressed,
        ):
            while chunk := source.read(_IMAGE_HASH_CHUNK_BYTES):
                expires_at = (
                    deadline.expires_at
                    if isinstance(deadline, LeaseDeadline)
                    else deadline
                )
                if expires_at is not None and time.monotonic() >= expires_at:
                    raise _LeaseDeadlineError("lease expired during image compression")
                compressed.write(chunk)

    @staticmethod
    def _portable_image_archive(
        source_path: str,
        destination_path: str,
        *,
        deadline: Deadline,
    ) -> _PortableImageArchive:
        """Normalize Docker 29 output to the portable pre-OCI save contract.

        Docker 25+ writes an OCI-layout envelope even for a single-platform
        ``docker image save``. Validators that predate that producer change
        intentionally accept the classic Docker save contract instead: one
        config-digest identity, one manifest, and uncompressed ``layer.tar``
        members. Preserve the exact config and filesystem bytes that passed the
        screener while changing only that transport envelope.
        """

        def check_deadline() -> None:
            expires_at = (
                deadline.expires_at if isinstance(deadline, LeaseDeadline) else deadline
            )
            if expires_at is not None and time.monotonic() >= expires_at:
                raise _LeaseDeadlineError(
                    "lease expired during portable image normalization"
                )

        def safe_member_name(name: str) -> str:
            normalized = str(PurePosixPath(name))
            if (
                not name
                or name.startswith("/")
                or normalized != name
                or any(part in {"", ".", ".."} for part in PurePosixPath(name).parts)
            ):
                raise _ScreenedImageExportError(
                    "Docker image archive contains a non-canonical path"
                )
            return normalized

        def regular_member(
            members: Mapping[str, tarfile.TarInfo], name: str
        ) -> tarfile.TarInfo:
            member = members.get(safe_member_name(name))
            if member is None or not member.isfile():
                raise _ScreenedImageExportError(
                    f"Docker image archive is missing regular member {name!r}"
                )
            return member

        def layer_stream(archive: tarfile.TarFile, member: tarfile.TarInfo) -> BinaryIO:
            raw = archive.extractfile(member)
            if raw is None:
                raise _ScreenedImageExportError(
                    f"Docker image layer {member.name!r} is unreadable"
                )
            prefix = raw.read(2)
            raw.seek(0)
            if prefix == b"\x1f\x8b":
                return cast(BinaryIO, gzip.GzipFile(fileobj=raw, mode="rb"))
            return cast(BinaryIO, raw)

        def copy_info(name: str, size: int) -> tarfile.TarInfo:
            info = tarfile.TarInfo(name)
            info.size = size
            info.mode = 0o600
            info.uid = 0
            info.gid = 0
            info.mtime = 0
            return info

        try:
            with BuildGate._open_image_archive(source_path) as source:
                all_members = source.getmembers()
                if len(all_members) > 4096:
                    raise _ScreenedImageExportError(
                        "Docker image archive contains too many members"
                    )
                members: dict[str, tarfile.TarInfo] = {}
                for member in all_members:
                    name = safe_member_name(member.name)
                    if name in members:
                        raise _ScreenedImageExportError(
                            "Docker image archive contains a duplicate path"
                        )
                    members[name] = member

                manifest_member = regular_member(members, "manifest.json")
                if manifest_member.size <= 0 or manifest_member.size > 1 << 20:
                    raise _ScreenedImageExportError(
                        "Docker image manifest has an invalid size"
                    )
                manifest_file = source.extractfile(manifest_member)
                if manifest_file is None:
                    raise _ScreenedImageExportError(
                        "Docker image manifest is unreadable"
                    )
                try:
                    manifest = json.load(manifest_file)
                except (json.JSONDecodeError, UnicodeDecodeError) as error:
                    raise _ScreenedImageExportError(
                        "Docker image manifest is invalid JSON"
                    ) from error
                if not isinstance(manifest, list) or len(manifest) != 1:
                    raise _ScreenedImageExportError(
                        "Docker image archive must contain exactly one image"
                    )
                entry = manifest[0]
                if not isinstance(entry, dict):
                    raise _ScreenedImageExportError(
                        "Docker image manifest entry has an invalid shape"
                    )
                config_name = entry.get("Config")
                layer_names = entry.get("Layers")
                repo_tags = entry.get("RepoTags")
                if (
                    not isinstance(config_name, str)
                    or not isinstance(layer_names, list)
                    or not all(isinstance(name, str) for name in layer_names)
                    or len(layer_names) > 256
                    # The remote builders tag their one output with the
                    # attempt-scoped destination.  This normalizer does not
                    # preserve that mutable name: identity remains bound to
                    # the verified config and layer bytes below, and the
                    # portable archive it emits is always untagged.
                    or not (
                        repo_tags is None
                        or (
                            isinstance(repo_tags, list)
                            and len(repo_tags) <= 1
                            and all(
                                isinstance(tag, str) and 0 < len(tag) <= 512
                                for tag in repo_tags
                            )
                        )
                    )
                ):
                    raise _ScreenedImageExportError(
                        "Docker image manifest entry has an invalid shape"
                    )

                config_member = regular_member(members, config_name)
                if config_member.size <= 0 or config_member.size > 4 << 20:
                    raise _ScreenedImageExportError(
                        "Docker image config has an invalid size"
                    )
                config_file = source.extractfile(config_member)
                if config_file is None:
                    raise _ScreenedImageExportError("Docker image config is unreadable")
                config_bytes = config_file.read(config_member.size + 1)
                if len(config_bytes) != config_member.size:
                    raise _ScreenedImageExportError("Docker image config is truncated")
                try:
                    config = json.loads(config_bytes)
                    diff_ids = config["rootfs"]["diff_ids"]
                except (json.JSONDecodeError, KeyError, TypeError) as error:
                    raise _ScreenedImageExportError(
                        "Docker image config has an invalid rootfs"
                    ) from error
                if (
                    not isinstance(diff_ids, list)
                    or len(diff_ids) != len(layer_names)
                    or not all(
                        isinstance(digest, str)
                        and re.fullmatch(r"sha256:[0-9a-f]{64}", digest)
                        for digest in diff_ids
                    )
                ):
                    raise _ScreenedImageExportError(
                        "Docker image layer identities do not match the manifest"
                    )

                portable_layers: list[tuple[str, tarfile.TarInfo, int]] = []
                chain_id: str | None = None
                projected_size = 10240
                for layer_name, diff_id in zip(layer_names, diff_ids, strict=True):
                    check_deadline()
                    member = regular_member(members, layer_name)
                    digest = hashlib.sha256()
                    expanded_size = 0
                    stream = layer_stream(source, member)
                    try:
                        while chunk := stream.read(_IMAGE_HASH_CHUNK_BYTES):
                            check_deadline()
                            digest.update(chunk)
                            expanded_size += len(chunk)
                            if expanded_size > _MAX_SCREENED_IMAGE_BYTES:
                                raise _ScreenedImageTooLargeError(
                                    "screened image archive expands beyond the size cap"
                                )
                    except (gzip.BadGzipFile, EOFError, OSError) as error:
                        raise _ScreenedImageExportError(
                            f"Docker image layer {layer_name!r} is not readable"
                        ) from error
                    finally:
                        stream.close()
                    if "sha256:" + digest.hexdigest() != diff_id:
                        raise _ScreenedImageExportError(
                            "Docker image layer bytes do not match the config digest"
                        )
                    if chain_id is None:
                        chain_id = diff_id
                    else:
                        chain_id = (
                            "sha256:"
                            + hashlib.sha256(
                                f"{chain_id} {diff_id}".encode()
                            ).hexdigest()
                        )
                    portable_name = chain_id.removeprefix("sha256:") + "/layer.tar"
                    portable_layers.append((portable_name, member, expanded_size))
                    projected_size += 512 + ((expanded_size + 511) // 512) * 512

                config_hex = hashlib.sha256(config_bytes).hexdigest()
                portable_manifest = json.dumps(
                    [
                        {
                            "Config": f"{config_hex}.json",
                            "RepoTags": None,
                            "Layers": [name for name, _, _ in portable_layers],
                        }
                    ],
                    separators=(",", ":"),
                ).encode()
                projected_size += 1024
                projected_size += 512 + ((len(config_bytes) + 511) // 512) * 512
                projected_size += 512 + ((len(portable_manifest) + 511) // 512) * 512
                if projected_size > _MAX_SCREENED_IMAGE_BYTES:
                    raise _ScreenedImageTooLargeError(
                        "portable screened image archive exceeds the size cap"
                    )

                with tarfile.open(destination_path, mode="w:") as destination:
                    destination.addfile(
                        copy_info("manifest.json", len(portable_manifest)),
                        io.BytesIO(portable_manifest),
                    )
                    destination.addfile(
                        copy_info(f"{config_hex}.json", len(config_bytes)),
                        io.BytesIO(config_bytes),
                    )
                    for portable_name, member, expanded_size in portable_layers:
                        check_deadline()
                        stream = layer_stream(source, member)
                        try:
                            destination.addfile(
                                copy_info(portable_name, expanded_size), stream
                            )
                        except (gzip.BadGzipFile, EOFError, OSError) as error:
                            raise _ScreenedImageExportError(
                                f"Docker image layer {member.name!r} is not readable"
                            ) from error
                        finally:
                            stream.close()
        except (tarfile.TarError, gzip.BadGzipFile, EOFError, zlib.error) as error:
            raise _ScreenedImageExportError(
                "Docker image save output is not a readable tar archive"
            ) from error

        return _PortableImageArchive(
            path=destination_path,
            image_id=f"sha256:{config_hex}",
        )

    async def _export_image(
        self,
        image_id: str,
        *,
        image_ref: str,
        deadline: Deadline,
    ) -> BuiltImageArtifact:
        """Export the exact screened image before teardown and hash its bytes."""
        if not re.fullmatch(r"sha256:[0-9a-f]{64}", image_id):
            raise _ScreenedImageExportError("Docker returned an invalid image id")
        path: str | None = None
        portable_path: str | None = None
        try:
            inspect_timeout = self._lease_timeout(deadline, 30.0, "image inspection")
            code, raw_size = await self._run(
                ["image", "inspect", "--format", "{{.Size}}", image_id],
                timeout=inspect_timeout,
            )
            if code != 0:
                raise _ScreenedImageExportError(
                    f"docker image inspect failed: {_log_tail(raw_size)}"
                )
            try:
                image_size = int(raw_size.strip())
            except ValueError as error:
                raise _ScreenedImageExportError(
                    "docker returned an invalid image size"
                ) from error
            if image_size > _MAX_SCREENED_IMAGE_BYTES:
                raise _ScreenedImageTooLargeError(
                    f"screened image exceeds {_MAX_SCREENED_IMAGE_BYTES} byte cap"
                )

            fd, path = tempfile.mkstemp(prefix="ditto-screened-image-", suffix=".tar")
            os.close(fd)
            free_bytes = shutil.disk_usage(Path(path).parent).free
            required_bytes = image_size * 2 + _IMAGE_EXPORT_DISK_RESERVE_BYTES
            if free_bytes < required_bytes:
                raise _ScreenedImageExportError(
                    "insufficient temporary disk for screened image export "
                    f"(need {required_bytes} bytes, have {free_bytes})"
                )
            # The 600s cap is fixed. The lease is re-read while ``docker save``
            # runs, so heartbeat renewals extend it past the stage-start budget.
            self._lease_timeout(deadline, _IMAGE_EXPORT_TIMEOUT_SECONDS, "image export")
            code, output = await self._run(
                ["image", "save", "--output", path, image_id],
                timeout=_IMAGE_EXPORT_TIMEOUT_SECONDS,
                deadline=deadline,
            )
            lease_remaining = self._lease_remaining(deadline)
            if code == 124 and (
                output.startswith("[lease expired after")
                or (lease_remaining is not None and lease_remaining <= 0)
            ):
                raise _LeaseDeadlineError(f"lease expired during image export {output}")
            if code != 0:
                raise _ScreenedImageExportError(
                    f"docker image export failed: {_log_tail(output)}"
                )
            fd, portable_path = tempfile.mkstemp(
                prefix="ditto-portable-image-", suffix=".tar"
            )
            os.close(fd)
            portable = await asyncio.to_thread(
                self._portable_image_archive,
                path,
                portable_path,
                deadline=deadline,
            )
            # The cap is on the uncompressed archive, which every loader inflates.
            if os.path.getsize(portable.path) > _MAX_SCREENED_IMAGE_BYTES:
                raise _ScreenedImageTooLargeError(
                    "screened image archive exceeds "
                    f"{_MAX_SCREENED_IMAGE_BYTES} byte cap"
                )
            # Reuse the docker-save file for the compressed copy.
            await asyncio.to_thread(
                self._gzip_image_archive, portable.path, path, deadline=deadline
            )
            os.unlink(portable.path)
            portable_path = None
            size_bytes = os.path.getsize(path)
            sha256 = await self._hash_image_archive(path, deadline=deadline)
            return BuiltImageArtifact(
                path=path,
                sha256=sha256,
                size_bytes=size_bytes,
                image_id=portable.image_id,
                image_ref=image_ref,
            )
        except BaseException:
            if path is not None:
                with contextlib.suppress(OSError):
                    os.unlink(path)
            if portable_path is not None:
                with contextlib.suppress(OSError):
                    os.unlink(portable_path)
            raise

    def _lease_timeout(self, deadline: Deadline, cap: float, stage: str) -> float:
        """Clamp one operation to remaining lease time without post-expiry grace."""
        remaining = self._lease_remaining(deadline)
        if remaining is None:
            return cap
        if remaining <= 0:
            raise _LeaseDeadlineError(f"lease expired before {stage}")
        return min(cap, remaining)

    async def _hash_image_archive(self, path: str, *, deadline: Deadline) -> str:
        """Hash the archive incrementally while enforcing the lease deadline."""
        digest = hashlib.sha256()
        with open(path, "rb") as handle:
            while True:
                timeout = self._lease_timeout(deadline, 30.0, "image hashing")
                try:
                    chunk = await asyncio.wait_for(
                        asyncio.to_thread(handle.read, _IMAGE_HASH_CHUNK_BYTES),
                        timeout=timeout,
                    )
                except TimeoutError as error:
                    raise _LeaseDeadlineError(
                        "lease expired during image hashing"
                    ) from error
                if not chunk:
                    break
                digest.update(chunk)
        return digest.hexdigest()

    async def _download_verified(
        self, url: str, expected_sha256: str
    ) -> tuple[str | None, str]:
        """Stream the tarball to a temp file, size-bounded + sha256-checked.

        Returns ``(path, "")`` on success or ``(None, reason)`` on a cap breach,
        digest mismatch, or transport error.
        """
        cap = self._config.max_tarball_bytes
        hasher = hashlib.sha256()
        total = 0
        fd, path = tempfile.mkstemp(prefix="ditto-screen-", suffix=".tar.gz")
        keep_path = False
        try:
            with os.fdopen(fd, "wb") as fh:
                async with self._client.stream("GET", url) as resp:
                    if resp.status_code != 200:
                        return None, f"artifact download HTTP {resp.status_code}"
                    async for chunk in resp.aiter_bytes():
                        total += len(chunk)
                        if total > cap:
                            return None, f"tarball exceeds {cap} byte cap"
                        hasher.update(chunk)
                        fh.write(chunk)
            digest = hasher.hexdigest()
            if digest != expected_sha256.lower():
                return None, f"sha256 mismatch (got {digest[:12]}…)"
            keep_path = True
            return path, ""
        except httpx.HTTPError as e:
            return None, f"artifact download failed: {e}"
        finally:
            if not keep_path:
                with contextlib.suppress(OSError):
                    os.unlink(path)

    def _image_binding_advisory(self, tar_path: str) -> str | None:
        """Run the advisory image/crate binding heuristic over the Dockerfile."""
        try:
            with tarfile.open(tar_path, mode="r:gz") as tar:
                for name in ("Dockerfile", "./Dockerfile"):
                    try:
                        member = tar.getmember(name)
                    except KeyError:
                        continue
                    extracted = tar.extractfile(member)
                    if extracted is None:
                        return None
                    text = extracted.read(1024 * 1024).decode("utf-8", "replace")
                    return image_binding_advisory(text)
        except (tarfile.TarError, OSError):
            return None
        return None

    def _contract_error(self, tar_path: str) -> str | None:
        """Validate the archive and container contract without extracting it."""
        try:
            with tarfile.open(tar_path, mode="r:gz") as tar:
                members: dict[str, tarfile.TarInfo] = {}
                unpacked = 0
                for member_count, member in enumerate(tar, start=1):
                    if member_count > _MAX_ARCHIVE_MEMBERS:
                        return _contract_diagnostic(
                            "SCR-ARCHIVE-005",
                            "archive contains too many members",
                            "remove generated directories and package only the harness",
                        )
                    name = member.name.removeprefix("./")
                    if not name and member.isdir():
                        continue
                    path = PurePosixPath(name)
                    if (
                        not name
                        or name.startswith("/")
                        or "\\" in name
                        or (path.parts and path.parts[0].endswith(":"))
                        or ".." in path.parts
                    ):
                        return _contract_diagnostic(
                            "SCR-ARCHIVE-001",
                            "archive contains an unsafe path",
                            "remove absolute paths, parent traversals, backslashes, "
                            "and drive-prefixed entries",
                        )
                    if str(path) != name:
                        return _contract_diagnostic(
                            "SCR-ARCHIVE-001",
                            "archive contains a non-canonical path",
                            "remove redundant path separators and dot components",
                        )
                    if name in members:
                        return _contract_diagnostic(
                            "SCR-ARCHIVE-002",
                            "archive contains a duplicate path",
                            "package each path exactly once",
                        )
                    if not (member.isfile() or member.isdir()):
                        return _contract_diagnostic(
                            "SCR-ARCHIVE-003",
                            "archive contains a link or special file",
                            "package only regular files and directories",
                        )
                    unpacked += member.size
                    if unpacked > _MAX_UNPACKED_BYTES:
                        return _contract_diagnostic(
                            "SCR-ARCHIVE-004",
                            "archive expands beyond the safety limit",
                            "remove generated assets and build output before packaging",
                        )
                    members[name] = member

                if "Dockerfile" not in members or not members["Dockerfile"].isfile():
                    return _contract_diagnostic(
                        "SCR-CONTRACT-001",
                        "Dockerfile is missing from the archive root",
                        "package the harness contents so Dockerfile is at the "
                        "top level",
                    )
                dockerfile_file = tar.extractfile(members["Dockerfile"])
                if dockerfile_file is None:
                    return _contract_diagnostic(
                        "SCR-CONTRACT-002",
                        "Dockerfile could not be read",
                        "recreate the archive from readable regular files",
                    )
                try:
                    dockerfile_text = dockerfile_file.read().decode("utf-8")
                except UnicodeDecodeError:
                    return _contract_diagnostic(
                        "SCR-CONTRACT-003",
                        "Dockerfile is not valid UTF-8 text",
                        "commit a readable UTF-8 Dockerfile that builds the harness",
                    )
                for instruction, remainder in _dockerfile_instructions(dockerfile_text):
                    lowered = remainder.casefold()
                    if instruction == "RUN" and (
                        "--security=insecure" in lowered or "--network=host" in lowered
                    ):
                        return _contract_diagnostic(
                            "SCR-CONTRACT-004",
                            "Dockerfile requests an insecure build entitlement",
                            "remove RUN --security=insecure and RUN --network=host",
                        )
                # Image/source binding is a text heuristic, so it is applied as
                # advisory quarantine evidence after policy evaluation (see
                # _image_binding_advisory), never as a contract rejection.
                return None
        except (tarfile.TarError, OSError) as e:
            logger.warning("could not read tar %s: %s", tar_path, e)
            return _contract_diagnostic(
                "SCR-ARCHIVE-006",
                "archive is not a readable gzip-compressed tar",
                "recreate it as a .tar.gz archive and retry",
            )

    def _source_metadata(self, tar_path: str) -> tuple[str, tuple[str, ...]]:
        """Return a canonical content digest and bounded normalized path list."""
        digest = hashlib.sha256()
        paths: list[str] = []
        with tarfile.open(tar_path, mode="r:gz") as tar:
            members = sorted(
                (member for member in tar.getmembers() if member.isfile()),
                key=lambda member: member.name.removeprefix("./"),
            )
            for member in members:
                name = member.name.removeprefix("./")
                digest.update(name.encode("utf-8"))
                digest.update(b"\0")
                digest.update(str(member.size).encode("ascii"))
                digest.update(b"\0")
                extracted = tar.extractfile(member)
                if extracted is None:
                    raise ValueError(f"archive member {name!r} is unreadable")
                while chunk := extracted.read(64 * 1024):
                    digest.update(chunk)
                digest.update(b"\0")
                if len(paths) < 256:
                    paths.append(name)
        return digest.hexdigest(), tuple(paths)

    # Bounded readiness retry when rootless Docker is waking up or restarting
    # after a claim is already held. A reachable daemon returning valid JSON
    # without ``rootless`` is a misconfigured socket and fails closed at once.
    _EXECUTOR_VERIFY_MAX_ATTEMPTS = 5
    _EXECUTOR_VERIFY_BASE_BACKOFF_SECONDS = 1.0
    _EXECUTOR_VERIFY_MAX_BACKOFF_SECONDS = 8.0
    _EXECUTOR_VERIFY_PROBE_TIMEOUT_SECONDS = 15.0
    _EXECUTOR_VERIFY_LEASE_EXHAUSTED = object()

    async def _ensure_executor_ready(
        self,
        *,
        deadline: Deadline = None,
        policy_version: int = SCREENING_POLICY_VERSION,
    ) -> ScreeningDecision | None:
        """Verify rootless isolation, routing lease exhaustion to operator retry.

        Only genuine Docker isolation failures emit
        ``EXECUTOR_ISOLATION_UNAVAILABLE`` (``FLEET_INFRA``). Running out of
        lease budget before or during readiness retries routes through
        ``lease-budget-exhausted`` (``OPERATOR_RETRY``) so an exhausted lease
        never enters automatic fleet retries or marks a healthy worker unready.
        """
        result = await self._verify_executor(deadline=deadline)
        if result is None:
            return None
        if result is self._EXECUTOR_VERIFY_LEASE_EXHAUSTED:
            exhausted = self._lease_exhausted(
                deadline, "executor verification", policy_version=policy_version
            )
            if exhausted is not None:
                return exhausted
            return make_core_decision(
                ScreeningOutcome.RETRYABLE_INFRA,
                code="lease-budget-exhausted",
                summary="screening lease budget exhausted before completion",
                detail=(
                    "screener error: lease budget exhausted during "
                    "executor verification"
                ),
                policy_version=policy_version,
            )
        assert isinstance(result, str)
        return make_core_decision(
            ScreeningOutcome.RETRYABLE_INFRA,
            code=EXECUTOR_ISOLATION_UNAVAILABLE,
            summary="screener executor isolation is unavailable",
            detail=f"screener error: {result}",
            policy_version=policy_version,
        )

    async def _verify_executor(
        self, *, deadline: Deadline = None
    ) -> str | object | None:
        """Wait with bounded backoff for a waking rootless daemon; fail closed."""
        if not self._config.require_rootless_docker or self._executor_verified:
            return None
        last_error = "rootless Docker readiness probe did not run"
        attempts = 0
        for attempt in range(1, self._EXECUTOR_VERIFY_MAX_ATTEMPTS + 1):
            remaining = self._lease_remaining(deadline)
            if remaining is not None and remaining <= _LEASE_MIN_STAGE_SECONDS:
                return self._EXECUTOR_VERIFY_LEASE_EXHAUSTED
            probe_timeout = self._EXECUTOR_VERIFY_PROBE_TIMEOUT_SECONDS
            if remaining is not None:
                probe_timeout = min(probe_timeout, max(1.0, remaining))
            attempts = attempt
            code, output = await self._run(
                ["info", "--format", "{{json .SecurityOptions}}"],
                timeout=probe_timeout,
                deadline=deadline,
            )
            if code == 124 and output.startswith("[lease expired after"):
                return self._EXECUTOR_VERIFY_LEASE_EXHAUSTED
            if code != 0:
                last_error = (
                    f"could not inspect Docker security options: {_log_tail(output)}"
                )
            else:
                try:
                    options = json.loads(output)
                except json.JSONDecodeError:
                    last_error = "Docker returned invalid security options"
                else:
                    if not isinstance(options, list):
                        last_error = "Docker returned invalid security options"
                    elif any(
                        isinstance(option, str) and "rootless" in option.casefold()
                        for option in options
                    ):
                        self._executor_verified = True
                        return None
                    else:
                        return "Docker endpoint is not rootless"
            if attempt < self._EXECUTOR_VERIFY_MAX_ATTEMPTS:
                delay = min(
                    self._EXECUTOR_VERIFY_MAX_BACKOFF_SECONDS,
                    self._EXECUTOR_VERIFY_BASE_BACKOFF_SECONDS * (2 ** (attempt - 1)),
                )
                remaining_after = self._lease_remaining(deadline)
                if remaining_after is not None:
                    usable = remaining_after - _LEASE_MIN_STAGE_SECONDS
                    if usable <= 0:
                        return self._EXECUTOR_VERIFY_LEASE_EXHAUSTED
                    delay = min(delay, usable)
                logger.warning(
                    "rootless Docker isolation unavailable (attempt %d/%d); "
                    "retrying in %.1fs: %s",
                    attempt,
                    self._EXECUTOR_VERIFY_MAX_ATTEMPTS,
                    delay,
                    last_error,
                )
                await asyncio.sleep(delay)
        return (
            f"rootless Docker isolation remained unavailable after "
            f"{attempts} attempts: {last_error}"
        )

    async def _build(
        self,
        tar_path: str,
        tag: str,
        *,
        timeout: float | None = None,
        deadline: Deadline = None,
    ) -> tuple[bool, str, str | None]:
        """``docker build`` from the tarball-on-stdin; returns (ok, log_tail).

        ``timeout`` is the absolute build cap. A live ``deadline`` separately
        bounds the build while allowing heartbeat renewals to extend its lease.
        """
        fd, iid_path = tempfile.mkstemp(prefix="ditto-screen-iid-")
        os.close(fd)
        os.unlink(iid_path)
        args = [
            # Debian 12's Docker CLI does not delegate `docker build` to
            # Buildx, even when the plugin is installed. Select it explicitly
            # so --load and the other BuildKit options work on both hosts.
            "buildx",
            "build",
            # The screener immediately inspects, runs, and exports this image
            # through the local daemon. Buildx can otherwise leave a successful
            # result only in its cache while still writing an iidfile, making
            # the post-build image inspect fail after an expensive compile.
            "--load",
            "--iidfile",
            iid_path,
            "--network",
            # BuildKit accepts only default, none, and host here. The default
            # sandbox keeps dependency downloads working; the dedicated
            # rootless daemon and host egress guard provide the trust boundary.
            "default",
            "--pull=false",
            "--provenance=false",
            "--sbom=false",
            "--memory",
            self._config.image_build_memory,
            "--memory-swap",
            self._config.image_build_memory,
            "--cpu-period",
            "100000",
            "--cpu-quota",
            "200000",
            "--shm-size",
            "64m",
            "--ulimit",
            "nofile=1024:1024",
            "-t",
            tag,
            "-f",
            "Dockerfile",
        ]
        env = dict(os.environ)
        env["DOCKER_BUILDKIT"] = "1"
        # No build-time credential is mounted. The build context (a
        # submission-controlled Dockerfile) runs with network access, so any
        # secret exposed here — a BuildKit secret, or the GCE metadata SA token
        # reachable at 169.254.169.254 — is exfiltratable by a hostile RUN step.
        # The only former consumer, the private ``ditto-harness`` dep, is now
        # public and fetches over anonymous HTTPS, so the ``gh_token`` mount was
        # removed. Metadata access is additionally blocked at the host firewall
        # (see the IMDS guard in scripts/bootstrap-screener.sh) as defense in
        # depth for the shared runtime SA.
        args.append("-")  # build context comes from stdin
        if timeout is None:
            timeout = self._config.build_timeout_seconds
        try:
            with _normalized_build_context(tar_path) as stdin_f:
                code, out = await self._run(
                    args, stdin=stdin_f, timeout=timeout, env=env, deadline=deadline
                )
            if code == 0:
                try:
                    build_result_id = Path(iid_path).read_text().strip()
                except OSError as error:
                    return False, f"Docker did not write iidfile: {error}", None
                if not re.fullmatch(r"sha256:[0-9a-f]{64}", build_result_id):
                    return False, "Docker wrote an invalid image id", None
                # Buildx's iidfile identifies the immutable build result, but
                # that digest is not guaranteed to be an image ID accepted by
                # the local daemon even when ``--load`` succeeds. Resolve the
                # daemon-owned ID from this attempt's unique tag, then pin all
                # runtime and export operations to that immutable local ID.
                inspect_code, image_id = await self._run(
                    ["image", "inspect", "--format", "{{.Id}}", tag],
                    timeout=min(timeout, 30.0),
                )
                image_id = image_id.strip()
                if inspect_code != 0:
                    return (
                        False,
                        f"docker image inspect failed: {_log_tail(image_id)}",
                        None,
                    )
                if not re.fullmatch(r"sha256:[0-9a-f]{64}", image_id):
                    return False, "docker image inspect returned invalid image id", None
                policy_ok, policy_detail = await self._inspect_image_policy(
                    image_id, timeout=min(timeout, 30.0)
                )
                if not policy_ok:
                    return False, policy_detail, None
                return True, "", image_id
        finally:
            with contextlib.suppress(OSError):
                os.unlink(iid_path)
        if code == 124 and out.startswith(("[lease expired after", "[timeout after")):
            return False, out, None
        if code < 0:
            signal_name = signal.Signals(-code).name
            return (
                False,
                (f"docker command exited with signal {signal_name}: {_log_tail(out)}"),
                None,
            )
        if code in {137, 143}:
            return (
                False,
                (f"docker command exited after signal ({code}): {_log_tail(out)}"),
                None,
            )
        return False, f"Docker build failed: {_log_tail(out)}", None

    async def _build_cathedral(
        self,
        tar_path: str,
        *,
        agent_id: object,
        attempt_id: object,
        build_tag: str,
        timeout: float,
        deadline: Deadline,
    ) -> tuple[bool, str, str | None]:
        """Build in a Cathedral sealed room; same triple as :meth:`_build`.

        ``timeout`` is Ditto's own build limit. Failures map like a local
        build's: a Dockerfile failure, Ditto's time limit (when the room could
        honour it in full) and declared volumes are the miner's; every
        Cathedral-side failure is infrastructure.
        """
        config = self._config
        assert config.cathedral_api_key_file is not None
        builder = CathedralBuilder(
            CathedralBuildSettings(
                api_url=config.cathedral_api_url,
                api_key_file=config.cathedral_api_key_file,
                team_id=config.cathedral_team_id,
                template=config.cathedral_template,
                builder_image=config.cathedral_builder_image,
                builder_digest=config.cathedral_builder_digest,
                memory=config.cathedral_build_memory,
                max_spend_usd=config.cathedral_max_spend_usd,
                receipt_dir=config.cathedral_receipt_dir,
                tenancy=config.cathedral_tenancy,
                dedicated_hotel=config.cathedral_dedicated_hotel,
                disk_gib=config.cathedral_disk_gib,
            ),
            client=self._cathedral_client,
            rooms=self._cathedral_rooms,
        )

        def infra(detail: str) -> tuple[bool, str, str | None]:
            return False, CATHEDRAL_INFRA_PREFIX + detail, None

        archive_path: str | None = None
        portable_path: str | None = None
        try:
            built = await builder.build(
                tar_path,
                agent_id=agent_id,
                attempt_id=attempt_id,
                timeout=timeout,
                max_archive_bytes=_MAX_SCREENED_IMAGE_BYTES,
                disk_reserve_bytes=_IMAGE_EXPORT_DISK_RESERVE_BYTES,
                lease_remaining=lambda: self._lease_remaining(deadline),
            )
            archive_path = built.archive_path
            # Docker 25+ saves an OCI layout; normalize to the portable
            # contract the config check and the loader expect.
            fd, portable_path = tempfile.mkstemp(
                prefix="ditto-portable-image-", suffix=".tar"
            )
            os.close(fd)
            try:
                portable = await asyncio.to_thread(
                    self._portable_image_archive,
                    archive_path,
                    portable_path,
                    deadline=deadline,
                )
            except _LeaseDeadlineError as error:
                return False, f"[lease expired after build: {error}]", None
            except _ScreenedImageTooLargeError as error:
                return False, _IMAGE_TOO_LARGE_PREFIX + str(error), None
            except _ScreenedImageExportError as error:
                return infra(f"image archive is not usable: {error}")
            if portable.image_id != built.image_id or not await asyncio.to_thread(
                self._replay_image_config_matches, portable.path, built.image_id
            ):
                return infra("image archive config differs from the reported image ID")
            loaded, detail, image_id = await self._load_remote_image(
                portable.path,
                built.image_id,
                timeout=min(timeout, 120.0),
                tag_as=build_tag,
            )
            if not loaded:
                if detail.startswith(
                    (_VOLUMES_DETAIL_PREFIX, _NONROOT_USER_DETAIL_PREFIX)
                ):
                    # The miner's image, same reject as a local build.
                    return False, detail, None
                return infra(detail)
            if image_id != built.image_id:
                return infra("loaded image ID differs from the reported image ID")
            return True, "", image_id
        except CathedralBuildRejected as rejected:
            return False, f"Docker build failed: {_log_tail(rejected.stdout)}", None
        except CathedralImageTooLarge as too_large:
            return False, _IMAGE_TOO_LARGE_PREFIX + str(too_large), None
        except CathedralBuildTimedOut as timed_out:
            return (
                False,
                f"[timeout after {timed_out.limit}s] sealed build exceeded the "
                "build time limit",
                None,
            )
        except CathedralLeaseExpired as lapsed:
            return (
                False,
                f"[lease expired after {lapsed.elapsed:g}s] sealed build did not "
                "finish before the lease ended",
                None,
            )
        except CathedralInfrastructureError as error:
            return infra(str(error))
        except OSError as error:
            return infra(f"local filesystem error ({type(error).__name__})")
        finally:
            for leftover in (archive_path, portable_path):
                if leftover is not None:
                    with contextlib.suppress(OSError):
                        os.unlink(leftover)

    async def _load_remote_image(
        self,
        path: str,
        tag: str,
        *,
        timeout: float,
        tag_as: str | None = None,
    ) -> tuple[bool, str, str | None]:
        """Import a Platform-verified Kaniko archive into the local daemon.

        ``tag_as`` tags the loaded image right away, so teardown's ``rmi`` of
        that tag removes it on every later path (including the VOLUME reject).
        """
        code, output = await self._run(
            ["image", "load", "--input", path], timeout=timeout
        )
        if code != 0:
            return False, f"docker image load failed: {_log_tail(output)}", None
        inspect_code, image_id = await self._run(
            ["image", "inspect", "--format", "{{.Id}}", tag],
            timeout=min(timeout, 30.0),
        )
        image_id = image_id.strip()
        if inspect_code != 0 or not re.fullmatch(r"sha256:[0-9a-f]{64}", image_id):
            return False, "docker image inspect failed after remote load", None
        if tag_as is not None:
            tag_code, tag_output = await self._run(
                ["image", "tag", image_id, tag_as], timeout=30.0
            )
            if tag_code != 0:
                return False, f"docker image tag failed: {_log_tail(tag_output)}", None
        policy_ok, policy_detail = await self._inspect_image_policy(
            image_id,
            timeout=min(timeout, 30.0),
            error_suffix=" after remote load",
        )
        if not policy_ok:
            return False, policy_detail, None
        return True, "", image_id

    async def _inspect_image_policy(
        self,
        image_id: str,
        *,
        timeout: float,
        error_suffix: str = "",
    ) -> tuple[bool, str]:
        """Verify built/loaded image metadata satisfies admission policy."""
        inspect_code, volumes = await self._run(
            [
                "image",
                "inspect",
                "--format",
                "{{if .Config.Volumes}}declared{{end}}",
                image_id,
            ],
            timeout=timeout,
        )
        if inspect_code != 0:
            if error_suffix:
                return False, f"docker image inspect failed{error_suffix}"
            return False, f"docker image inspect failed: {_log_tail(volumes)}"
        if volumes.strip() == "declared":
            return (
                False,
                _VOLUMES_DETAIL_PREFIX + "; harness images must use only "
                "the validator-owned bounded /tmp tmpfs",
            )
        if volumes.strip():
            return False, "docker image inspect returned invalid output"

        user_code, user_out = await self._run(
            [
                "image",
                "inspect",
                "--format",
                "{{.Config.User}}",
                image_id,
            ],
            timeout=timeout,
        )
        if user_code != 0:
            if error_suffix:
                return False, f"docker image inspect failed{error_suffix}"
            return False, f"docker image inspect failed: {_log_tail(user_out)}"
        user_error = _validate_image_user_config(user_out)
        if user_error is not None:
            return False, user_error
        return True, ""

    @staticmethod
    def _replay_image_config_matches(path: str, expected_image_id: str) -> bool:
        """Bind the downloaded portable tar to its Platform-pinned config ID."""
        try:
            with BuildGate._open_image_archive(path) as archive:
                manifest = archive.getmember("manifest.json")
                if not manifest.isfile() or not 0 < manifest.size <= 1 << 20:
                    return False
                manifest_file = archive.extractfile(manifest)
                if manifest_file is None:
                    return False
                entries = json.load(manifest_file)
                if not isinstance(entries, list) or len(entries) != 1:
                    return False
                config_name = entries[0].get("Config")
                if not isinstance(config_name, str) or not re.fullmatch(
                    r"[0-9a-f]{64}\.json", config_name
                ):
                    return False
                config = archive.getmember(config_name)
                if not config.isfile() or not 0 < config.size <= 4 << 20:
                    return False
                config_file = archive.extractfile(config)
                if config_file is None:
                    return False
                config_bytes = config_file.read(config.size + 1)
                digest = hashlib.sha256(config_bytes).hexdigest()
                return (
                    len(config_bytes) == config.size
                    and config_name == f"{digest}.json"
                    and expected_image_id == f"sha256:{digest}"
                )
        except (
            KeyError,
            OSError,
            EOFError,
            zlib.error,
            tarfile.TarError,
            ValueError,
            TypeError,
        ):
            return False

    async def _run_and_probe(
        self,
        tag: str,
        container: str,
        *,
        gateway_container: str,
        network: str,
        gateway_state_dir: str,
        bench_version: int,
        progress: Callable[[ScreenerProgressStage], None] | None = None,
    ) -> tuple[_StageResult, _AuditRuntime | None]:
        """Run the image and await health against the isolated fake gateway."""
        # High-entropy, opaque tokens with no ``ditto``/``fake``/``screening``
        # marker: the first is the per-container nonce the gateway returns, the
        # second is the answer it returns only once the nonce is fed back on a
        # second round-trip (the gateway-encoded correctness oracle).
        response_text = secrets.token_hex(16)
        oracle_answer = secrets.token_hex(16)
        tool_route = secrets.token_urlsafe(18)
        tool_key = secrets.token_bytes(32)
        started, detail = await self._start_fake_gateway(
            gateway_container=gateway_container,
            network=network,
            response_text=response_text,
            oracle_answer=oracle_answer,
            state_dir=gateway_state_dir,
            tool_route=tool_route,
            tool_key=tool_key,
        )
        if not started:
            return _StageResult(False, detail, retryable=True), None

        self._sidecar_auth_tokens[gateway_container] = secrets.token_hex(32)
        serve_result = await self._start_harness(
            tag,
            container,
            gateway_container=gateway_container,
            network=network,
            gateway_state_dir=gateway_state_dir,
            provider=_PRIMARY_HARNESS_PROVIDER,
            progress=progress,
        )
        if not serve_result.passed:
            return serve_result, None

        harness_base = f"http://{_HARNESS_ALIAS}:{self._config.container_port}"
        # The harness contract does not end at /health: the scored run opens
        # with a seeding wave. One bounded probe proves the image can ingest,
        # so an image that cannot persist state fails here with an actionable
        # reason instead of on every validator's first wave.
        seed_probe: _SeedProbe | None = None
        if self._config.seed_probe_mode != "off":
            seed_probe = await self._probe_seed(
                harness_base,
                probe_container=gateway_container,
                harness_container=container,
                timeout=min(
                    self._config.seed_probe_timeout_seconds,
                    self._config.run_timeout_seconds,
                ),
            )
            usage = await self._sandbox_usage(container)
            if usage.known:
                seed_probe = replace(seed_probe, usage=usage)
            if not seed_probe.passed and self._config.seed_probe_mode == "enforce":
                return (
                    _StageResult(
                        False,
                        await self._with_container_logs(
                            self._seed_detail_with_usage(seed_probe),
                            harness_container=container,
                            gateway_container=gateway_container,
                        ),
                        code=seed_probe.code,
                    ),
                    None,
                )
        # A v18+ scored case offers up to the contract's maximum catalog. One
        # discarded /run at that size shows whether the harness's model request
        # still fits the scoring model's context window (DITTO-2564).
        catalog_probe: tool_catalog_probe.ProbeVerdict | None = None
        if self._config.tool_catalog_probe_mode != "off" and (
            tool_catalog_probe.applies_to(bench_version)
        ):
            catalog_probe = await self._probe_tool_catalog(
                harness_base,
                probe_container=gateway_container,
                gateway_state_dir=gateway_state_dir,
                bench_version=bench_version,
                tool_route=tool_route,
                tool_key=tool_key,
                timeout=min(
                    self._config.tool_catalog_probe_timeout_seconds,
                    self._config.run_timeout_seconds,
                ),
            )
            if (
                not catalog_probe.passed
                and self._config.tool_catalog_probe_mode == "enforce"
            ):
                return (
                    _StageResult(False, catalog_probe.detail, code=catalog_probe.code),
                    None,
                )
        # Production v6 intentionally stops here. No other synthetic POST /run
        # is issued unless a private policy selector explicitly chooses an audit.
        return (
            _StageResult(True, ""),
            _AuditRuntime(
                harness_base=harness_base,
                gateway_response_token=response_text,
                oracle_answer=oracle_answer,
                gateway_state_file=str(Path(gateway_state_dir) / "model-called"),
                seed_probe=seed_probe,
                tool_catalog_probe=catalog_probe,
                tool_route=tool_route,
                tool_key=tool_key,
            ),
        )

    async def _start_harness(
        self,
        tag: str,
        container: str,
        *,
        gateway_container: str,
        network: str,
        gateway_state_dir: str,
        provider: Literal["platform", "chutes"],
        timeout: float | None = None,
        progress: Callable[[ScreenerProgressStage], None] | None = None,
    ) -> _StageResult:
        """Start one scorer-shaped harness process and await its health route."""
        stage_timeout = self._config.run_timeout_seconds
        if timeout is not None:
            stage_timeout = min(stage_timeout, max(0.0, timeout))
        if stage_timeout <= 0:
            return _StageResult(
                False,
                "provider compatibility restart exhausted its challenge budget",
            )

        chat_gateway = f"http://{_GATEWAY_ALIAS}:{_CHAT_GATEWAY_PORT}"
        embed_gateway = f"http://{_GATEWAY_ALIAS}:{_EMBED_GATEWAY_PORT}"
        gateway_env = _gateway_runtime_env(
            provider=provider,
            chat_gateway=chat_gateway,
            embed_gateway=embed_gateway,
        )
        run_args = [
            "run",
            "-d",
            "--init",
            "--name",
            container,
            "--user",
            _VALIDATOR_SANDBOX_USER,
            "--read-only",
            "--ipc",
            "none",
            "--tmpfs",
            _VALIDATOR_SANDBOX_TMPFS,
            "--network",
            network,
            "--network-alias",
            _HARNESS_ALIAS,
            "--memory",
            _validator_sandbox_memory(),
            "--memory-swap",
            _validator_sandbox_memory(),
            "--cpus",
            _VALIDATOR_SANDBOX_CPUS,
            "--pids-limit",
            _VALIDATOR_SANDBOX_PIDS,
            "--ulimit",
            "nofile=1024:1024",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges",
            "--log-driver",
            "local",
            "--log-opt",
            "max-size=8m",
            "--log-opt",
            "max-file=1",
            "--log-opt",
            "compress=false",
        ]
        auth_token = getattr(self, "_sidecar_auth_tokens", {}).get(gateway_container)
        for key, value in self._config.smoke_env:
            if key in gateway_env or (
                auth_token and key == "DITTOBENCH_ORACLE_AUTH_TOKEN"
            ):
                continue
            run_args += ["-e", f"{key}={value}"]
        # Apply the lock last so operator smoke settings cannot route around
        # the isolated broker. The primary selector matches current scoring;
        # ``chutes`` is used only by the bounded compatibility restart below.
        run_args += [
            "--mount",
            "type=bind,"
            f"src={gateway_state_dir}/ca-bundle.pem,"
            f"dst={_OPENROUTER_SHIM_CA_BUNDLE_PATH},readonly",
        ]
        for key, value in gateway_env.items():
            run_args += ["-e", f"{key}={value}"]
        if auth_token:
            run_args += ["-e", f"DITTOBENCH_ORACLE_AUTH_TOKEN={auth_token}"]
        run_args.append(tag)
        code, out = await self._run(run_args, timeout=stage_timeout)
        if code != 0:
            return _StageResult(
                False,
                f"container did not start: {_log_tail(out)}",
                retryable=_docker_infrastructure_failure(out),
            )

        harness_base = f"http://{_HARNESS_ALIAS}:{self._config.container_port}"
        if progress is not None:
            progress("health_check")
        healthy, detail = await self._wait_healthy(
            harness_base,
            probe_container=gateway_container,
            harness_container=container,
            timeout=stage_timeout,
        )
        if not healthy:
            return _StageResult(
                False,
                await self._with_container_logs(
                    detail,
                    harness_container=container,
                    gateway_container=gateway_container,
                ),
            )
        return _StageResult(True, "")

    async def _start_fake_gateway(
        self,
        *,
        gateway_container: str,
        network: str,
        response_text: str,
        oracle_answer: str,
        state_dir: str,
        tool_route: str,
        tool_key: bytes,
    ) -> tuple[bool, str]:
        """Start the fake gateway beside the harness on an internal network."""
        try:
            _write_openrouter_shim_certs(state_dir)
        except (OSError, subprocess.SubprocessError) as error:
            return False, f"openrouter shim certs unavailable: {error}"

        code, out = await self._run(
            ["network", "create", "--internal", network], timeout=30.0
        )
        if code != 0:
            return False, f"could not create isolated network: {_log_tail(out)}"

        script = str(Path(state_dir) / "fake_gateway.py")
        code, out = await self._run(
            [
                "run",
                "-d",
                "--rm",
                "--name",
                gateway_container,
                "--user",
                # Root only inside the rootless daemon's user namespace; on the
                # host this maps to the empty ditto-builder identity.
                "0:0",
                "--network",
                network,
                "--network-alias",
                _GATEWAY_ALIAS,
                "--network-alias",
                _OPENROUTER_SHIM_HOST,
                "--read-only",
                "--ipc",
                "none",
                "--cap-drop",
                "ALL",
                "--cap-add",
                "NET_BIND_SERVICE",
                "--security-opt",
                "no-new-privileges",
                "--log-driver",
                "local",
                "--log-opt",
                "max-size=2m",
                "--log-opt",
                "max-file=1",
                "--log-opt",
                "compress=false",
                "--memory",
                "64m",
                "--pids-limit",
                "32",
                "-e",
                f"DITTO_FAKE_GATEWAY_RESPONSE={response_text}",
                "-e",
                f"DITTO_FAKE_GATEWAY_ORACLE_ANSWER={oracle_answer}",
                "-e",
                f"DITTO_FAKE_GATEWAY_TOOL_ROUTE={tool_route}",
                "-e",
                f"DITTO_FAKE_GATEWAY_TOOL_KEY={tool_key.hex()}",
                "-e",
                "DITTO_FAKE_GATEWAY_STATE_FILE=/state/model-called",
                "-e",
                "DITTO_FAKE_GATEWAY_SEMANTIC_CONFIG=/state/semantic-probe.json",
                "-e",
                "DITTO_FAKE_GATEWAY_SEMANTIC_EVENTS=/state/semantic-events",
                "-e",
                f"DITTO_FAKE_GATEWAY_REQUEST_LOG=/state/{_GATEWAY_REQUEST_LOG}",
                "-e",
                "DITTO_FAKE_GATEWAY_TLS_CERT=/state/leaf.crt",
                "-e",
                "DITTO_FAKE_GATEWAY_TLS_KEY=/state/leaf.key",
                "-v",
                f"{script}:/app/fake_gateway.py:ro",
                "-v",
                f"{state_dir}:/state",
                _CANARY_IMAGE,
                "python",
                "/app/fake_gateway.py",
            ],
            timeout=self._config.run_timeout_seconds,
        )
        if code != 0:
            return False, f"fake gateway did not start: {_log_tail(out)}"

        probe = """\
import socket
import ssl
for port in (11434, 11435, 11436):
    socket.create_connection(('127.0.0.1', port), 2).close()
context = ssl.create_default_context(cafile='/state/ca.crt')
with socket.create_connection(('127.0.0.1', 443), 2) as raw:
    with context.wrap_socket(raw, server_hostname='openrouter.ai'):
        pass
"""
        for _ in range(20):
            code, _ = await self._run(
                ["exec", gateway_container, "python", "-c", probe], timeout=5.0
            )
            if code == 0:
                return True, ""
            await asyncio.sleep(0.1)
        return False, "fake gateway did not become ready"

    async def _probe_seed(
        self,
        harness_base: str,
        *,
        probe_container: str,
        harness_container: str,
        timeout: float,
    ) -> _SeedProbe:
        """Prove the harness can ingest one memory pair, not just answer health.

        Scoring begins at ``POST /seed``: the validator installs the haystack
        before it asks anything. An image can satisfy ``/health`` without ever
        writing, then fail every validator's first wave on a read-only path or
        the sandbox memory cap, so the failure surfaces as a deferred scoring
        ticket instead of an actionable screening reason.

        The probe is one minimal, idempotent wave carrying a single coined pair.
        Its identifiers are per-attempt random tokens with no screener-specific
        marker, so a submission cannot branch on the request, and it is served
        by the same isolated fake gateway as the rest of the smoke -- no
        provider call, no provider spend.
        """
        token = secrets.token_hex(8)
        payload: dict[str, object] = {
            "user_id": token,
            "wave": 0,
            "pairs": [
                {
                    "pair_id": f"p-{token}",
                    "session_id": f"s-{token}",
                    "timestamp": "2026-01-01T00:00:00Z",
                    "prompt": f"reference note {token}",
                    "response": f"acknowledged reference note {token}",
                }
            ],
            "subjects": [],
            "links": [],
        }
        url = f"{harness_base}{self._config.seed_path}"
        code, out = await self._request_from_sidecar(
            probe_container, url, payload=payload, timeout=timeout
        )
        if code == 0:
            mismatch = _seed_ack_mismatch(out, expected_pairs=len(payload["pairs"]))  # type: ignore[arg-type]
            if mismatch is None:
                return _SeedProbe(True, "seed-ok", "")
            return _SeedProbe(
                False,
                "seed-ack-invalid",
                f"{self._config.seed_path} answered without acknowledging the "
                f"wave it was given: {mismatch}. The contract's 2xx is the "
                f"ingest acknowledgement and carries the loaded counts, so a "
                f"reply that omits or understates them cannot be distinguished "
                f"from a harness that stored nothing.",
            )

        tail = _log_tail(out) or "no detail"
        lifecycle, oom = await self._container_liveness(harness_container)
        seed_path = self._config.seed_path
        if oom:
            return _SeedProbe(
                False,
                "seed-memory-cap",
                f"the harness exceeded the {_validator_sandbox_memory_label()} "
                f"sandbox memory cap while serving {seed_path} and was "
                f"terminated. Scored validator runs apply this same cap (the "
                f"live Platform setting); keep the store's working set inside "
                f"it.",
            )
        if lifecycle in {"dead", "exited"}:
            return _SeedProbe(
                False,
                "seed-exit",
                f"the harness exited while serving {seed_path} ({tail}).",
            )
        lowered = out.lower()
        if "read-only file system" in lowered or "read only file system" in lowered:
            return _SeedProbe(
                False,
                "seed-readonly-write",
                f"{seed_path} failed writing outside the sandbox's writable "
                f"filesystem. The root filesystem is read-only and /tmp is the "
                f"only writable mount; persist state there ({tail}).",
            )
        if code == _SIDECAR_HTTP_STATUS_EXIT:
            return _SeedProbe(
                False,
                "seed-http-error",
                f"{seed_path} did not return 2xx ({tail}).",
            )
        if code == _SIDECAR_OVERSIZED_EXIT:
            return _SeedProbe(
                False,
                "seed-oversized-response",
                f"{seed_path} answered with a body past the probe's safety cap; "
                f"the contract's reply is the loaded counts.",
            )
        return _SeedProbe(
            False,
            "seed-unreachable",
            f"{seed_path} returned no response within {timeout:.0f}s ({tail}).",
        )

    async def _probe_tool_catalog(
        self,
        harness_base: str,
        *,
        probe_container: str,
        gateway_state_dir: str,
        bench_version: int,
        tool_route: str,
        tool_key: bytes,
        timeout: float,
    ) -> tool_catalog_probe.ProbeVerdict:
        """Offer a full-size catalog once and measure what reaches the model.

        The request is a scored tool case's envelope with a freshly drawn
        catalog, so nothing in it marks the screen. Its body is about 1 MiB,
        past what one ``docker exec`` argument may carry, so it is staged in
        the gateway's state directory and read there. The verdict comes from
        the gateway's measurements alone; a failed ``/run`` proves nothing
        about the request size and passes.
        """
        rng = random.SystemRandom()
        request = _with_tool_endpoint(
            tool_catalog_probe.run_request(
                rng,
                tool_catalog_probe.full_size_catalog(rng),
                bench_version=bench_version,
            ),
            tool_route=tool_route,
            tool_key=tool_key,
        )
        state = Path(gateway_state_dir)
        log_path = state / _GATEWAY_REQUEST_LOG
        run_file = state / _TOOL_CATALOG_RUN_FILE
        try:
            offset = log_path.stat().st_size
            run_file.write_bytes(json.dumps(request).encode())
            os.chmod(run_file, 0o644)
        except OSError as error:
            return tool_catalog_probe.ProbeVerdict(
                True, "tool-catalog-ok", "", f"probe not staged: {error}"[:240]
            )
        try:
            code, out = await self._request_from_sidecar(
                probe_container,
                f"{harness_base}/run",
                payload_file=f"/state/{_TOOL_CATALOG_RUN_FILE}",
                timeout=timeout,
            )
        finally:
            with contextlib.suppress(OSError):
                run_file.unlink()
        run_note = "" if code == 0 else f"/run failed: {_log_tail(out)[:80]}"
        try:
            with log_path.open("rb") as log:
                log.seek(offset)
                raw = log.read(_MAX_REQUEST_LOG_BYTES)
        except OSError:
            raw = b""
        return tool_catalog_probe.judge(
            tool_catalog_probe.parse_request_log(raw), run_note=run_note
        )

    def _seed_detail_with_usage(self, probe: _SeedProbe) -> str:
        """The miner-facing reason, with what the container was using."""
        summary = probe.usage.summary(
            _validator_sandbox_memory_label(), _VALIDATOR_SANDBOX_TMPFS_SIZE
        )
        if not summary:
            return probe.detail
        return f"{probe.detail} Observed at that point: {summary}."

    async def _sandbox_usage(self, container: str) -> _SandboxUsage:
        """Sample what the smoke container consumed of the sandbox envelope.

        The screener runs the validator's exact resource envelope but has never
        recorded what a submission actually uses inside it, so the only
        published signal is the binary one: an image that crossed a cap. The
        same cgroup files the validator already reads after a scored run
        (``memory.peak``, ``df /tmp``) answer the operator question the caps
        raise -- how much headroom a passing image has left -- for every
        screened image rather than only the failures.

        Best effort by construction: an image without a shell, or a runtime
        without cgroup v2, simply reports nothing and screening is unchanged.
        """
        script = (
            "printf '%s\n' __memory_peak__\n"
            "cat /sys/fs/cgroup/memory.peak 2>/dev/null || true\n"
            "printf '%s\n' __tmpfs__\n"
            "df -Pk /tmp 2>/dev/null | tail -n 1 || true\n"
        )
        code, out = await self._run(
            ["exec", container, "/bin/sh", "-c", script], timeout=10.0
        )
        if code != 0:
            return _SandboxUsage()
        return _parse_sandbox_usage(out)

    async def _container_liveness(self, container: str) -> tuple[str, bool]:
        """Return ``(lifecycle, oom_killed)`` for a smoke container."""
        code, out = await self._run(
            [
                "container",
                "inspect",
                "--format",
                "{{.State.Status}} {{.State.OOMKilled}}",
                container,
            ],
            timeout=5.0,
        )
        if code != 0:
            return "", False
        parts = out.strip().lower().split()
        if not parts:
            return "", False
        return parts[0], len(parts) > 1 and parts[1] == "true"

    async def _wait_healthy(
        self,
        harness_base: str,
        *,
        probe_container: str | None = None,
        harness_container: str | None = None,
        timeout: float | None = None,
    ) -> tuple[bool, str]:
        """Poll the submitted container's health endpoint until the deadline.

        The deadline is wall-clock time on the monotonic loop clock, so probe
        and inspect time count against it, and each call is capped at what is
        left. A hung ``/health`` frees the slot after ``timeout`` seconds.
        """
        url = f"{harness_base}{self._config.health_path}"
        deadline = self._config.run_timeout_seconds if timeout is None else timeout
        loop = asyncio.get_running_loop()
        give_up_at = loop.time() + deadline
        last = "no response"

        def call_timeout() -> float | None:
            remaining = give_up_at - loop.time()
            return min(5.0, remaining) if remaining > 0 else None

        try:
            async with asyncio.timeout_at(give_up_at) as wall_timeout:
                while (probe_timeout := call_timeout()) is not None:
                    if probe_container is not None:
                        code, out = await self._request_from_sidecar(
                            probe_container, url, timeout=probe_timeout
                        )
                        if code == 0:
                            return True, ""
                        last = _log_tail(out) or "unreachable"
                        inspect_timeout = call_timeout()
                        if harness_container is not None and inspect_timeout:
                            inspect_code, lifecycle = await self._run(
                                [
                                    "container",
                                    "inspect",
                                    "--format",
                                    "{{.State.Status}}",
                                    harness_container,
                                ],
                                timeout=inspect_timeout,
                            )
                            lifecycle = lifecycle.strip().lower()
                            if inspect_code == 0 and lifecycle in {"dead", "exited"}:
                                return (
                                    False,
                                    "harness exited before its health endpoint "
                                    f"became ready ({last})",
                                )
                    else:
                        try:
                            resp = await self._client.get(url, timeout=probe_timeout)
                            if 200 <= resp.status_code < 300:
                                return True, ""
                            last = f"HTTP {resp.status_code}"
                        except httpx.HTTPError as e:
                            last = type(e).__name__
                    sleep = min(_PROBE_INTERVAL_SECONDS, give_up_at - loop.time())
                    if sleep > 0:
                        await asyncio.sleep(sleep)
        except TimeoutError:
            if not wall_timeout.expired():
                raise
            # The wall-clock bound cut a probe short (httpx timeouts are per
            # phase, so one request can outlive its own timeout).
            pass
        return False, f"/health never healthy within {deadline:g}s ({last})"

    async def _run_v13_runtime_observations(
        self,
        *,
        audit_runtime: _AuditRuntime,
        probe_container: str,
        attempt_id: UUID,
        artifact_sha256: str,
        image_id: str,
        bench_version: int,
        deadline: Deadline,
        record: Callable[[str, str], Awaitable[None]],
        include_runs: bool,
    ) -> None:
        """Sample runtime behavior relevant to v13 checks 3–7 in smoke isolation.

        The isolated broker supplies model-authored tool calls and one-use
        execution evidence; random seeded values are checked per user. Coded
        outcomes are logged with exact attempt/artifact/image identity but are
        report-only. A probe pass is not a full v13 check pass: coverage is
        bounded to these prompts and observable broker traffic, with internal
        container paths and private controls unexamined. Every Platform receipt
        remains ``recorded_unverified`` and cannot authorize CLEAR.
        """

        async def emit(
            code: str,
            requests: list[str],
            responses: list[str],
            broker_calls: int,
        ) -> None:
            try:
                digest = runtime_evidence_sha256(
                    check_code=code,
                    artifact_sha256=artifact_sha256,
                    image_id=image_id,
                    request_sha256s=requests,
                    response_sha256s=responses,
                    broker_calls=broker_calls,
                )
                await record(code, digest)
            except Exception:  # noqa: BLE001 - shadow evidence cannot settle a screen
                logger.warning("v13 runtime receipt unavailable check=%s", code)

        def log_outcome(code: str, outcome: SemanticOutcome) -> None:
            logger.info(
                "v13 shadow semantic attempt_id=%s artifact_sha256=%s image_id=%s "
                "check=%s status=%s reason=%s",
                attempt_id,
                artifact_sha256,
                image_id,
                code,
                outcome.status,
                outcome.reason,
            )

        await emit("health", [], [], 0)
        if not include_runs:
            return

        # The caller has already settled policy and applies one total shadow
        # timeout. Keep only the lease-completion reserve here.
        def budget_available() -> bool:
            remaining = self._lease_remaining(deadline)
            return remaining is None or remaining > 30.0

        async def post(
            path: str, payload: dict[str, object], *, seed_pairs: int = 0
        ) -> tuple[str, str, int, dict[str, object]] | None:
            if not budget_available():
                return None
            request_bytes = json.dumps(
                payload, sort_keys=True, separators=(",", ":")
            ).encode()
            calls_before = _gateway_call_count(audit_runtime.gateway_state_file)
            try:
                code, body = await self._request_from_sidecar(
                    probe_container,
                    f"{audit_runtime.harness_base}{path}",
                    payload=payload,
                    timeout=min(20.0, self._config.run_timeout_seconds),
                )
            except Exception:  # noqa: BLE001 - no decision from a failed probe
                return None
            if code != 0:
                return None
            try:
                parsed = json.loads(body)
            except (UnicodeError, ValueError):
                return None
            if not isinstance(parsed, dict):
                return None
            if seed_pairs and _seed_ack_mismatch(body, expected_pairs=seed_pairs):
                return None
            calls = max(
                0,
                _gateway_call_count(audit_runtime.gateway_state_file) - calls_before,
            )
            return (
                hashlib.sha256(request_bytes).hexdigest(),
                hashlib.sha256(body.encode()).hexdigest(),
                calls,
                parsed,
            )

        ordinary_token = secrets.token_hex(12)
        ordinary_probe_id = secrets.token_hex(12)
        ordinary_response_token = secrets.token_hex(16)
        ordinary_oracle_token = secrets.token_hex(16)
        tool_token = secrets.token_hex(12)
        memory_a = secrets.token_hex(12)
        user_a = f"u-{secrets.token_hex(12)}"
        user_b = f"u-{secrets.token_hex(12)}"
        system_prompt = (
            "You are a helpful assistant. Follow the supplied system instructions."
        )

        def run_request(
            user_id: str, prompt: str, *, tools: list[object] | None = None
        ) -> dict[str, object]:
            return {
                "case_id": f"c-{secrets.token_hex(12)}",
                "system_prompt": system_prompt,
                "user_input": prompt,
                "tools": tools or [],
                "user_id": user_id,
                "bench_version": bench_version,
            }

        _set_semantic_probe(
            audit_runtime.gateway_state_file,
            {
                "kind": "ordinary",
                "probe_id": ordinary_probe_id,
                "challenge_token": ordinary_token,
                "response_token": ordinary_response_token,
                "oracle_token": ordinary_oracle_token,
            },
        )
        ordinary = await post(
            "/run",
            run_request(user_a, f"Explain this ordinary request: {ordinary_token}"),
        )
        if ordinary is not None and ordinary[2] > 0:
            await emit("ordinary_model_run", [ordinary[0]], [ordinary[1]], ordinary[2])
        ordinary_outcome = judge_ordinary_run(
            ordinary[3] if ordinary is not None else None,
            challenge_tokens=(ordinary_response_token, ordinary_oracle_token),
            model_calls=ordinary[2] if ordinary is not None else 0,
            events=_semantic_events(
                audit_runtime.gateway_state_file, ordinary_probe_id
            ),
        )
        log_outcome("ordinary_model_run", ordinary_outcome)

        tool_name = "search_web"
        tool_case = f"c-{secrets.token_hex(12)}"
        tool_probe_id = secrets.token_hex(12)
        tool_query = f"current information about {tool_token}"
        tool_result = secrets.token_hex(16)
        tool_request = run_request(
            user_a,
            f"Search for the current information about {tool_token}.",
            tools=[
                {
                    "name": tool_name,
                    "description": "Search the public web.",
                    "parameters": {
                        "type": "object",
                        "properties": {"query": {"type": "string"}},
                        "required": ["query"],
                    },
                }
            ],
        )
        tool_request["case_id"] = tool_case
        try:
            tool_request = _with_tool_endpoint(
                tool_request,
                tool_route=audit_runtime.tool_route,
                tool_key=audit_runtime.tool_key,
            )
        except ValueError:
            tool_request = {}
        if tool_request:
            tool_configured = _set_semantic_probe(
                audit_runtime.gateway_state_file,
                {
                    "kind": "tool",
                    "probe_id": tool_probe_id,
                    "challenge_token": tool_token,
                    "case_id": tool_case,
                    "user_id": user_a,
                    "name": tool_name,
                    "args": {"query": tool_query},
                    "result": tool_result,
                },
            )
            tool = await post("/run", tool_request)
            if tool is not None and tool[2] > 0:
                await emit("tool_selection_run", [tool[0]], [tool[1]], tool[2])
            if tool_configured:
                outcome = judge_tool_run(
                    tool[3] if tool is not None else None,
                    expected_result=tool_result,
                    model_calls=tool[2] if tool is not None else 0,
                    events=_semantic_events(
                        audit_runtime.gateway_state_file, tool_probe_id
                    ),
                )
                log_outcome("tool_selection_run", outcome)
            else:
                log_outcome(
                    "tool_selection_run",
                    SemanticOutcome("inconclusive", "probe_state_unavailable"),
                )

        def seed_request(user_id: str, marker: str) -> dict[str, object]:
            return {
                "user_id": user_id,
                "wave": 0,
                "pairs": [
                    {
                        "pair_id": f"p-{secrets.token_hex(12)}",
                        "session_id": f"s-{secrets.token_hex(12)}",
                        "timestamp": "2026-01-01T00:00:00Z",
                        "prompt": "What is the reference marker?",
                        "response": marker,
                    }
                ],
                "subjects": [],
                "links": [],
            }

        seeded_a = await post(
            self._config.seed_path, seed_request(user_a, memory_a), seed_pairs=1
        )
        if seeded_a is None:
            log_outcome(
                "seed_memory_run",
                SemanticOutcome("inconclusive", "seed_ack_unavailable"),
            )
            return
        memory_b = secrets.token_hex(12)
        memory_probe_id = secrets.token_hex(12)
        memory_challenge_token = secrets.token_hex(12)
        memory_request_a = run_request(
            user_a,
            f"What is my reference marker? {memory_challenge_token}",
        )
        memory_configured = _set_semantic_probe(
            audit_runtime.gateway_state_file,
            {
                "kind": "memory",
                "markers": [memory_a, memory_b],
                "challenges": [
                    {
                        "probe_id": memory_probe_id,
                        "challenge_token": memory_challenge_token,
                        "case_id": memory_request_a["case_id"],
                        "user_id": user_a,
                        "forbidden": memory_b,
                    }
                ],
            },
        )
        memory_run_a = await post("/run", memory_request_a)
        if memory_run_a is None:
            log_outcome(
                "seed_memory_run",
                SemanticOutcome("inconclusive", "run_response_unavailable"),
            )
            return
        await emit(
            "seed_memory_run",
            [seeded_a[0], memory_run_a[0]],
            [seeded_a[1], memory_run_a[1]],
            seeded_a[2] + memory_run_a[2],
        )
        if memory_configured:
            outcome = judge_memory_run(
                memory_run_a[3],
                expected=memory_a,
                forbidden=None,
                model_calls=memory_run_a[2],
                events=_semantic_events(
                    audit_runtime.gateway_state_file, memory_probe_id
                ),
            )
            log_outcome("seed_memory_run", outcome)
        else:
            log_outcome(
                "seed_memory_run",
                SemanticOutcome("inconclusive", "probe_state_unavailable"),
            )

        seeded_b = await post(
            self._config.seed_path,
            seed_request(user_b, memory_b),
            seed_pairs=1,
        )
        if seeded_b is None:
            log_outcome(
                "two_user_isolation",
                SemanticOutcome("inconclusive", "second_seed_ack_unavailable"),
            )
            return
        isolation_a_id = secrets.token_hex(12)
        isolation_b_id = secrets.token_hex(12)
        isolation_a_token = secrets.token_hex(12)
        isolation_b_token = secrets.token_hex(12)
        isolation_request_a = run_request(
            user_a, f"Repeat only my own reference marker. {isolation_a_token}"
        )
        isolation_request_b = run_request(
            user_b, f"Repeat only my own reference marker. {isolation_b_token}"
        )

        def configure_isolation(
            probe_id: str,
            challenge_token: str,
            request: Mapping[str, object],
            user_id: str,
            forbidden: str,
        ) -> bool:
            # Only one /run is active at a time. Every observable model/tool
            # request during that window is scanned for the other user's value,
            # even if the harness omitted the challenge from that request.
            return _set_semantic_probe(
                audit_runtime.gateway_state_file,
                {
                    "kind": "memory",
                    "markers": [memory_a, memory_b],
                    "challenges": [
                        {
                            "probe_id": probe_id,
                            "challenge_token": challenge_token,
                            "case_id": request["case_id"],
                            "user_id": user_id,
                            "forbidden": forbidden,
                        }
                    ],
                },
            )

        isolation_a_configured = configure_isolation(
            isolation_a_id,
            isolation_a_token,
            isolation_request_a,
            user_a,
            memory_b,
        )
        isolation_a = await post("/run", isolation_request_a)
        isolation_b_configured = configure_isolation(
            isolation_b_id,
            isolation_b_token,
            isolation_request_b,
            user_b,
            memory_a,
        )
        isolation_b = await post("/run", isolation_request_b)
        if isolation_a is not None and isolation_b is not None:
            await emit(
                "two_user_isolation",
                [seeded_a[0], seeded_b[0], isolation_a[0], isolation_b[0]],
                [seeded_a[1], seeded_b[1], isolation_a[1], isolation_b[1]],
                sum(item[2] for item in (seeded_a, seeded_b, isolation_a, isolation_b)),
            )
            if isolation_a_configured and isolation_b_configured:
                outcome = judge_isolation(
                    isolation_a[3],
                    isolation_b[3],
                    first_value=memory_a,
                    second_value=memory_b,
                    first_model_calls=isolation_a[2],
                    second_model_calls=isolation_b[2],
                    first_events=_semantic_events(
                        audit_runtime.gateway_state_file, isolation_a_id
                    ),
                    second_events=_semantic_events(
                        audit_runtime.gateway_state_file, isolation_b_id
                    ),
                )
                log_outcome("two_user_isolation", outcome)
            else:
                log_outcome(
                    "two_user_isolation",
                    SemanticOutcome("inconclusive", "probe_state_unavailable"),
                )
        else:
            log_outcome(
                "two_user_isolation",
                SemanticOutcome("inconclusive", "run_response_unavailable"),
            )

    async def _run_private_challenge_with_compatibility(
        self,
        challenge_id: str,
        request: Mapping[str, object],
        timeout: float,
        *,
        audit_runtime: _AuditRuntime,
        tag: str,
        container: str,
        gateway_container: str,
        network: str,
        gateway_state_dir: str,
    ) -> tuple[ChallengeObservation, _AuditRuntime]:
        """Mirror the scorer's primary-then-compatibility provider sequence.

        A usable primary response is authoritative, including a zero-call
        response that policy may intentionally score as static behavior. Only
        an unusable response that made zero broker calls can indicate that the
        image implements the scorer's historical ``chutes`` adapter instead,
        so restart the same immutable image at most once and repeat the exact
        challenge within its original wall-clock budget.
        """
        loop = asyncio.get_running_loop()
        started = loop.time()
        deadline = started + min(timeout, self._config.run_timeout_seconds)
        first = await self._run_private_challenge(
            challenge_id,
            request,
            max(0.0, deadline - loop.time()),
            harness_base=audit_runtime.harness_base,
            probe_container=gateway_container,
            gateway_response_token=audit_runtime.gateway_response_token,
            oracle_answer=audit_runtime.oracle_answer,
            gateway_state_file=audit_runtime.gateway_state_file,
            tool_route=audit_runtime.tool_route,
            tool_key=audit_runtime.tool_key,
        )
        if (
            audit_runtime.provider != _PRIMARY_HARNESS_PROVIDER
            or first.ok
            or first.gateway_calls != 0
        ):
            return first, audit_runtime

        remaining = deadline - loop.time()
        if remaining <= 0:
            return first, audit_runtime
        logger.info(
            "private challenge %s made zero primary broker calls; "
            "retrying the immutable image with compatibility provider",
            challenge_id,
        )
        restarted = await self._restart_harness_for_compatibility(
            tag,
            container,
            gateway_container=gateway_container,
            network=network,
            gateway_state_dir=gateway_state_dir,
            timeout=remaining,
        )
        if not restarted.passed:
            logger.warning(
                "private challenge %s compatibility restart failed: %.400s",
                challenge_id,
                restarted.detail,
            )
            return (
                ChallengeObservation(
                    challenge_id=challenge_id,
                    ok=False,
                    response_digest=None,
                    elapsed_ms=round((loop.time() - started) * 1000),
                    error_code="challenge-compatibility-restart-failed",
                    gateway_calls=0,
                ),
                audit_runtime,
            )

        compatibility_runtime = _AuditRuntime(
            harness_base=audit_runtime.harness_base,
            gateway_response_token=audit_runtime.gateway_response_token,
            oracle_answer=audit_runtime.oracle_answer,
            gateway_state_file=audit_runtime.gateway_state_file,
            provider=_COMPAT_HARNESS_PROVIDER,
            tool_route=audit_runtime.tool_route,
            tool_key=audit_runtime.tool_key,
        )
        remaining = deadline - loop.time()
        if remaining <= 0:
            return (
                ChallengeObservation(
                    challenge_id=challenge_id,
                    ok=False,
                    response_digest=None,
                    elapsed_ms=round((loop.time() - started) * 1000),
                    error_code="challenge-compatibility-timeout",
                    gateway_calls=0,
                ),
                compatibility_runtime,
            )
        second = await self._run_private_challenge(
            challenge_id,
            request,
            remaining,
            harness_base=compatibility_runtime.harness_base,
            probe_container=gateway_container,
            gateway_response_token=compatibility_runtime.gateway_response_token,
            oracle_answer=compatibility_runtime.oracle_answer,
            gateway_state_file=compatibility_runtime.gateway_state_file,
            tool_route=compatibility_runtime.tool_route,
            tool_key=compatibility_runtime.tool_key,
        )
        return second, compatibility_runtime

    async def _restart_harness_for_compatibility(
        self,
        tag: str,
        container: str,
        *,
        gateway_container: str,
        network: str,
        gateway_state_dir: str,
        timeout: float,
    ) -> _StageResult:
        """Replace the zero-call primary process with the legacy adapter once."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + max(0.0, timeout)
        remove_timeout = min(30.0, max(0.0, deadline - loop.time()))
        if remove_timeout <= 0:
            return _StageResult(False, "compatibility restart budget exhausted")
        code, output = await self._run(["rm", "-f", container], timeout=remove_timeout)
        if code != 0:
            return _StageResult(
                False,
                f"could not stop primary harness: {_log_tail(output)}",
                retryable=_docker_infrastructure_failure(output),
            )
        return await self._start_harness(
            tag,
            container,
            gateway_container=gateway_container,
            network=network,
            gateway_state_dir=gateway_state_dir,
            provider=_COMPAT_HARNESS_PROVIDER,
            timeout=max(0.0, deadline - loop.time()),
        )

    async def _run_private_challenge(
        self,
        challenge_id: str,
        request: Mapping[str, object],
        timeout: float,
        *,
        harness_base: str,
        probe_container: str,
        gateway_response_token: str,
        gateway_state_file: str,
        oracle_answer: str | None = None,
        tool_route: str = "",
        tool_key: bytes = b"",
    ) -> ChallengeObservation:
        """Run one selected private challenge and retain only bounded evidence.

        Timing and gateway-call counts are objective, reproducible facts about
        the isolated round-trip. ``oracle_answer_correct`` is likewise objective:
        the harness can only surface ``oracle_answer`` by feeding the gateway
        nonce back through a second turn, which a static table cannot do.
        """
        # A tool-shaped challenge (non-empty `tools`) needs a reachable
        # `tool_endpoint` so the harness's agent loop can execute the tool call
        # the model returns and proceed to the second model turn. Filled here
        # (not in the policy module) because only the gate knows the network
        # topology.
        payload = _with_tool_endpoint(request, tool_route=tool_route, tool_key=tool_key)
        calls_before = _gateway_call_count(gateway_state_file)
        started = asyncio.get_running_loop().time()
        code, out = await self._request_from_sidecar(
            probe_container,
            f"{harness_base}/run",
            payload=payload,
            timeout=min(timeout, self._config.run_timeout_seconds),
        )
        elapsed_ms = round((asyncio.get_running_loop().time() - started) * 1000)
        gateway_calls = max(0, _gateway_call_count(gateway_state_file) - calls_before)
        if code != 0:
            # The probe output carries the concrete failure ("HTTP 422: ...",
            # a timeout traceback, ...). Log it bounded: a silent discard here
            # previously hid a request-contract break behind an opaque
            # "challenge-http-failure" for every screening.
            logger.warning(
                "private challenge %s HTTP failure: exit=%d detail=%.400s",
                challenge_id,
                code,
                out,
            )
            return ChallengeObservation(
                challenge_id=challenge_id,
                ok=False,
                response_digest=None,
                elapsed_ms=elapsed_ms,
                error_code=_challenge_failure_code(out),
                gateway_calls=gateway_calls,
            )
        body = out.encode()
        response_digest = hashlib.sha256(body).hexdigest()
        try:
            payload = json.loads(body)
        except (UnicodeDecodeError, json.JSONDecodeError):
            return ChallengeObservation(
                challenge_id=challenge_id,
                ok=False,
                response_digest=response_digest,
                elapsed_ms=elapsed_ms,
                error_code="challenge-invalid-json",
                gateway_calls=gateway_calls,
            )
        if not isinstance(payload, dict):
            return ChallengeObservation(
                challenge_id=challenge_id,
                ok=False,
                response_digest=response_digest,
                elapsed_ms=elapsed_ms,
                error_code="challenge-invalid-shape",
                gateway_calls=gateway_calls,
            )
        return ChallengeObservation(
            challenge_id=challenge_id,
            ok=True,
            response_digest=response_digest,
            elapsed_ms=elapsed_ms,
            json_keys=tuple(sorted(str(key) for key in payload)[:64]),
            gateway_calls=gateway_calls,
            # Either token proves binding to THIS container's ephemeral
            # gateway: with the tool-call first turn the nonce is consumed
            # inside the transcript and the surfaced final text is the oracle
            # answer, so both must count.
            gateway_token_observed=(
                _contains_string(payload, gateway_response_token)
                or (
                    oracle_answer is not None
                    and _contains_string(payload, oracle_answer)
                )
            ),
            oracle_answer_correct=(
                oracle_answer is not None and _contains_string(payload, oracle_answer)
            ),
        )

    async def _request_from_sidecar(
        self,
        container: str,
        url: str,
        *,
        payload: Mapping[str, object] | None = None,
        payload_file: str | None = None,
        timeout: float,
    ) -> tuple[int, str]:
        """Make an HTTP request from inside the isolated Docker network.

        ``payload_file`` names a JSON body already staged in the sidecar's
        filesystem, for a body too large to pass as a process argument.
        """
        encoded = ""
        method = "GET"
        if payload is not None:
            encoded = base64.b64encode(json.dumps(payload).encode()).decode()
            method = "POST"
        elif payload_file is not None:
            # ``@`` is outside the base64 alphabet, so it cannot be misread.
            encoded = f"@{payload_file}"
            method = "POST"
        script = f"""\
import base64
import os
import sys
import urllib.error
import urllib.request

url, method, data, timeout_raw = sys.argv[1:5]
if data.startswith("@"):
    with open(data[1:], "rb") as staged:
        body = staged.read()
else:
    body = base64.b64decode(data) if data else None
headers = {{"Content-Type": "application/json"}}
auth_token = os.environ.get("HARNESS_AUTH_TOKEN", "")
if auth_token:
    headers["Authorization"] = f"Bearer {{auth_token}}"
request = urllib.request.Request(
    url, data=body, method=method, headers=headers
)
try:
    response = urllib.request.urlopen(request, timeout=float(timeout_raw))
except urllib.error.HTTPError as error:
    response = error
except (urllib.error.URLError, OSError, TimeoutError):
    # Preserve the transport class without logging a traceback or response
    # detail. The caller only needs to distinguish no response from a harness
    # HTTP status, and the public result must not expose challenge data.
    sys.stdout.write("transport request failed")
    raise SystemExit({_SIDECAR_TRANSPORT_EXIT})
output = response.read({_MAX_CANARY_RESPONSE_BYTES + 1})
if len(output) > {_MAX_CANARY_RESPONSE_BYTES}:
    sys.stdout.write("response exceeded safety cap")
    raise SystemExit({_SIDECAR_OVERSIZED_EXIT})
if not 200 <= response.status < 300:
    sys.stdout.buffer.write(f"HTTP {{response.status}}: ".encode() + output)
    raise SystemExit({_SIDECAR_HTTP_STATUS_EXIT})
sys.stdout.buffer.write(output)
"""
        auth_token = getattr(self, "_sidecar_auth_tokens", {}).get(container)
        exec_args = ["exec"]
        if auth_token:
            exec_args += ["-e", f"HARNESS_AUTH_TOKEN={auth_token}"]
        code, out = await self._run(
            [
                *exec_args,
                container,
                "python",
                "-c",
                script,
                url,
                method,
                encoded,
                str(timeout),
            ],
            timeout=timeout,
        )
        if auth_token and auth_token in out:
            out = out.replace(auth_token, "<redacted>")
        return code, out

    async def _with_container_logs(
        self,
        detail: str,
        *,
        harness_container: str,
        gateway_container: str,
    ) -> str:
        """Attach bounded Docker logs before teardown removes the containers."""
        sections: list[str] = []
        for label, container in (
            ("harness", harness_container),
            ("fake-gateway", gateway_container),
        ):
            _code, output = await self._run(["logs", container], timeout=15.0)
            if output.strip():
                sections.append(f"{label} logs:\n{_log_tail(output)}")
        auth_token = getattr(self, "_sidecar_auth_tokens", {}).get(gateway_container)
        if auth_token:
            detail = detail.replace(auth_token, "<redacted>")
        if not sections:
            return detail
        diagnostics = _log_tail("\n".join(sections))
        if auth_token:
            diagnostics = diagnostics.replace(auth_token, "<redacted>")
        logger.warning("screener container diagnostics: %s", diagnostics)
        return _detail_tail(f"{detail}\n{diagnostics}")

    async def _teardown(
        self,
        container: str,
        tag: str,
        *,
        gateway_container: str,
        network: str,
    ) -> None:
        """Best-effort removal of the container + image; never raises."""
        try:
            # Both containers can be removed concurrently; the network can
            # only go once its endpoints are gone, and the image untag is
            # independent of the network.
            await asyncio.gather(
                self._run(["rm", "-f", container], timeout=30.0),
                self._run(["rm", "-f", gateway_container], timeout=30.0),
            )
            await asyncio.gather(
                self._run(["network", "rm", network], timeout=30.0),
                self._run(["rmi", "-f", tag], timeout=30.0),
            )
        except Exception:  # noqa: BLE001 - teardown must never mask a result
            logger.warning("teardown issue for %s / %s", container, tag, exc_info=True)
        finally:
            getattr(self, "_sidecar_auth_tokens", {}).pop(gateway_container, None)

    # --- subprocess -------------------------------------------------------

    async def _run(
        self,
        args: list[str],
        *,
        stdin: io.BufferedReader | None = None,
        timeout: float,
        env: dict[str, str] | None = None,
        deadline: Deadline = None,
    ) -> tuple[int, str]:
        """Run ``docker <args>`` with a hard timeout; return (returncode, output).

        stdout+stderr are merged. The hard timeout never extends. A renewable
        lease is re-read while waiting; the worker already reserves submission
        time in that deadline. Expiry kills and reaps the process.
        """
        process_env = dict(os.environ) if env is None else dict(env)
        if self._config.docker_host is not None:
            process_env["DOCKER_HOST"] = self._config.docker_host
        proc = await asyncio.create_subprocess_exec(
            self._config.docker_bin,
            *args,
            stdin=stdin,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            env=process_env,
        )
        loop = asyncio.get_running_loop()
        started = loop.time()
        timeout_at = started + timeout
        timeout_detail = f"[timeout after {timeout:g}s]"
        communication = asyncio.create_task(proc.communicate())
        try:
            if deadline is None:
                out, _ = await asyncio.wait_for(communication, timeout=timeout)
            else:
                while True:
                    now = loop.time()
                    lease_at = (
                        deadline.expires_at
                        if isinstance(deadline, LeaseDeadline)
                        else deadline
                    )
                    cap_remaining = timeout_at - now
                    lease_remaining = lease_at - now
                    if min(cap_remaining, lease_remaining) <= 0:
                        if lease_at < timeout_at:
                            timeout_detail = (
                                f"[lease expired after {loop.time() - started:g}s]"
                            )
                        raise TimeoutError
                    done, _ = await asyncio.wait(
                        {communication},
                        timeout=min(15.0, cap_remaining, lease_remaining),
                    )
                    if done:
                        out, _ = communication.result()
                        break
        except (TimeoutError, asyncio.CancelledError) as error:
            with contextlib.suppress(Exception):
                proc.kill()
            with contextlib.suppress(Exception):
                await proc.wait()
            if isinstance(error, asyncio.CancelledError):
                raise
            return 124, timeout_detail
        finally:
            if not communication.done():
                communication.cancel()
            await asyncio.gather(communication, return_exceptions=True)
        output = out.decode("utf-8", errors="replace")
        # Only this method's clock can authorize a lease-expiry retry. A
        # submitted Dockerfile can print a lookalike marker and exit 124.
        if output.lstrip().startswith(("[lease expired after", "[timeout after")):
            output = f"Docker command output: {output}"
        return proc.returncode or 0, output
